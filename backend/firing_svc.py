"""烧成窑次起停与状态。"""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend import auth, db
from backend import cart_svc, kiln_svc, locks_svc, stubs_humidity, stubs_thermo

# kilnfire-04 争用段占位键（与 locks_svc.START_MUTEX_KEY 逐字同源）：
# 齐装起烧互斥 —— 两路抢锁只许一路落正式起烧戳。
START_MUTEX_KEY = locks_svc.START_MUTEX_KEY

router = APIRouter(prefix="/api/firings", tags=["firings"])


class FiringIn(BaseModel):
    kiln_id: int
    cart_id: int
    glaze_batch_id: int | None = None
    run_no: str
    target_peak_c: float = Field(gt=400, lt=1500)
    note: str = ""


@router.get("")
def list_firings(_user=Depends(auth.current_user)):
    """窑次看板数据口：每行同窗对读窑次主表 + 窑车 + 装窑边齐套结论，
    投影 cart_ready/fire_ready/blockers，杜绝把角标状态映成可起烧假绿。"""
    conn = db.connect()
    try:
        items = db.rows(
            conn,
            """
            SELECT f.*, k.code AS kiln_code, c.code AS cart_code, c.status AS cart_status,
                   g.batch_no AS glaze_batch_no
            FROM firings f
            JOIN kilns k ON k.id=f.kiln_id
            JOIN carts c ON c.id=f.cart_id
            LEFT JOIN glaze_batches g ON g.id=f.glaze_batch_id
            ORDER BY f.id DESC
            """,
        )
        thermo_on = stubs_thermo.is_connected(conn)
        humid_on = stubs_humidity.is_connected(conn)
        for it in items:
            readiness = cart_svc.evaluate_cart_ready(conn, it["cart_id"])
            it["cart_ready"] = readiness["ready"]
            it["required_tiers"] = readiness["required_tiers"]
            it["covered_tiers"] = readiness["covered_tiers"]
            it["missing_tiers"] = readiness["missing_tiers"]
            blockers: list[str] = []
            if it["state"] not in {"draft", "ready"}:
                blockers.append(f"窑次状态 {it['state']} 不可起烧")
            if not readiness["ready"]:
                blockers.append(readiness["reason"])
            if not thermo_on:
                blockers.append("测温仪空桩未接通，禁止起烧")
            if not humid_on:
                blockers.append("湿度空桩未接通，禁止起烧")
            it["blockers"] = blockers
            it["fire_ready"] = (
                it["state"] in {"draft", "ready"}
                and readiness["ready"]
                and thermo_on
                and humid_on
            )
        conn.commit()  # 懒建 loading_lines 表等 DDL 落盘
        return {"items": items}
    finally:
        conn.close()


