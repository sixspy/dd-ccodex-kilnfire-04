"""kilnfire-04 · 失败测甲（分册一）：窑车未齐装禁起烧落窑次。

题号：kilnfire-04
能力主链：窑车未齐装禁起烧落窑次。

盯点（甲）：
- 夹具「窑车未齐装却落正式起烧」：种子草稿窑次 F-2024-1108 绑窑车 C-02（8 层），
  装窑边 loading_lines 无一笔明细，空桩接通 —— 修复前 start 直接 200 落正式起烧戳。
- 齐装口径：装窑边按窑车层位 1..shelf_tiers 逐层有匣钵明细（齐套），
  与窑次主表 firings.cart_id 在同一连接/同一事务窗口对读。
- 未齐装时：起烧必须 409；firings.state 不得进 'firing'、kilns.status 不得翻转、
  不得写 firing.start 审计、窑次主表行数不得增加（甲路径：校验与正式落表同事务，零落笔）。
- 窑车 status='loaded' 只是看板角标，不得冒充齐装完成。

红阶段预期：本文件在修复前全部失败（现有 start_firing 只查测温/湿度空桩）。
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
MUTEX_KEY = "齐装起烧互斥"  # 争用段占位键（与 locks_svc 常量逐字一致）


@pytest.fixture()
def client(tmp_path, monkeypatch):
    dbfile = tmp_path / "kf04_cart_ready.db"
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


def _login(client: TestClient, username: str = "chief", password: str = "kiln-demo") -> dict:
    r = client.post("/api/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _connect_stubs(client: TestClient, h: dict) -> None:
    r1 = client.post("/api/stubs/thermo", headers=h, json={"connected": True, "last_temp_c": 820})
    r2 = client.post("/api/stubs/humidity", headers=h, json={"connected": True, "rh_pct": 42})
    assert r1.status_code == 200 and r2.status_code == 200


def _add_tier_lines(client: TestClient, h: dict, cart_id: int, tiers: int,
                    per_tier: int = 4, prefix: str = "SG-KF04") -> None:
    """按层位 1..tiers 逐层登记装窑明细（齐套口径：每层至少一笔有效匣钵）。"""
    for tier in range(1, tiers + 1):
        r = client.post(
            "/api/loading",
            headers=h,
            json={
                "cart_id": cart_id,
                "firing_id": None,
                "sagger_code": f"{prefix}-C{cart_id}-T{tier}",
                "tier": tier,
                "piece_count": per_tier,
            },
        )
        assert r.status_code == 200, r.text


def _connect_db():
    from backend import db

    return db.connect()


def _scalar(conn, sql: str, args: tuple = ()):
    return conn.execute(sql, args).fetchone()[0]


def test_fixture_unready_seed_draft_start_must_not_land_formal_stamp(client):
    """事故复现夹具：未齐装（装窑边 0 明细）却已具备空桩条件。

    期望（甲路径）：起烧被拒且正式起烧戳零落笔。修复前实际为 200/state=firing。
    """
    h = _login(client)
    _connect_stubs(client, h)

    firings = client.get("/api/firings", headers=h).json()["items"]
    target = next(f for f in firings if f["run_no"] == "F-2024-1108")
    assert target["id"] == 2 and target["cart_id"] == 2 and target["state"] == "draft"

    conn = _connect_db()
    try:
        table_exists = _scalar(
            conn,
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='loading_lines'",
        )
        assert table_exists == 0 or _scalar(
            conn, "SELECT COUNT(*) FROM loading_lines WHERE cart_id=2"
        ) == 0
    finally:
        conn.close()

    r = client.post(f"/api/firings/{target['id']}/start", headers=h, json={})
    assert r.status_code == 409, (
        f"窑车未齐装必须拒绝起烧（409），实际 HTTP {r.status_code}: {r.text}"
    )
    detail = r.json().get("detail", "")
    assert any(k in detail for k in ("齐装", "齐套", "未装")), f"拒绝理由须点明齐装口径: {detail}"

    conn = _connect_db()
    try:
        state = _scalar(conn, "SELECT state FROM firings WHERE id=?", (target["id"],))
        assert state == "draft", f"正式起烧戳零落笔：窑次 state 被写成 {state!r}"
        kiln_status = _scalar(conn, "SELECT status FROM kilns WHERE id=?", (target["kiln_id"],))
        assert kiln_status == "idle", f"窑炉状态不得随未齐装起烧翻转: {kiln_status!r}"
        n_start_audit = _scalar(
            conn,
            "SELECT COUNT(*) FROM audit_events WHERE action='firing.start' AND entity=?",
            (f"firing:{target['id']}",),
        )
        assert n_start_audit == 0, "被齐装闸拒绝的起烧不得写 firing.start 审计"
        n_formal = _scalar(conn, "SELECT COUNT(*) FROM firings WHERE state='firing'")
        assert n_formal == 0, "不得存在正式 firing 态窑次行"
        n_firings = _scalar(conn, "SELECT COUNT(*) FROM firings")
        assert n_firings == 2, "甲路径：校验失败则正式窑次主表零落笔，行数应仍为种子 2"
    finally:
        conn.close()


def test_loaded_status_badge_must_not_count_as_complete_loading(client):
    """角标冒充防线：carts.status='loaded'（窑车装窑页角标）为真，
    但装窑边层位不齐 → 起烧仍必须被拒。值班不得用看板/车档角标冒充齐装完成。"""
    h = _login(client)
    _connect_stubs(client, h)

    occ = client.post("/api/carts/2/occupy", headers=h, json={})
    assert occ.status_code == 200, occ.text
    assert occ.json()["status"] == "loaded"

    r = client.post("/api/firings/2/start", headers=h, json={})
    assert r.status_code == 409, f"loaded 角标不能替代齐装: {r.status_code} {r.text}"
    assert "齐装" in r.json().get("detail", "") or "齐套" in r.json().get("detail", "")

    conn = _connect_db()
    try:
        assert _scalar(conn, "SELECT state FROM firings WHERE id=2") == "draft"
        assert _scalar(conn, "SELECT status FROM kilns WHERE id=2") == "idle"
    finally:
        conn.close()


def test_partial_tier_coverage_is_unready_and_names_missing_tiers(client):
    """C-01 共 6 层，装窑边只登记 1..5 层（缺第 6 层位）→ 未齐装，
    拒绝理由须点名缺失层位，便于值班补装。"""
    h = _login(client)
    _connect_stubs(client, h)
    _add_tier_lines(client, h, cart_id=1, tiers=5)  # C-01 shelf_tiers=6

    cr = client.post(
        "/api/firings",
        headers=h,
        json={
            "kiln_id": 1,
            "cart_id": 1,
            "glaze_batch_id": None,
            "run_no": "KF04-A-PARTIAL-T6",
            "target_peak_c": 1260,
            "note": "甲测：缺第6层",
        },
    )
    assert cr.status_code == 200, cr.text
    fid = cr.json()["id"]

    r = client.post(f"/api/firings/{fid}/start", headers=h, json={})
    assert r.status_code == 409, r.text
    detail = r.json().get("detail", "")
    assert "6" in detail and any(k in detail for k in ("缺", "齐装", "层")), detail

    conn = _connect_db()
    try:
        assert _scalar(conn, "SELECT state FROM firings WHERE id=?", (fid,)) == "draft"
    finally:
        conn.close()


def test_full_tier_coverage_passes_both_gates_and_lands_stamp(client):
    """正控：C-03 共 5 层逐层登满（装窑边齐套）+ 空桩接通 → 齐装闸与空桩闸皆过，
    起烧 200 并落正式戳。证明闸口不是一刀切禁烧。"""
    h = _login(client)
    _connect_stubs(client, h)
    _add_tier_lines(client, h, cart_id=3, tiers=5)  # C-03 shelf_tiers=5

    cr = client.post(
        "/api/firings",
        headers=h,
        json={
            "kiln_id": 3,
            "cart_id": 3,
            "glaze_batch_id": None,
            "run_no": "KF04-A-READY-OK",
            "target_peak_c": 1250,
        },
    )
    assert cr.status_code == 200, cr.text
    fid = cr.json()["id"]

    r = client.post(f"/api/firings/{fid}/start", headers=h, json={})
    assert r.status_code == 200, f"齐装且空桩就绪应放行: {r.text}"
    assert r.json()["state"] == "firing"

    conn = _connect_db()
    try:
        assert _scalar(conn, "SELECT status FROM kilns WHERE id=3") == "firing"
        assert _scalar(
            conn,
            "SELECT COUNT(*) FROM audit_events WHERE action='firing.start' AND entity=?",
            (f"firing:{fid}",),
        ) == 1
    finally:
        conn.close()


def test_cart_readiness_gate_endpoint_cross_reads_loading_edge(client):
    """窑车装窑服务侧闸口：GET /api/carts/{id}/readiness 在同一连接对读
    carts 主档与 loading_lines 装窑边，给出齐套结论与缺层清单。"""
    h = _login(client)

    r = client.get("/api/carts/2/readiness", headers=h)
    assert r.status_code == 200, f"窑车齐装闸口缺失: {r.status_code} {r.text}"
    body = r.json()
    assert body["ready"] is False
    assert body["cart_code"] == "C-02"
    assert body["required_tiers"] == 8
    assert body["missing_tiers"] == [1, 2, 3, 4, 5, 6, 7, 8]
    assert body["covered_tiers"] == []

    _add_tier_lines(client, h, cart_id=2, tiers=8)
    body = client.get("/api/carts/2/readiness", headers=h).json()
    assert body["ready"] is True
    assert body["missing_tiers"] == []
    assert body["covered_tiers"] == [1, 2, 3, 4, 5, 6, 7, 8]
    assert body["line_count"] == 8 and body["piece_count"] == 32


def test_cross_table_join_follows_firing_bound_cart_not_any_loaded_cart(client):
    """跨表联查口径（补叙丁）：齐装结论必须沿 窑次主表.firings.cart_id →
    窑车主档.carts.id → 装窑边.loading_lines.cart_id 同窗对读。
    给别的窑车登满明细，不能让本窑次绑定的未齐窑车蒙混过关。"""
    h = _login(client)
    _connect_stubs(client, h)
    # 给 C-01（6 层）登满 —— 它是齐的；但目标窑次绑的是 C-02（8 层，空）
    _add_tier_lines(client, h, cart_id=1, tiers=6)

    cr = client.post(
        "/api/firings",
        headers=h,
        json={
            "kiln_id": 2,
            "cart_id": 2,
            "glaze_batch_id": 2,
            "run_no": "KF04-A-JOIN-CART2",
            "target_peak_c": 1240,
        },
    )
    assert cr.status_code == 200, cr.text
    fid = cr.json()["id"]

    r = client.post(f"/api/firings/{fid}/start", headers=h, json={})
    assert r.status_code == 409, f"联查必须跟随窑次绑定车: {r.status_code} {r.text}"
    assert "C-02" in r.json().get("detail", "") or "缺" in r.json().get("detail", "")

    # 反证：把 C-02 也登满后同一窑次即可起烧
    _add_tier_lines(client, h, cart_id=2, tiers=8)
    r2 = client.post(f"/api/firings/{fid}/start", headers=h, json={})
    assert r2.status_code == 200, f"绑定车齐装后应放行: {r2.text}"
    assert r2.json()["state"] == "firing"


def test_key_placeholder_is_the_designated_mutex_key_string():
    """占位键逐字钉死：齐装起烧互斥（争用段分册使用，不在取舍册正文展开）。"""
    assert MUTEX_KEY == "齐装起烧互斥"
    locks_src = (ROOT / "backend" / "locks_svc.py").read_text(encoding="utf-8")
    assert MUTEX_KEY in locks_src, "锁争用服务必须以占位键「齐装起烧互斥」起笔"
    firing_src = (ROOT / "backend" / "firing_svc.py").read_text(encoding="utf-8")
    assert MUTEX_KEY in firing_src, "烧成服务起烧闸必须接入同一占位键互斥"
