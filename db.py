"""
db.py  –  MySQL connection pool + helper สำหรับ worldcup_cog
ต้องการ:
  pip install aiomysql

ตั้งค่าใน .env:
  DB_HOST=localhost
  DB_PORT=3306
  DB_USER=your_user
  DB_PASSWORD=your_password
  DB_NAME=your_database
"""

import os
import aiomysql
from dotenv import load_dotenv

load_dotenv()

# ── Config ──────────────────────────────────
_POOL: aiomysql.Pool | None = None

DB_CONFIG = dict(
    host     = os.getenv("DB_HOST", "localhost"),
    port     = int(os.getenv("DB_PORT", "3306")),
    user     = os.getenv("DB_USER", ""),
    password = os.getenv("DB_PASSWORD", ""),
    db       = os.getenv("DB_NAME", ""),
    charset  = "utf8mb4",
    autocommit = True,
)

# ── DDL (รัน 1 ครั้งตอน startup) ────────────
_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS football_notify_channels (
    guild_id    BIGINT       NOT NULL,
    channel_id  BIGINT       NOT NULL,
    label       VARCHAR(64)  NOT NULL DEFAULT 'บอลโลก',
    added_by    BIGINT,
    added_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (guild_id, channel_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS football_match_state (
    match_id        INT          NOT NULL PRIMARY KEY,
    status          VARCHAR(20)  NOT NULL DEFAULT '',
    home_score      TINYINT      NOT NULL DEFAULT 0,
    away_score      TINYINT      NOT NULL DEFAULT 0,
    notified_1h     TINYINT      NOT NULL DEFAULT 0,
    notified_15m    TINYINT      NOT NULL DEFAULT 0,
    notified_next   TINYINT      NOT NULL DEFAULT 0,
    updated_at      DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""


# ── Pool management ──────────────────────────
async def init_pool() -> None:
    """เรียกใน setup() ก่อนใช้งาน"""
    global _POOL
    _POOL = await aiomysql.create_pool(minsize=1, maxsize=5, **DB_CONFIG)
    async with _POOL.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(_CREATE_TABLE)
    print("[DB] MySQL pool ready")


async def close_pool() -> None:
    global _POOL
    if _POOL:
        _POOL.close()
        await _POOL.wait_closed()
        _POOL = None


def _pool() -> aiomysql.Pool:
    if _POOL is None:
        raise RuntimeError("DB pool not initialised – call await db.init_pool() first")
    return _POOL


# ── CRUD ─────────────────────────────────────
async def add_channel(guild_id: int, channel_id: int, label: str, added_by: int) -> bool:
    """
    เพิ่มช่องแจ้งเตือน คืน True ถ้า insert สำเร็จ, False ถ้ามีอยู่แล้ว
    """
    sql = """
        INSERT IGNORE INTO football_notify_channels
            (guild_id, channel_id, label, added_by)
        VALUES (%s, %s, %s, %s)
    """
    async with _pool().acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(sql, (guild_id, channel_id, label, added_by))
            return cur.rowcount > 0


async def remove_channel(guild_id: int, channel_id: int) -> bool:
    """ลบช่องออก คืน True ถ้าลบได้"""
    sql = "DELETE FROM football_notify_channels WHERE guild_id=%s AND channel_id=%s"
    async with _pool().acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(sql, (guild_id, channel_id))
            return cur.rowcount > 0


async def list_channels(guild_id: int) -> list[dict]:
    """คืน list ของ channel ทั้งหมดใน guild"""
    sql = """
        SELECT channel_id, label, added_by, added_at
        FROM football_notify_channels
        WHERE guild_id = %s
        ORDER BY added_at
    """
    async with _pool().acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute(sql, (guild_id,))
            return await cur.fetchall()


async def get_all_channel_ids() -> list[int]:
    """คืน channel_id ทุกแถวในทุก guild (ใช้โดย match_monitor)"""
    sql = "SELECT channel_id FROM football_notify_channels"
    async with _pool().acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(sql)
            rows = await cur.fetchall()
            return [r[0] for r in rows]


# ── Match state (กัน spam หลัง restart) ──────
async def get_match_state(match_id: int) -> dict:
    sql = "SELECT * FROM football_match_state WHERE match_id=%s"
    async with _pool().acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute(sql, (match_id,))
            row = await cur.fetchone()
            return row or {}


async def upsert_match_state(match_id: int, **kwargs) -> None:
    """อัปเดต state ของแมตช์ รองรับ field: status, home_score, away_score,
    notified_1h, notified_15m, notified_next"""
    allowed = {"status", "home_score", "away_score",
               "notified_1h", "notified_15m", "notified_next"}
    fields = {k: v for k, v in kwargs.items() if k in allowed}
    if not fields:
        return
    set_clause = ", ".join(f"{k}=%s" for k in fields)
    vals = list(fields.values()) + [match_id]
    sql = f"""
        INSERT INTO football_match_state (match_id, {', '.join(fields)})
        VALUES (%s, {', '.join(['%s']*len(fields))})
        ON DUPLICATE KEY UPDATE {set_clause}
    """
    insert_vals = [match_id] + list(fields.values()) + list(fields.values())
    # ใช้ ON DUPLICATE KEY UPDATE
    sql2 = f"""
        INSERT INTO football_match_state (match_id, {', '.join(fields)})
        VALUES ({', '.join(['%s']*(len(fields)+1))})
        ON DUPLICATE KEY UPDATE {set_clause}
    """
    async with _pool().acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(sql2, [match_id] + list(fields.values()) + list(fields.values()))


async def cleanup_old_states(days: int = 7) -> None:
    """ลบ state เก่ากว่า N วัน"""
    sql = "DELETE FROM football_match_state WHERE updated_at < NOW() - INTERVAL %s DAY"
    async with _pool().acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(sql, (days,))