@router.get("/{firing_id}")
def get_firing(firing_id: int, _user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        row = db.one(conn, "SELECT * FROM firings WHERE id=?", (firing_id,))
        if not row:
            raise HTTPException(status_code=404, detail="窑次不存在")
        return row
    finally:
        conn.close()


@router.post("")
def create_firing(body: FiringIn, user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        kiln_svc.require_kiln(conn, body.kiln_id)
        cart = db.one(conn, "SELECT * FROM carts WHERE id=?", (body.cart_id,))
        if not cart:
            raise HTTPException(status_code=404, detail="窑车不存在")
        if body.glaze_batch_id:
            glaze = db.one(conn, "SELECT * FROM glaze_batches WHERE id=?", (body.glaze_batch_id,))
            if not glaze or glaze["status"] != "open":
                raise HTTPException(status_code=400, detail="釉料批次不可用")
        now = datetime.now(timezone.utc).isoformat()
        cur = conn.execute(
            """
            INSERT INTO firings(kiln_id, cart_id, glaze_batch_id, run_no, state, sealed,
              target_peak_c, created_at, note)
            VALUES (?,?,?,?, 'draft', 0, ?, ?, ?)
            """,
            (
                body.kiln_id,
                body.cart_id,
                body.glaze_batch_id,
                body.run_no,
                body.target_peak_c,
                now,
                body.note,
            ),
        )
        fid = cur.lastrowid
        conn.execute("UPDATE carts SET status='loaded' WHERE id=?", (body.cart_id,))
        db.audit(conn, user["username"], "firing.create", f"firing:{fid}", body.model_dump())
        conn.commit()
        return db.one(conn, "SELECT * FROM firings WHERE id=?", (fid,))
    finally:
        conn.close()


@router.post("/{firing_id}/start")
def start_firing(firing_id: int, user=Depends(auth.current_user)):
    """起烧闸（kilnfire-04，甲路径锁死）：

    1. 争用段单独起笔：原子选举占位键「齐装起烧互斥」。每路起烧尝试在争用账册
       恰留一笔痕 —— 正式落戳者记 won，其余会话记 lost；败方正式窑次位禁写。
    2. 甲路径：齐装校验（装窑边 loading_lines × 窑次主表 firings 同窗对读）
       与正式起烧落戳（firings.state='firing'、kilns 翻转、firing.start 审计）
       捆在同一 IMMEDIATE 写事务；任一闸不过则回滚，正式窑次零落笔。
    3. 既有空桩闸保留：测温仪/湿度空桩须接通，禁缓存顶替。
    """
    conn = db.connect()
    race_loser = False  # 拿到占位但正式戳已被他路落（晚到重复起烧）→ 记 lost 争用痕
    result_row = None
    try:
        election = locks_svc.elect_start_holder(
            conn, START_MUTEX_KEY, user["username"], ttl_seconds=60
        )
        if not election["acquired"]:
            # 活占位被他路持有：败方会话只留 lost 争用痕，正式窑次位禁写
            locks_svc.record_contention_trace(conn, START_MUTEX_KEY, user["username"], "lost")
            raise HTTPException(
                status_code=409,
                detail="齐装起烧互斥：另一会话正在起烧，本会话仅留起烧争用痕，正式窑次位禁写",
            )
        try:
            # 甲路径事务：BEGIN IMMEDIATE 先取写锁，使窑次主表读取、装窑边同窗对读、
            # 正式落戳在同一写事务窗口内完成，且不与争用段的 IMMEDIATE 占位事务
            # 形成「先读后升级」锁升级死锁。遇 locked 整段重试（失败必回滚，可安全重放）。
            for attempt in range(6):
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    row = db.one(conn, "SELECT * FROM firings WHERE id=?", (firing_id,))
                    if not row:
                        raise HTTPException(status_code=404, detail="窑次不存在")
                    if row["state"] not in {"draft", "ready"}:
                        race_loser = True
                        raise HTTPException(
                            status_code=409,
                            detail=f"窑次当前状态为 {row['state']}，正式起烧戳已落或已终结，禁止重复起烧",
                        )
                    if not stubs_thermo.is_connected(conn):
                        raise HTTPException(status_code=409, detail="测温仪空桩未接通，禁止起烧")
                    if not stubs_humidity.is_connected(conn):
                        raise HTTPException(status_code=409, detail="湿度空桩未接通，禁止起烧")
                    # 窑车装窑服务侧齐装闸：沿 firings.cart_id 同窗联查 carts + loading_lines
                    readiness = cart_svc.evaluate_cart_ready(conn, row["cart_id"])
                    if not readiness["ready"]:
                        raise HTTPException(status_code=409, detail=readiness["reason"])

                    conn.execute("UPDATE firings SET state='firing' WHERE id=?", (firing_id,))
                    conn.execute("UPDATE kilns SET status='firing' WHERE id=?", (row["kiln_id"],))
                    db.audit(
                        conn,
                        user["username"],
                        "firing.start",
                        f"firing:{firing_id}",
                        {
                            "mutex_key": START_MUTEX_KEY,
                            "cart_code": readiness["cart_code"],
                            "required_tiers": readiness["required_tiers"],
                            "covered_tiers": readiness["covered_tiers"],
                            "missing_tiers": readiness["missing_tiers"],
                            "path": "A-tx-ready-and-stamp",
                        },
                    )
                    conn.commit()
                    result_row = db.one(conn, "SELECT * FROM firings WHERE id=?", (firing_id,))
                    break
                except HTTPException:
                    conn.rollback()
                    raise
                except sqlite3.OperationalError as exc:
                    conn.rollback()
                    if "locked" not in str(exc).lower() or attempt == 5:
                        raise
                    time.sleep(0.02 * (attempt + 1))
        finally:
            locks_svc.release_start_mutex(conn, START_MUTEX_KEY, user["username"])

        if result_row is not None:
            # 胜方争用痕：仅正式落戳这一路记 won（争用段单独起笔）
            locks_svc.record_contention_trace(conn, START_MUTEX_KEY, user["username"], "won")
            return result_row
    except HTTPException:
        # 晚到会话在状态闸被判重复起烧：补一笔 lost 争用痕（其余业务闸拒绝不属争用）
        if race_loser:
            try:
                locks_svc.record_contention_trace(conn, START_MUTEX_KEY, user["username"], "lost")
            except sqlite3.OperationalError:
                pass
        raise
    finally:
        conn.close()


@router.post("/{firing_id}/finish")
def finish_firing(firing_id: int, user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        row = db.one(conn, "SELECT * FROM firings WHERE id=?", (firing_id,))
        if not row:
            raise HTTPException(status_code=404, detail="窑次不存在")
        if row["state"] != "firing":
            raise HTTPException(status_code=400, detail="非烧成中")
        if not row["sealed"]:
            raise HTTPException(status_code=409, detail="曲线未封存，禁止结束窑次")
        conn.execute("UPDATE firings SET state='finished' WHERE id=?", (firing_id,))
        conn.execute("UPDATE kilns SET status='cooling' WHERE id=?", (row["kiln_id"],))
        db.audit(conn, user["username"], "firing.finish", f"firing:{firing_id}", {})
        conn.commit()
        return db.one(conn, "SELECT * FROM firings WHERE id=?", (firing_id,))
    finally:
        conn.close()
