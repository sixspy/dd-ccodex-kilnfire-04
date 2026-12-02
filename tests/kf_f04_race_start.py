"""kilnfire-04 · 争用失败测（分册三）：占位键「齐装起烧互斥」两路抢锁不得双成。

盯点（争用段，单独起笔）：
- 两个会话（chief / firer）用 Barrier 同时对同一齐装窑次发起起烧；
  无锁时修复前两路都 200、正式窑次位双写（state 两次翻转、两条 firing.start 审计）。
- 修复后：占位键「齐装起烧互斥」原子互斥 —— 恰一路成功落正式戳；
  败方会话只留 contention_traces 的 lost 争用痕，正式窑次位（firings/kilns/
  firing.start 审计）禁写。
- P6 压迫：120 路并发（目标 >110）同样只许一单正式起烧。
- 锁争用服务的原子占位原语本身：N 线程同抢一键，恰 1 个 acquired。

红阶段预期：修复前 start_firing 不接锁、不写争用痕，双路皆成 → 本文件失败。
"""
from __future__ import annotations

import threading
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
MUTEX_KEY = "齐装起烧互斥"
P6_PRESSURE = 120  # P6 压迫目标大于 110


@pytest.fixture()
def env_db(tmp_path, monkeypatch):
    dbfile = tmp_path / "kf04_race.db"
    monkeypatch.setenv("KILNFIRE_DB", str(dbfile))

    from backend import auth, db
    from app import create_app, seed_if_empty

    conn = db.connect()
    db.init_schema(conn)
    auth.ensure_users(conn)
    seed_if_empty(conn)
    conn.commit()
    conn.close()

    application = create_app()
    with TestClient(application) as c:
        yield c


