"""窑次写口争用锁。"""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend import auth, db

router = APIRouter(prefix="/api/locks", tags=["locks"])

# kilnfire-04 争用段占位键（逐字钉死）：窑车齐装起烧互斥。
# 争用段单独起笔：败方会话只留 contention_traces 的 lost 痕，正式窑次位禁写。
START_MUTEX_KEY = "齐装起烧互斥"


class AcquireIn(BaseModel):
    lock_key: str
    ttl_seconds: int = 120


@router.get("")
def list_locks(_user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        return {
            "holders": db.rows(conn, "SELECT * FROM lock_holders"),
            "traces": db.rows(conn, "SELECT * FROM contention_traces ORDER BY id DESC LIMIT 50"),
            # kilnfire-04 争用段专账：占位键「齐装起烧互斥」完整近 200 笔，
            # 供争用锁页对读胜方 won 唯一、败方 lost 逐路留痕。
            "mutex_key": START_MUTEX_KEY,
            "mutex_traces": db.rows(
                conn,
                "SELECT * FROM contention_traces WHERE lock_key=? ORDER BY id DESC LIMIT 200",
                (START_MUTEX_KEY,),
            ),
        }
    finally:
        conn.close()


@router.post("/acquire")
def acquire(body: AcquireIn, user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        now = datetime.now(timezone.utc)
        holder = db.one(conn, "SELECT * FROM lock_holders WHERE lock_key=?", (body.lock_key,))
        if holder and holder["holder"] != user["username"]:
            exp = holder.get("expires_at")
            if exp and datetime.fromisoformat(exp) > now:
                conn.execute(
                    "INSERT INTO contention_traces(lock_key, actor, result, created_at) VALUES (?,?,?,?)",
                    (body.lock_key, user["username"], "lost", now.isoformat()),
                )
                conn.commit()
                raise HTTPException(status_code=409, detail="锁被占用")
        gen = (holder["generation"] + 1) if holder else 1
        expires = (now + timedelta(seconds=body.ttl_seconds)).isoformat()
        conn.execute(
            """
            INSERT INTO lock_holders(lock_key, holder, generation, expires_at)
            VALUES (?,?,?,?)
            ON CONFLICT(lock_key) DO UPDATE SET holder=excluded.holder,
              generation=excluded.generation, expires_at=excluded.expires_at
            """,
            (body.lock_key, user["username"], gen, expires),
        )
        conn.execute(
            "INSERT INTO contention_traces(lock_key, actor, result, created_at) VALUES (?,?,?,?)",
            (body.lock_key, user["username"], "won", now.isoformat()),
        )
        conn.commit()
        return {"lock_key": body.lock_key, "holder": user["username"], "generation": gen, "expires_at": expires}
    finally:
        conn.close()


@router.post("/release")
def release(lock_key: str, user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        holder = db.one(conn, "SELECT * FROM lock_holders WHERE lock_key=?", (lock_key,))
        if not holder:
            return {"ok": True}
        if holder["holder"] != user["username"]:
            raise HTTPException(status_code=403, detail="非持锁人")
        conn.execute("DELETE FROM lock_holders WHERE lock_key=?", (lock_key,))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def require_holder(conn, lock_key: str, username: str) -> dict:
    holder = db.one(conn, "SELECT * FROM lock_holders WHERE lock_key=?", (lock_key,))
    if not holder or holder["holder"] != username:
        raise HTTPException(status_code=409, detail="未持锁不得写正式")
    return holder


def _is_live(holder: dict | None, now: datetime) -> bool:
    if not holder:
        return False
    exp = holder.get("expires_at")
    if not exp:
        return True
    try:
        return datetime.fromisoformat(exp) > now
    except ValueError:
        return True


def record_contention_trace(conn, lock_key: str, actor: str, result: str) -> None:
    """落一条争用痕并立即提交（争用段单独起笔；败方只留痕、不写正式位）。"""
    sql = (
        "INSERT INTO contention_traces(lock_key, actor, result, created_at) VALUES (?,?,?,?)"
    )
    params = (lock_key, actor, result, datetime.now(timezone.utc).isoformat())
    for attempt in range(8):
        try:
            conn.execute(sql, params)
            conn.commit()
            return
        except sqlite3.OperationalError as exc:
            try:
                conn.rollback()
            except Exception:
                pass
            if "locked" not in str(exc).lower() or attempt == 7:
                raise
            time.sleep(0.02 * (attempt + 1))


def elect_start_holder(conn, lock_key: str, actor: str, ttl_seconds: int = 60) -> dict:
    """齐装起烧互斥的原子占位选举（kilnfire-04 争用段机制，不写争用痕）。

    用 `BEGIN IMMEDIATE` 把「查活占位 → 占键」压成一个 SQLite 写事务，
    多会话并发同抢一键时恰有一个当选；落选返回 acquired=False，不触碰正式窑次表。
    遇 "database is locked"（高并发写锁排队/受限文件系统）整段重试。

    占位事务自行提交；调用方随后的甲路径事务（齐装校验+正式落戳）与其分离，
    成功/失败都须在 finally 调 release_start_mutex 释放占位。
    """
    now = datetime.now(timezone.utc)
    expires_iso = (now + timedelta(seconds=ttl_seconds)).isoformat()
    last_exc: Exception | None = None
    for attempt in range(8):
        try:
            conn.execute("BEGIN IMMEDIATE")
            holder = db.one(conn, "SELECT * FROM lock_holders WHERE lock_key=?", (lock_key,))
            if _is_live(holder, now):
                conn.commit()
                return {"acquired": False, "lock_key": lock_key, "holder": holder["holder"] if holder else None}

            generation = (int(holder["generation"]) + 1) if holder else 1
            conn.execute(
                """
                INSERT INTO lock_holders(lock_key, holder, generation, expires_at)
                VALUES (?,?,?,?)
                ON CONFLICT(lock_key) DO UPDATE SET holder=excluded.holder,
                  generation=excluded.generation, expires_at=excluded.expires_at
                """,
                (lock_key, actor, generation, expires_iso),
            )
            conn.commit()
            return {"acquired": True, "lock_key": lock_key, "holder": actor,
                    "generation": generation, "expires_at": expires_iso}
        except sqlite3.OperationalError as exc:
            last_exc = exc
            try:
                conn.rollback()
            except Exception:
                pass
            if "locked" not in str(exc).lower() or attempt == 7:
                raise
            time.sleep(0.02 * (attempt + 1))
    raise last_exc  # pragma: no cover


def claim_start_mutex(conn, lock_key: str, actor: str, ttl_seconds: int = 60) -> dict:
    """原子占位 + 即时争用痕（锁原语直连用；起烧口使用 elect_start_holder +
    按起烧最终结果 record_contention_trace，保证一笔起烧一条胜负痕）。"""
    verdict = elect_start_holder(conn, lock_key, actor, ttl_seconds)
    record_contention_trace(
        conn, lock_key, actor, "won" if verdict["acquired"] else "lost"
    )
    return verdict


def release_start_mutex(conn, lock_key: str, actor: str) -> None:
    """释放本会话持有的互斥占位（仅删自己名下的键行；败方未持锁时为空操作）。

    显式 BEGIN IMMEDIATE 避免「先读后升级写锁」与并发争用事务形成锁升级死锁；
    遇 locked 有限重试。
    """
    last_exc: Exception | None = None
    for attempt in range(6):
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM lock_holders WHERE lock_key=? AND holder=?", (lock_key, actor))
            conn.commit()
            return
        except sqlite3.OperationalError as exc:
            last_exc = exc
            try:
                conn.rollback()
            except Exception:
                pass
            if "locked" not in str(exc).lower() or attempt == 5:
                raise
            time.sleep(0.02 * (attempt + 1))
    raise last_exc  # pragma: no cover
