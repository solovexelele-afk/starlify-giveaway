"""Мини-приложение: статика и API. Кто пользователь, решает только подпись initData."""
import hashlib
import hmac
import json
import logging
import os
import re
import time
from html import escape, unescape
from pathlib import Path
from urllib.parse import parse_qsl

from aiogram.types import BufferedInputFile
from aiohttp import web

import core
import db

log = logging.getLogger("drop")
STATIC = Path(__file__).parent / "app"
_hits = {}


def user_from_init(init):
    """Пользователь из initData или None, если подпись неверна или старше суток."""
    try:
        data = dict(parse_qsl(init, strict_parsing=True))
        received = data.pop("hash")
        check = "\n".join(f"{k}={data[k]}" for k in sorted(data))
        secret = hmac.new(b"WebAppData", os.getenv("BOT_TOKEN", "").strip().encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(hmac.new(secret, check.encode(), hashlib.sha256).hexdigest(), received):
            return None
        if time.time() - int(data["auth_date"]) > 86400:
            return None
        return json.loads(data["user"])
    except (ValueError, KeyError, TypeError):
        return None


def too_often(user_id, limit=40, window=60):
    now = time.time()
    recent = [t for t in _hits.get(user_id, []) if now - t < window]
    _hits[user_id] = recent + [now]
    return len(recent) >= limit


def plain(body):
    return unescape(re.sub(r"<[^>]+>", "", body))


async def view(bot, drop, user_id):
    own = drop["owner"] == user_id
    mine = await db.query("SELECT win, tickets FROM entries WHERE drop_id=? AND user_id=?", drop["id"], user_id)
    text = plain(drop["body"])
    out = {"id": drop["id"], "channel": ", ".join(t for _, t in core.channels_of(drop)),
           "title": text.split("\n")[0][:90], "text": text, "winners": drop["winners"], "ends": drop["ends"],
           "starts": drop["starts"], "max": drop["max_people"], "status": drop["status"],
           "required": drop["required"].split(), "people": await core.count(drop["id"]), "own": own,
           "joined": bool(mine), "won": bool(mine) and mine[0]["win"] == 1, "button": drop["button"] or core.DEFAULT_BUTTON,
           "conditions": conditions(drop), "proof": f"/r/{drop['id']}" if drop["status"] == "done" else None}
    if mine and drop["refs"]:
        out["tickets"] = mine[0]["tickets"]
        out["link"] = await core.join_link(bot, drop["id"], user_id)
    if drop["status"] == "done":
        # номера победителей нужны только организатору для замены
        out["result"] = [{"name": w["name"], **({"id": w["user_id"]} if own else {})}
                         for w in await core.winners(drop["id"])]
    return out


def conditions(drop):
    return [name for key, name in (("premium", "Только Telegram Premium"), ("boost", "Нужен буст канала"),
                                   ("captcha", "Проверка на бота"), ("refs", "Дополнительные шансы за приглашения"))
            if drop[key]]


async def run(bot, user, action, body):
    uid = user["id"]
    if action == "state":
        mine = await db.query("SELECT * FROM drops WHERE owner=? ORDER BY id DESC LIMIT 20", uid)
        joined = await db.query("SELECT d.* FROM drops d JOIN entries e ON e.drop_id=d.id WHERE e.user_id=? "
                                "ORDER BY d.id DESC LIMIT 30", uid)
        channels = await db.query("SELECT chat, title FROM channels WHERE owner=? ORDER BY title", uid)
        return {"mine": [await view(bot, d, uid) for d in mine], "joined": [await view(bot, d, uid) for d in joined],
                "channels": [{"id": str(c["chat"]), "title": c["title"]} for c in channels],
                "bot": await core.bot_name(bot)}
    if action == "create":
        picked = body.get("channels")
        if not isinstance(picked, list) or not 1 <= len(picked) <= 5:
            raise core.Refused("Выберите от 1 до 5 каналов")
        channels = []
        for value in dict.fromkeys(int(x) for x in picked):
            known = await db.query("SELECT chat FROM channels WHERE owner=? AND chat=?", uid, value)
            if not known:
                raise core.Refused("Выберите канал из списка")
            chat = await core.check_channel(bot, value, uid)
            channels.append([chat.id, chat.title])
        media, kind = str(body.get("media") or ""), None
        if media:
            found = await db.query("SELECT kind FROM uploads WHERE media=? AND owner=?", media, uid)
            if not found:
                raise core.Refused("Загрузите файл ещё раз")
            kind = found[0]["kind"]
        text = str(body.get("text", "")).strip()
        limit = 900 if media else 3000
        if not 1 <= len(text) <= limit:
            raise core.Refused(f"Напишите текст поста, до {limit} символов")
        end = core.parse_end(str(body.get("end", "")))
        if not end:
            raise core.Refused("Проверьте условие окончания")
        required = await core.check_required(bot, str(body.get("required", ""))[:300])
        drop_id = await core.publish(bot, uid, {
            "channels": channels, "body": escape(text), "media": media or None, "media_kind": kind,
            "button": str(body.get("button", "")).strip(), "winners": int(body.get("winners", 0)),
            "starts": int(body.get("starts") or 0) or None, "seconds": end[0], "people": end[1], "required": required,
            **{key: body.get(key) is True for key in ("captcha", "premium", "boost", "refs")}})
        return {"id": drop_id}
    drop = await core.get(int(body.get("id", 0)))
    if not drop or drop["status"] in ("draft", "failed"):
        raise core.Refused("Розыгрыш не найден")
    if action == "drop":
        return await view(bot, drop, uid)
    if action in ("join", "captcha"):
        name = f"{user.get('first_name', '')} {user.get('last_name', '')}".strip() or str(uid)
        solved, referrer = False, None
        if action == "captcha":
            solved, referrer = core.solve_captcha(drop["id"], uid, int(body.get("answer", 0)))
        code, message = await core.join(bot, drop["id"], uid, name, bool(user.get("is_premium")), referrer, solved)
        out = {"message": message, "drop": await view(bot, await core.get(drop["id"]), uid)}
        if code == "captcha":
            out["captcha"] = core.new_captcha(drop["id"], uid, referrer)
        return out
    if drop["owner"] != uid:
        raise core.Refused("Это не ваш розыгрыш")
    if action == "finish":
        if not await core.finish(bot, drop["id"]):
            raise core.Refused("Этот розыгрыш уже не идёт")
    elif action == "cancel":
        if not await core.cancel(bot, drop):
            raise core.Refused("Этот розыгрыш уже не идёт")
    elif action == "reroll":
        if drop["status"] != "done" or not await core.reroll(bot, drop["id"], int(body.get("user", 0))):
            raise core.Refused("Заменить не получилось")
    else:
        raise core.Refused("Неизвестное действие")
    return await view(bot, await core.get(drop["id"]), uid)


async def upload(request: web.Request):
    """Файл из мини-приложения: бот отправляет его автору в личку и запоминает file_id."""
    try:
        if (request.content_length or 0) > 21 * 1024 * 1024:
            return web.json_response({"error": "Файл больше 20 МБ"}, status=413)
        form = await request.post()
        user = user_from_init(str(form.get("init", "")))
        if not user:
            return web.json_response({"error": "Откройте приложение заново из бота"}, status=401)
        if too_often(("upload", user["id"]), 10, 600):
            return web.json_response({"error": "Слишком много файлов, подождите"}, status=429)
        field = form.get("file")
        if not hasattr(field, "file"):
            raise core.Refused("Нет файла")
        kind = {"image/jpeg": "photo", "image/png": "photo", "image/webp": "photo", "video/mp4": "video",
                "image/gif": "animation"}.get(field.content_type)
        data = field.file.read()
        if not kind or (kind == "photo" and len(data) > 10 * 1024 * 1024):
            raise core.Refused("Подойдут JPG, PNG до 10 МБ, GIF или MP4 до 20 МБ")
        bot = request.app["bot"]
        send = {"photo": bot.send_photo, "video": bot.send_video, "animation": bot.send_animation}[kind]
        try:
            message = await send(user["id"], BufferedInputFile(data, os.path.basename(field.filename or "file")),
                                 caption="Файл для розыгрыша")
        except Exception:
            log.warning("Загрузка", exc_info=True)
            raise core.Refused("Напишите боту /start и повторите")
        media = message.photo[-1].file_id if kind == "photo" else (message.animation or message.video).file_id
        await db.query("INSERT INTO uploads (media, owner, kind) VALUES (?,?,?) ON CONFLICT DO NOTHING",
                       media, user["id"], kind)
        return web.json_response({"media": media})
    except core.Refused as error:
        return web.json_response({"error": str(error)}, status=400)
    except Exception:
        log.exception("Загрузка файла")
        return web.json_response({"error": "Не получилось загрузить"}, status=500)


async def proof(request: web.Request):
    """Открытая страница итогов: номер, условия, числа и победители. Список участников не раскрывается."""
    number = request.match_info["id"]
    drop = await core.get(int(number)) if number.isdigit() and len(number) < 13 else None
    if not drop or drop["status"] != "done":
        raise web.HTTPNotFound(text="Итогов пока нет")
    stats = (await db.query("SELECT COUNT(*) AS n, COALESCE(SUM(tickets),0) AS t, "
                            "SUM(CASE WHEN win=-1 THEN 1 ELSE 0 END) AS r FROM entries WHERE drop_id=?", drop["id"]))[0]
    date = time.strftime("%d.%m.%Y %H:%M UTC", time.gmtime(drop["ends"]))
    rows = [("Каналы", ", ".join(t for _, t in core.channels_of(drop))), ("Итоги подведены", date),
            ("Участников", stats["n"]), ("Всего шансов", stats["t"]), ("Победных мест", drop["winners"]),
            ("Заменено победителей", stats["r"] or 0), ("Условия", ", ".join(conditions(drop)) or "подписка")]
    facts = "".join(f"<div class='row'><span class='muted'>{escape(k)}</span><span>{escape(str(v))}</span></div>"
                    for k, v in rows)
    names = "".join(f"<div class='row'><span>{i}. {escape(w['name'])}</span></div>"
                    for i, w in enumerate(await core.winners(drop["id"]), 1)) or "<div class='row'>Победителей нет</div>"
    page = (f"<!doctype html><html lang='ru'><meta charset='utf-8'>"
            f"<meta name='viewport' content='width=device-width,initial-scale=1'><title>Итоги №{drop['id']}</title>"
            f"<link rel='stylesheet' href='/app/style.css'><main class='view'><h1>Розыгрыш №{drop['id']}</h1>"
            f"<div class='group'>{facts}</div><h2>Победители</h2><div class='group'>{names}</div>"
            f"<p class='muted center'>Победители выбраны случайно (генератор операционной системы), "
            f"подписка перепроверена в момент выбора.</p></main></html>")
    return web.Response(text=page, content_type="text/html")


async def api(request: web.Request):
    try:
        if (request.content_length or 0) > 32 * 1024:
            return web.json_response({"error": "Слишком большой запрос"}, status=413)
        body = await request.json()
        user = user_from_init(str(body.get("init", "")))
        if not user:
            return web.json_response({"error": "Откройте приложение заново из бота"}, status=401)
        if too_often(user["id"]):
            return web.json_response({"error": "Слишком часто, подождите минуту"}, status=429)
        return web.json_response(await run(request.app["bot"], user, request.match_info["action"], body))
    except core.Refused as error:
        return web.json_response({"error": str(error)}, status=400)
    except (ValueError, TypeError, AttributeError, OverflowError):
        return web.json_response({"error": "Неверный запрос"}, status=400)
    except Exception:
        log.exception("API %s", request.path)
        return web.json_response({"error": "Не получилось, попробуйте ещё раз"}, status=500)


CSP = ("default-src 'none'; script-src 'self' https://telegram.org; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src https://fonts.gstatic.com; img-src 'self' https: data: blob:; media-src 'self' https: blob:; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'")


async def static(request: web.Request):
    name = request.match_info.get("name") or "index.html"
    if name not in ("index.html", "app.js", "style.css"):
        raise web.HTTPNotFound()
    return web.FileResponse(STATIC / name, headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff",
                                                    "Referrer-Policy": "no-referrer", "Content-Security-Policy": CSP})


def build(bot):
    app = web.Application(client_max_size=21 * 1024 * 1024)
    app["bot"] = bot
    app.router.add_get("/", lambda _: web.Response(text="ok"))
    app.router.add_get("/app", static)
    app.router.add_get("/app/{name}", static)
    app.router.add_get("/r/{id}", proof)
    app.router.add_post("/api/upload", upload)
    app.router.add_post("/api/{action}", api)
    return app
