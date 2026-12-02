#!/usr/bin/env python3
"""kilnfire-04 · 并发双请求压迫脚本 race_kf_f04_cart。

占位键：齐装起烧互斥
场景：窑车已齐装（逐层明细登满）+ 空桩接通，随后 N 个会话同时对同一窑次发起起烧。
契约（甲路径 + 争用段）：
  - 恰 1 路成功落正式起烧戳（firings.state='firing'、kilns 翻转、firing.start 审计 1 笔）；
  - 败方只留 contention_traces 的 lost 争用痕，正式窑次位禁写；
  - P6 压迫档位默认 120（目标 >110）。

两种运行方式：
  # 进程内自检（临时库，无需起服务；需项目依赖）
  python scripts/race_kf_f04_cart.py --mode inproc --requests 120
  # 对已运行的服务发真实 HTTP 并发双请求（仅用标准库）
  python scripts/race_kf_f04_cart.py --mode http --base-url http://127.0.0.1:12640 --requests 120

退出码：0=验收通过（单成 + 争用痕齐全）；1=双成/逃逸/账实分叉。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MUTEX_KEY = "齐装起烧互斥"
P6_TARGET_MIN = 110  # P6 压迫目标大于 110
DEFAULT_REQUESTS = 120
DEMO_PASSWORD = "kiln-demo"
ACTORS = ["chief", "firer", "inspector"]


def _out(line: str = "") -> None:
    print(line, flush=True)


def _barrier_race_inproc(requests: int, db_path: Path) -> dict:
    """进程内并发：直接调烧成服务起烧口，每线程独立连接。"""
    sys.path.insert(0, str(ROOT))
    os.environ["KILNFIRE_DB"] = str(db_path)

    from backend import auth, db, firing_svc
    from app import create_app, seed_if_empty  # noqa: F401  (确保包可导入)
    from fastapi.testclient import TestClient
    from app import create_app

    conn = db.connect()
    db.init_schema(conn)
    auth.ensure_users(conn)
    seed_if_empty(conn)
    conn.commit()
    conn.close()

    app = create_app()
    with TestClient(app) as client:
        token = client.post("/api/login", json={"username": "chief", "password": DEMO_PASSWORD}).json()["token"]
        h = {"Authorization": f"Bearer {token}"}
        assert client.post("/api/stubs/thermo", headers=h, json={"connected": True, "last_temp_c": 800}).status_code == 200
        assert client.post("/api/stubs/humidity", headers=h, json={"connected": True, "rh_pct": 40}).status_code == 200
        # 种子窑次 2 = F-2024-1108 绑 C-02（8 层）：逐层登满 → 齐装
        for tier in range(1, 9):
            r = client.post("/api/loading", headers=h, json={
                "cart_id": 2, "sagger_code": f"RACE-SCRIPT-T{tier}", "tier": tier, "piece_count": 5})
            assert r.status_code == 200, r.text

    barrier = threading.Barrier(requests)
    outcomes: list[tuple] = []
    lock = threading.Lock()

    def worker(i: int) -> None:
        actor = ACTORS[i % len(ACTORS)]
        barrier.wait()
        try:
            row = firing_svc.start_firing(2, {"username": actor, "display_name": actor, "role": "firer"})
            with lock:
                outcomes.append(("ok", actor, row.get("state")))
        except Exception as exc:  # noqa: BLE001
            status = getattr(exc, "status_code", None)
            detail = getattr(exc, "detail", str(exc))
            with lock:
                outcomes.append(("http" if status else "error", actor, status, str(detail)))

    threads = [threading.Thread(target=worker, args=(i,), name=f"race-{i}") for i in range(requests)]
    t0 = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    elapsed = time.time() - t0
    assert all(not t.is_alive() for t in threads), "部分竞争线程超时"

    conn = db.connect()
    try:
        firing = db.one(conn, "SELECT state FROM firings WHERE id=2")
        kiln = db.one(conn, "SELECT status FROM kilns WHERE id=?", (2,))
        audits = db.rows(conn, "SELECT actor FROM audit_events WHERE action='firing.start' AND entity='firing:2'")
        traces = db.rows(conn, "SELECT result, COUNT(*) AS c FROM contention_traces WHERE lock_key=? GROUP BY result", (MUTEX_KEY,))
        holders = db.rows(conn, "SELECT holder FROM lock_holders WHERE lock_key=?", (MUTEX_KEY,))
        trace_total = db.one(conn, "SELECT COUNT(*) AS c FROM contention_traces WHERE lock_key=?", (MUTEX_KEY,))["c"]
    finally:
        conn.close()

    return _verdict(outcomes, firing, kiln, audits, traces, holders, trace_total, elapsed, requests)


def _http_request(base: str, method: str, path: str, token: str | None = None, body: dict | None = None, timeout: float = 60):
    url = base.rstrip("/") + path
    data = json.dumps(body or {}).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8")
            return resp.status, (json.loads(text) if text else {})
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(text)
        except json.JSONDecodeError:
            return exc.code, {"detail": text}


def _barrier_race_http(base_url: str, requests: int) -> dict:
    """真实 HTTP 并发：建专用齐装窑车/窑次，再 N 路齐发起烧。"""
    setup_status, login = _http_request(base_url, "POST", "/api/login", body={"username": "chief", "password": DEMO_PASSWORD})
    assert setup_status == 200, f"chief 登录失败: {setup_status} {login}"
    chief_token = login["token"]

    for path, payload in (
        ("/api/stubs/thermo", {"connected": True, "last_temp_c": 810}),
        ("/api/stubs/humidity", {"connected": True, "rh_pct": 41}),
    ):
        st, body = _http_request(base_url, "POST", path, token=chief_token, body=payload)
        assert st == 200, f"空桩接通失败 {path}: {st} {body}"

    stamp = time.strftime("%m%d%H%M%S")
    cart_code = f"KF04-RACE-{stamp}"
    st, cart = _http_request(base_url, "POST", "/api/carts", token=chief_token,
                             body={"code": cart_code, "shelf_tiers": 8})
    assert st == 200, f"建竞争窑车失败: {st} {cart}"
    cart_id = cart["id"]
    for tier in range(1, 9):
        st, body = _http_request(
            base_url, "POST", "/api/loading", token=chief_token,
            body={"cart_id": cart_id, "sagger_code": f"{cart_code}-T{tier}", "tier": tier, "piece_count": 5},
        )
        assert st == 200, f"登明细失败 tier={tier}: {st} {body}"

    run_no = f"KF04-RACE-FIRE-{stamp}"
    st, firing = _http_request(base_url, "POST", "/api/firings", token=chief_token, body={
        "kiln_id": 1, "cart_id": cart_id, "run_no": run_no, "target_peak_c": 1260})
    assert st == 200, f"开窑次失败: {st} {firing}"
    fid = firing["id"]

    tokens = {}
    for actor in ACTORS:
        st, lg = _http_request(base_url, "POST", "/api/login", body={"username": actor, "password": DEMO_PASSWORD})
        assert st == 200, f"{actor} 登录失败"
        tokens[actor] = lg["token"]

    barrier = threading.Barrier(requests)
    outcomes: list[tuple] = []
    lock = threading.Lock()

    def worker(i: int) -> None:
        actor = ACTORS[i % len(ACTORS)]
        barrier.wait()
        status, body = _http_request(base_url, "POST", f"/api/firings/{fid}/start", token=tokens[actor], body={})
        with lock:
            if status == 200:
                outcomes.append(("ok", actor, body.get("state")))
            else:
                outcomes.append(("http", actor, status, str(body.get("detail", body))))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(requests)]
    t0 = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    elapsed = time.time() - t0

    st, after = _http_request(base_url, "GET", f"/api/firings/{fid}", token=chief_token)
    st2, locks = _http_request(base_url, "GET", "/api/locks", token=chief_token)
    assert st == 200 and st2 == 200
    holders = [h for h in locks.get("holders", []) if h.get("lock_key") == MUTEX_KEY]
    traces = [t for t in locks.get("traces", []) if t.get("lock_key") == MUTEX_KEY]
    from collections import Counter
    trace_group = Counter(t["result"] for t in traces)
    # /api/locks 只回最近 50 条 traces；压迫 120 路时以看板/审计侧复核正式单数
    st3, audits_resp = _http_request(base_url, "GET", "/api/audit?limit=500", token=chief_token)
    start_audits = [a for a in audits_resp.get("items", [])
                    if a.get("action") == "firing.start" and a.get("entity") == f"firing:{fid}"]
    kiln_state = None
    st4, kilns = _http_request(base_url, "GET", "/api/kilns", token=chief_token)
    if st4 == 200:
        kiln_state = next((k["status"] for k in kilns["items"] if k["id"] == 1), None)

    return _verdict(outcomes, {"state": after.get("state")}, {"status": kiln_state},
                   start_audits, [{"result": k, "c": v} for k, v in trace_group.items()],
                   holders, len(traces), elapsed, requests, trace_capped=True)


def _verdict(outcomes, firing, kiln, audits, traces_group, holders, trace_total, elapsed, requests,
             trace_capped: bool = False) -> dict:
    oks = [o for o in outcomes if o[0] == "ok"]
    http_rej = [o for o in outcomes if o[0] == "http"]
    errors = [o for o in outcomes if o[0] == "error"]
    lost = next((t["c"] for t in traces_group if t["result"] == "lost"), 0)
    won = next((t["c"] for t in traces_group if t["result"] == "won"), 0)

    checks = {
        "并发路数 > 110(P6)": requests > P6_TARGET_MIN,
        "无逃逸异常": not errors,
        "恰 1 路成功落戳": len(oks) == 1,
        "成功态为 firing": bool(oks and oks[0][2] == "firing"),
        "败路全部 409": all(o[2] == 409 for o in http_rej) and len(http_rej) == requests - 1,
        "窑次主表 state=firing": (firing or {}).get("state") == "firing",
        "窑炉状态翻转 firing": (kiln or {}).get("status") == "firing",
        "firing.start 审计恰 1 笔": len(audits) == 1,
        "存在 lost 争用痕": lost >= 1,
        "占位赛后释放": len(holders) == 0,
    }
    if not trace_capped:
        checks["争用痕逐路一笔(won+lost=N)"] = (won + lost) == requests and trace_total == requests
        checks["胜方 won 争用痕恰 1 笔"] = won == 1
        checks["败方 lost 争用痕=N-1"] = lost == requests - 1

    passed = all(checks.values())
    _out("=" * 72)
    _out("kilnfire-04 · race_kf_f04_cart 齐装起烧互斥压迫报告")
    _out(f"占位键: {MUTEX_KEY}")
    _out(f"并发路数: {requests}（P6 目标 > {P6_TARGET_MIN}）  耗时 {elapsed:.2f}s")
    _out(f"成功 {len(oks)} 路: {oks[:3]}")
    _out(f"HTTP 拒绝 {len(http_rej)} 路；逃逸异常 {len(errors)} 路")
    if errors:
        _out("  异常样例: " + " | ".join(str(e) for e in errors[:3]))
    _out(f"窑次 state={ (firing or {}).get('state')!r}  窑炉 status={(kiln or {}).get('status')!r}")
    _out(f"firing.start 审计笔数={len(audits)}")
    _out(f"争用痕: won={won} lost={lost} total={trace_total}{'（HTTP 模式锁页仅回最近50条）' if trace_capped else ''}")
    _out(f"残留占位 holder 数={len(holders)}")
    _out("-" * 72)
    for name, ok in checks.items():
        _out(f"  [{'PASS' if ok else 'FAIL'}] {name}")
    _out("=" * 72)
    _out(f"结论: {'验收通过 —— 未齐装/争用双成已堵住，正式起烧戳单落' if passed else '验收失败 —— 存在双成或账实分叉，禁止收工'}")
    return {"passed": passed, "checks": checks, "oks": len(oks), "errors": len(errors),
            "lost": lost, "won": won, "requests": requests}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="kilnfire-04 齐装起烧互斥并发压迫脚本")
    parser.add_argument("--mode", choices=["inproc", "http"], default="inproc")
    parser.add_argument("--requests", type=int, default=DEFAULT_REQUESTS, help=f"并发路数（默认 {DEFAULT_REQUESTS}，P6 须 >110）")
    parser.add_argument("--base-url", default="http://127.0.0.1:12640")
    parser.add_argument("--db", default=None, help="inproc 模式数据库路径（默认临时库）")
    args = parser.parse_args(argv)

    if args.requests <= 110:
        _out(f"[warn] P6 压迫目标大于 110，当前 --requests={args.requests} 不达标；仍执行但结论含该项 FAIL。")

    if args.mode == "inproc":
        import tempfile
        db_path = Path(args.db) if args.db else Path(tempfile.mkdtemp(prefix="kf04_race_")) / "race.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            result = _barrier_race_inproc(args.requests, db_path)
        except ModuleNotFoundError as exc:
            _out(f"[FATAL] inproc 模式需要项目依赖（fastapi/pytest 等）：{exc}")
            _out("        请用 /workspace/.venv/bin/python 运行，或改用 --mode http 打已启动服务。")
            return 2
    else:
        try:
            result = _barrier_race_http(args.base_url, args.requests)
        except AssertionError as exc:
            _out(f"[FATAL] HTTP 场景准备失败: {exc}")
            return 2
        except Exception as exc:  # noqa: BLE001
            _out(f"[FATAL] HTTP 竞争执行异常: {type(exc).__name__}: {exc}")
            return 2

    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
