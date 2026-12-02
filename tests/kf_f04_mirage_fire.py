"""kilnfire-04 · 失败测乙（分册二）：窑次看板页不得把未齐装映成可起烧假绿。

盯点（乙）：
- 窑次看板数据口 GET /api/firings 必须携带由装窑边 × 窑次主表同窗对读出的
  齐装结论：cart_ready / fire_ready / blockers / missing_tiers；
  即使 carts.status='loaded' 角标为绿，cart_ready 仍必须为 False。
- 前端页 frontend/js/views/firing_board.js（经 /assets 实际serve 的同一份）
  必须消费 cart_ready/fire_ready 渲染真红/真绿并禁用未齐装窑次的「起烧」钮；
  禁止只按窑车状态角标或窑次 state 给可起烧假绿。

红阶段预期：修复前 /api/firings 无齐装字段，firing_board.js 起烧钮无禁用、
无齐装列 —— 本文件失败。
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
BOARD_VIEW = ROOT / "frontend" / "js" / "views" / "firing_board.js"
CART_VIEW = ROOT / "frontend" / "js" / "views" / "cart_load.js"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    dbfile = tmp_path / "kf04_mirage.db"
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


def _login(client: TestClient) -> dict:
    r = client.post("/api/login", json={"username": "chief", "password": "kiln-demo"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _connect_stubs(client: TestClient, h: dict) -> None:
    assert client.post("/api/stubs/thermo", headers=h, json={"connected": True, "last_temp_c": 800}).status_code == 200
    assert client.post("/api/stubs/humidity", headers=h, json={"connected": True, "rh_pct": 40}).status_code == 200


def _add_tier_lines(client: TestClient, h: dict, cart_id: int, tiers: int) -> None:
    for tier in range(1, tiers + 1):
        r = client.post(
            "/api/loading",
            headers=h,
            json={"cart_id": cart_id, "sagger_code": f"MG-C{cart_id}-T{tier}",
                  "tier": tier, "piece_count": 6},
        )
        assert r.status_code == 200, r.text


def _board_by_run(client: TestClient, h: dict, run_no: str) -> dict:
    items = client.get("/api/firings", headers=h).json()["items"]
    return next(it for it in items if it["run_no"] == run_no)


def test_board_payload_does_not_fake_green_for_loaded_badge_but_unready_cart(client):
    """假绿核心场景：C-02 角标 status='loaded'（看板/车页会显示已装），
    装窑边 0 明细，空桩已通。看板行必须 cart_ready=False、fire_ready=False，
    且 blockers 点名齐装缺层。"""
    h = _login(client)
    _connect_stubs(client, h)
    assert client.post("/api/carts/2/occupy", headers=h, json={}).status_code == 200

    it = _board_by_run(client, h, "F-2024-1108")
    assert it["cart_status"] == "loaded"  # 角标确实是绿的
    assert it.get("cart_ready") is False, "看板必须把未齐装映为 cart_ready=False"
    assert it.get("fire_ready") is False, "未齐装不得给出可起烧 fire_ready=True 假绿"
    blockers = it.get("blockers") or []
    assert any("齐装" in b or "齐套" in b or "缺" in b for b in blockers), blockers
    assert it.get("missing_tiers") == [1, 2, 3, 4, 5, 6, 7, 8]


def test_board_payload_is_green_only_when_cart_complete_and_stubs_live(client):
    """真绿正控：C-03 五层登满 + 空桩接通 + 草稿窑次 → cart_ready/fire_ready 皆 True。"""
    h = _login(client)
    _connect_stubs(client, h)
    _add_tier_lines(client, h, cart_id=3, tiers=5)
    cr = client.post(
        "/api/firings",
        headers=h,
        json={"kiln_id": 3, "cart_id": 3, "run_no": "KF04-B-TRUE-GREEN", "target_peak_c": 1250},
    )
    assert cr.status_code == 200, cr.text

    it = _board_by_run(client, h, "KF04-B-TRUE-GREEN")
    assert it["cart_ready"] is True
    assert it["fire_ready"] is True
    assert (it.get("blockers") or []) == []
    assert it.get("missing_tiers") == []
    assert it.get("covered_tiers") == [1, 2, 3, 4, 5]


def test_board_payload_keeps_red_when_cart_ready_but_stub_disconnected(client):
    """齐装但空桩未通：看板仍不得给可起烧绿（fire_ready 是齐装×空桩×状态的合取）。"""
    h = _login(client)
    _add_tier_lines(client, h, cart_id=1, tiers=6)  # 不齐的只有空桩
    cr = client.post(
        "/api/firings",
        headers=h,
        json={"kiln_id": 1, "cart_id": 1, "run_no": "KF04-B-STUB-RED", "target_peak_c": 1260},
    )
    assert cr.status_code == 200, cr.text

    it = _board_by_run(client, h, "KF04-B-STUB-RED")
    assert it["cart_ready"] is True
    assert it["fire_ready"] is False
    blockers = " | ".join(it.get("blockers") or [])
    assert "空桩" in blockers or "测温" in blockers or "湿度" in blockers, blockers


def test_served_board_page_consumes_readiness_and_disables_start(client):
    """窑次看板页源码（含经 /assets 实际发布的副本）必须：
    1) 消费 cart_ready / fire_ready；
    2) 有齐装真红/真绿标记，且绿色只绑 cart_ready；
    3) 起烧按钮在 !fire_ready 时禁用 —— 杜绝未齐装点得起的假绿入口。"""
    h = _login(client)
    served = client.get("/assets/js/views/firing_board.js", headers=h)
    assert served.status_code == 200
    src = served.text
    on_disk = BOARD_VIEW.read_text(encoding="utf-8")
    assert "cart_ready" in src and "cart_ready" in on_disk
    assert "fire_ready" in src and "fire_ready" in on_disk
    # 齐装列：红绿 class 必须绑齐装结论，而不是绑 carts.status / state 角标
    assert "齐装" in src
    assert ":class=" in src and "cart_ready" in src
    assert "tag-ok" in src and "tag-bad" in src
    # 起烧钮禁用闸
    assert ":disabled=\"!it.fire_ready\"" in src, "起烧按钮必须按 fire_ready 禁用"
    # 未齐装缺层必须上屏，不允许只弹一个笼统报错
    assert "missing_tiers" in src or "blockers" in src


def test_cart_load_page_shows_tier_kit_not_only_status_badge(client):
    """窑车装窑页（巡页第一站）必须展示装窑齐套层位对读结果，
    而不是只把 carts.status 角标当完成度。"""
    h = _login(client)
    served = client.get("/assets/js/views/cart_load.js", headers=h)
    assert served.status_code == 200
    src = served.text
    on_disk = CART_VIEW.read_text(encoding="utf-8")
    assert "ready" in src and "missing_tiers" in src, "窑车装窑页须消费齐装结论/缺层"
    assert "齐套" in src or "齐装" in src
    assert "ready" in on_disk and "missing_tiers" in on_disk

    carts = client.get("/api/carts", headers=h).json()["items"]
    c2 = next(c for c in carts if c["code"] == "C-02")
    assert c2["ready"] is False and c2["required_tiers"] == 8 and c2["missing_tiers"] == list(range(1, 9))
