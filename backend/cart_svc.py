"""窑车装窑编组。

kilnfire-04：窑车齐装是起烧的前置闸。齐装结论只认装窑边 loading_lines
按窑车层数的层位齐套（1..shelf_tiers 每层至少一笔有效匣钵明细），
不认 carts.status='loaded' 之类的看板角标。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend import auth, db, loading_svc

router = APIRouter(prefix="/api/carts", tags=["carts"])


class CartIn(BaseModel):
    code: str
    shelf_tiers: int = Field(ge=1, le=12)


def evaluate_cart_ready(conn, cart_id: int) -> dict:
    """窑车齐装闸（窑车装窑服务侧）：在同一连接内对读窑车主档 carts 与
    装窑边 loading_lines，返回层位齐套结论。

    口径（kilnfire-04 钉死）：required_tiers = carts.shelf_tiers；
    covered_tiers = 装窑边有正件数明细的层位；missing_tiers = 缺层。
    carts.status 角标不参与齐装判定 —— 角标不得冒充齐装完成。
    """
    loading_svc.ensure_tables(conn)
    cart = db.one(conn, "SELECT * FROM carts WHERE id=?", (cart_id,))
    if not cart:
        raise HTTPException(status_code=404, detail="窑车不存在")
    required_tiers = int(cart["shelf_tiers"])
    tier_rows = db.rows(
        conn,
        """
        SELECT tier, COUNT(*) AS line_count, COALESCE(SUM(piece_count), 0) AS piece_total
        FROM loading_lines WHERE cart_id=? GROUP BY tier
        """,
        (cart_id,),
    )
    covered = sorted(int(r["tier"]) for r in tier_rows if int(r["piece_total"]) > 0)
    covered_set = set(covered)
    required = list(range(1, required_tiers + 1))
    missing = [t for t in required if t not in covered_set]
    agg = db.one(
        conn,
        "SELECT COUNT(*) AS line_count, COALESCE(SUM(piece_count), 0) AS piece_count "
        "FROM loading_lines WHERE cart_id=?",
        (cart_id,),
    )
    line_count = int(agg["line_count"]) if agg else 0
    piece_count = int(agg["piece_count"]) if agg else 0
    ready = line_count > 0 and not missing
    if ready:
        reason = ""
    else:
        reason = (
            f"窑车 {cart['code']} 未齐装：缺层位 {missing} 无装窑明细"
            f"（齐套要求 1..{required_tiers} 层每层至少一笔匣钵明细），禁止起烧落窑次"
        )
    return {
        "cart_id": cart_id,
        "cart_code": cart["code"],
        "cart_status": cart["status"],
        "required_tiers": required_tiers,
        "covered_tiers": covered,
        "missing_tiers": missing,
        "line_count": line_count,
        "piece_count": piece_count,
        "ready": ready,
        "reason": reason,
    }


@router.get("")
def list_carts(_user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        carts = db.rows(conn, "SELECT * FROM carts ORDER BY code")
        items = []
        for cart in carts:
            verdict = evaluate_cart_ready(conn, cart["id"])
            item = dict(cart)
            item.update(
                {
                    "ready": verdict["ready"],
                    "required_tiers": verdict["required_tiers"],
                    "covered_tiers": verdict["covered_tiers"],
                    "missing_tiers": verdict["missing_tiers"],
                    "line_count": verdict["line_count"],
                    "piece_count": verdict["piece_count"],
                    "ready_reason": verdict["reason"],
                }
            )
            items.append(item)
        conn.commit()  # 持久化懒建的 loading_lines 表（若本次才创建）
        return {"items": items}
    finally:
        conn.close()


@router.get("/{cart_id}/readiness")
def cart_readiness(cart_id: int, _user=Depends(auth.current_user)):
    """窑车装窑页齐套对读口：装窑边与窑车主档同窗返回齐装结论。"""
    conn = db.connect()
    try:
        verdict = evaluate_cart_ready(conn, cart_id)
        conn.commit()
        return verdict
    finally:
        conn.close()


@router.post("")
def create_cart(body: CartIn, user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        cur = conn.execute(
            "INSERT INTO carts(code, shelf_tiers, status) VALUES (?,?,?)",
            (body.code, body.shelf_tiers, "idle"),
        )
        cid = cur.lastrowid
        db.audit(conn, user["username"], "cart.create", f"cart:{cid}", body.model_dump())
        conn.commit()
        return db.one(conn, "SELECT * FROM carts WHERE id=?", (cid,))
    finally:
        conn.close()


@router.post("/{cart_id}/occupy")
def occupy(cart_id: int, user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        row = db.one(conn, "SELECT * FROM carts WHERE id=?", (cart_id,))
        if not row:
            raise HTTPException(status_code=404, detail="窑车不存在")
        if row["status"] == "loaded":
            raise HTTPException(status_code=409, detail="窑车已装窑")
        conn.execute("UPDATE carts SET status='loaded' WHERE id=?", (cart_id,))
        db.audit(conn, user["username"], "cart.occupy", f"cart:{cart_id}", {})
        conn.commit()
        return db.one(conn, "SELECT * FROM carts WHERE id=?", (cart_id,))
    finally:
        conn.close()


@router.post("/{cart_id}/release")
def release(cart_id: int, user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        conn.execute("UPDATE carts SET status='idle' WHERE id=?", (cart_id,))
        db.audit(conn, user["username"], "cart.release", f"cart:{cart_id}", {})
        conn.commit()
        return db.one(conn, "SELECT * FROM carts WHERE id=?", (cart_id,))
    finally:
        conn.close()
