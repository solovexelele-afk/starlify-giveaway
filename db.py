"""SQLite локально, Postgres если задан DATABASE_URL."""
import itertools
import os
import re

import aiosqlite

PATH = "giveaway.db"
_pool = None


async def query(sql, *args):
    """Возвращает список строк (доступ по имени колонки). Для изменений добавляй RETURNING."""
    if _pool:
        number = itertools.count(1)
        return await _pool.fetch(re.sub(r"\?", lambda _: f"${next(number)}", sql), *args)
    async with aiosqlite.connect(PATH) as conn:
        conn.row_factory = aiosqlite.Row
        cursor = await conn.execute(sql, args)
        found = await cursor.fetchall()
        await conn.commit()
        return found


async def init():
    global _pool
    url = os.getenv("DATABASE_URL", "").strip()
    if url:
        import asyncpg
        _pool = await asyncpg.create_pool(url, min_size=1, max_size=4, statement_cache_size=0)
    auto = "BIGSERIAL PRIMARY KEY" if url else "INTEGER PRIMARY KEY AUTOINCREMENT"
    await query(f"""CREATE TABLE IF NOT EXISTS drops (
        id {auto}, owner BIGINT, chat BIGINT, chat_title TEXT, body TEXT, media TEXT, media_kind TEXT, button TEXT,
        winners INTEGER, starts BIGINT, ends BIGINT, duration BIGINT, max_people INTEGER, required TEXT,
        channels TEXT, posts TEXT DEFAULT '[]', captcha INTEGER DEFAULT 0, premium INTEGER DEFAULT 0,
        boost INTEGER DEFAULT 0, refs INTEGER DEFAULT 0, status TEXT, shown INTEGER DEFAULT 0, created BIGINT)""")
    # каналы, куда человек добавил бота: из них выбирают в мини-приложении
    await query("CREATE TABLE IF NOT EXISTS channels (owner BIGINT, chat BIGINT, title TEXT, PRIMARY KEY (owner, chat))")
    # win: 0 участник, 1 победитель, -1 заменён и больше не участвует в выборе
    await query("""CREATE TABLE IF NOT EXISTS entries (
        drop_id BIGINT, user_id BIGINT, name TEXT, win INTEGER DEFAULT 0, ref BIGINT, tickets INTEGER DEFAULT 1,
        PRIMARY KEY (drop_id, user_id))""")
    # файлы, загруженные через мини-приложение: чужой file_id подставить нельзя
    await query("CREATE TABLE IF NOT EXISTS uploads (media TEXT PRIMARY KEY, owner BIGINT, kind TEXT)")