def _login(client: TestClient, username: str = "chief") -> dict:
    r = client.post("/api/login", json={"username": username, "password": "kiln-demo"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _prepare_ready_firing(client: TestClient, h: dict, cart_id: int = 2, tiers: int = 8,
                          firing_id: int = 2) -> None:
    """把竞争窑次绑的窑车逐层登满并接通空桩 —— 让齐装闸放行，
    使竞争焦点落在「齐装起烧互斥」锁上而非齐装校验。"""
    assert client.post("/api/stubs/thermo", headers=h, json={"connected": True, "last_temp_c": 800}).status_code == 200
    assert client.post("/api/stubs/humidity", headers=h, json={"connected": True, "rh_pct": 40}).status_code == 200
    for tier in range(1, tiers + 1):
        r = client.post(
            "/api/loading",
            headers=h,
            json={"cart_id": cart_id, "sagger_code": f"RACE-C{cart_id}-T{tier}",
                  "tier": tier, "piece_count": 5},
        )
        assert r.status_code == 200, r.text
    firings = client.get("/api/firings", headers=h).json()["items"]
    target = next(f for f in firings if f["id"] == firing_id)
    assert target["state"] == "draft" and target["cart_id"] == cart_id


def _race_start(firing_id: int, actors: list[str]):
    """在独立线程里直接调烧成服务起烧口（每线程各自 db.connect），Barrier 齐发。"""
    from backend import firing_svc

    barrier = threading.Barrier(len(actors))
    outcomes: list[tuple] = []
    outcomes_lock = threading.Lock()

    def worker(actor: str) -> None:
        barrier.wait()
        try:
            row = firing_svc.start_firing(firing_id, {"username": actor, "display_name": actor, "role": "firer"})
            with outcomes_lock:
                outcomes.append(("ok", actor, row.get("state")))
        except HTTPException as exc:
            with outcomes_lock:
                outcomes.append(("http", actor, exc.status_code, str(exc.detail)))
        except Exception as exc:  # noqa: BLE001 —— 竞争中任何逃逸都要在断言里曝光
            with outcomes_lock:
                outcomes.append(("error", actor, f"{type(exc).__name__}: {exc}"))

    threads = [threading.Thread(target=worker, args=(a,), name=f"race-{a}") for a in actors]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert all(not t.is_alive() for t in threads), "竞争线程超时未结束"
    return outcomes


def _lock_state():
    from backend import db

    conn = db.connect()
    try:
        holders = db.rows(conn, "SELECT * FROM lock_holders WHERE lock_key=?", (MUTEX_KEY,))
        traces = db.rows(
            conn,
            "SELECT actor, result, COUNT(*) AS c FROM contention_traces WHERE lock_key=? GROUP BY actor, result ORDER BY actor",
            (MUTEX_KEY,),
        )
        trace_rows = db.rows(conn, "SELECT actor, result FROM contention_traces WHERE lock_key=?", (MUTEX_KEY,))
        formal_audits = db.rows(
            conn,
            "SELECT actor FROM audit_events WHERE action='firing.start' AND entity=?",
            ("firing:2",),
        )
        firing = db.one(conn, "SELECT state FROM firings WHERE id=2")
        kiln = db.one(conn, "SELECT status FROM kilns WHERE id=?", (2,))
        return holders, traces, trace_rows, formal_audits, firing, kiln
    finally:
        conn.close()


def test_two_sessions_race_mutex_single_formal_start_and_loser_trace(env_db):
    """两路（chief / firer）齐抢占位键：修复前双成（红）；修复后恰一胜，
    败方只留 lost 争用痕，正式窑次位禁写。"""
    client = env_db
    h = _login(client, "chief")
    _prepare_ready_firing(client, h)

    outcomes = _race_start(2, ["chief", "firer"])

    oks = [o for o in outcomes if o[0] == "ok"]
    http_rejects = [o for o in outcomes if o[0] == "http"]
    errors = [o for o in outcomes if o[0] == "error"]
    assert not errors, f"竞争中出现非 HTTP 异常（SQLite 锁逃逸等）: {errors}"
    assert len(oks) == 1, f"两路抢锁不得双成：成功 {len(oks)} 路,  outcomes={outcomes}"
    assert oks[0][2] == "firing"
    assert len(http_rejects) == 1
    assert http_rejects[0][2] == 409, f"败方应得 409 争用/状态拒绝: {http_rejects}"

    holders, traces, trace_rows, audits, firing, kiln = _lock_state()
    assert firing["state"] == "firing"
    assert kiln["status"] == "firing"
    assert len(audits) == 1, f"正式起烧审计只许一笔: {audits}"
    lost = [t for t in trace_rows if t["result"] == "lost"]
    won = [t for t in trace_rows if t["result"] == "won"]
    assert len(lost) == 1, f"败方会话必须只留一条 lost 争用痕: {trace_rows}"
    assert len(won) == 1, f"胜方留一条 won 痕: {trace_rows}"
    assert {t["actor"] for t in trace_rows} == {"chief", "firer"}
    # 胜方在 finally 释放占位；败方从未持锁 → 赛后占位表无残留
    assert holders == [], f"互斥占位赛后应释放干净: {holders}"


def test_p6_pressure_burst_over_110_single_winner(env_db):
    """P6 压迫：120 路并发双请求式起烧（目标 >110）。
    无论锁竞争还是赛后状态闸，正式起烧必须恰好一单，争用痕逐路可追。"""
    assert P6_PRESSURE > 110
    client = env_db
    h = _login(client, "chief")
    _prepare_ready_firing(client, h)

    actors = ["chief", "firer", "inspector"]
    burst = [actors[i % len(actors)] for i in range(P6_PRESSURE)]
    outcomes = _race_start(2, burst)

    oks = [o for o in outcomes if o[0] == "ok"]
    errors = [o for o in outcomes if o[0] == "error"]
    http_rejects = [o for o in outcomes if o[0] == "http"]
    assert not errors, f"{P6_PRESSURE} 路压迫出现逃逸异常: {errors[:3]}"
    assert len(outcomes) == P6_PRESSURE
    assert len(oks) == 1, f"压迫 {P6_PRESSURE} 路只许 1 单正式起烧，实际成功 {len(oks)}: {oks[:5]}"
    assert all(o[2] == 409 for o in http_rejects), "所有败路必须是 409（争用或已起烧状态闸）"

    holders, _grouped, trace_rows, audits, firing, kiln = _lock_state()
    assert firing["state"] == "firing" and kiln["status"] == "firing"
    assert len(audits) == 1, f"压迫下正式起烧审计仍只许一笔: {len(audits)}"
    lost = [t for t in trace_rows if t["result"] == "lost"]
    assert len(lost) >= 1, "高并发下必须产生 lost 争用痕"
    # 每一路起烧尝试都在争用段留下且仅留下一条痕（won/lost），可对读
    assert len(trace_rows) == P6_PRESSURE, f"争用痕应逐路一笔: traces={len(trace_rows)}"
    assert holders == [], f"压迫赛后占位不得残留: {holders}"


def test_mutex_primitive_atomic_claim_has_single_claimer(monkeypatch, tmp_path):
    """锁争用服务原子占位原语：N 线程同抢「齐装起烧互斥」，恰 1 个 acquired=True，
    其余各留 lost 痕。这是「无锁双成」缺陷的直接反证。"""
    from backend import db, locks_svc

    claim = getattr(locks_svc, "claim_start_mutex", None)
    assert callable(claim), "locks_svc 必须提供原子占位函数 claim_start_mutex"

    dbfile = tmp_path / "mutex.db"
    monkeypatch.setenv("KILNFIRE_DB", str(dbfile))
    conn = db.connect()
    db.init_schema(conn)
    conn.commit()
    conn.close()

    n = 24
    barrier = threading.Barrier(n)
    results: list[dict] = []
    rlock = threading.Lock()

    def worker(i: int) -> None:
        c = db.connect()
        try:
            barrier.wait()
            # 原子占位选举：胜者持锁直到整轮抢锁结束（不在 worker 内提前释放，
            # 否则释放级联会让后续线程看到无主占位）。
            verdict = claim(c, MUTEX_KEY, f"racer-{i}", ttl_seconds=30)
            with rlock:
                results.append({"i": i, "acquired": bool(verdict.get("acquired")),
                                "actor": f"racer-{i}"})
        finally:
            c.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert all(not t.is_alive() for t in threads)
    winners = [r for r in results if r["acquired"]]
    assert len(results) == n, f"每路都应返回占位结论: {len(results)}/{n}"
    assert len(winners) == 1, f"原子互斥应恰 1 个持锁者，实际 {len(winners)}: {results}"

    c = db.connect()
    try:
        lost = c.execute(
            "SELECT COUNT(*) FROM contention_traces WHERE lock_key=? AND result='lost'",
            (MUTEX_KEY,),
        ).fetchone()[0]
        assert lost == n - 1, f"败方争用痕应为 {n - 1} 条，实际 {lost}"
        holders = db.rows(c, "SELECT holder FROM lock_holders WHERE lock_key=?", (MUTEX_KEY,))
        assert len(holders) == 1 and holders[0]["holder"] == winners[0]["actor"], holders
        # 清理胜者占位（临时库，仅为不留痕）
        locks_svc.release_start_mutex(c, MUTEX_KEY, winners[0]["actor"])
        assert c.execute("SELECT COUNT(*) FROM lock_holders WHERE lock_key=?", (MUTEX_KEY,)).fetchone()[0] == 0
    finally:
        c.close()


def test_race_script_exists_and_names_pressure_target():
    """并发双请求脚本 race_kf_f04_cart 必须随题交付，且内含 >110 压迫档位。"""
    candidates = [
        ROOT / "scripts" / "race_kf_f04_cart.py",
        ROOT / "scripts" / "race_kf_f04_cart",
    ]
    script = next((p for p in candidates if p.exists()), None)
    assert script is not None, "缺少 scripts/race_kf_f04_cart 并发双请求脚本"
    text = script.read_text(encoding="utf-8")
    assert MUTEX_KEY in text
    assert "110" in text and ("120" in text or "P6" in text)
