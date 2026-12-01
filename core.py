"""Правила розыгрыша: публикация, участие, капча, приглашения, выбор победителей."""
import asyncio
import json
import logging
import os
import random
import re
import time
from html import escape

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, ReplyParameters

import db

log = logging.getLogger("giveaway")
RANDOM = random.SystemRandom()      # случайность операционной системы, предсказать выбор нельзя
_lock = asyncio.Lock()
_captcha = {}                       # (розыгрыш, человек) -> задача
DEFAULT_BUTTON = "Участвовать"
MAX_BONUS = 50                      # не больше стольких дополнительных шансов за приглашения
_bot_name = {}


class Refused(Exception):
    """Текст можно показать пользователю."""


def public_url():
    return os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")


async def bot_name(bot):
    if bot not in _bot_name:
        _bot_name[bot] = (await bot.me()).username
    return _bot_name[bot]


async def join_link(bot, drop_id, referrer=None):
    tail = f"_{referrer}" if referrer else ""
    return f"https://t.me/{await bot_name(bot)}?start=join_{drop_id}{tail}"


def parse_end(text):
    """'2д 3ч 30м' -> (секунды, None); '100' -> (None, участников); иначе None."""
    text = text.strip().lower()
    if re.fullmatch(r"\d{1,6}", text):
        return (None, int(text)) if 1 <= int(text) <= 100000 else None
    if not re.fullmatch(r"(\s*\d{1,3}\s*[дчм])+", text):
        return None
    seconds = sum(int(n) * {"д": 86400, "ч": 3600, "м": 60}[u] for n, u in re.findall(r"(\d+)\s*([дчм])", text))
    return (seconds, None) if 60 <= seconds <= 90 * 86400 else None


def mention(user_id, name):
    return f'<a href="tg://user?id={user_id}">{escape(name)}</a>'


def join_button(drop, count):
    label = f"{drop['button'] or DEFAULT_BUTTON} ({count})"
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=label, callback_data=f"join:{drop['id']}")]])


def channels_of(drop):
    """[(id, название)] каналов, где идёт розыгрыш."""
    return [(c[0], c[1]) for c in json.loads(drop["channels"])]


async def count(drop_id):
    return (await db.query("SELECT COUNT(*) AS n FROM entries WHERE drop_id=?", drop_id))[0]["n"]


async def get(drop_id):
    found = await db.query("SELECT * FROM drops WHERE id=?", drop_id)
    return found[0] if found else None


# ---------------------------------------------------------------- каналы и условия
async def can_manage(bot, chat_id, user_id):
    member = await bot.get_chat_member(chat_id, user_id)
    return member.status in ("creator", "administrator")


async def check_channel(bot, target, user_id):
    """Канал, где бот может публиковать, а человек администратор."""
    try:
        chat = await bot.get_chat(target)
        me = await bot.get_chat_member(chat.id, bot.id)
        owner_ok = await can_manage(bot, chat.id, user_id)
    except Exception:
        raise Refused("Не вижу этот канал. Добавьте бота в администраторы.")
    if chat.type != "channel" or me.status != "administrator" or not me.can_post_messages:
        raise Refused("Бот должен быть администратором канала с правом публикации.")
    if not owner_ok:
        raise Refused("Создавать розыгрыш может только администратор этого канала.")
    return chat


async def check_required(bot, text):
    """Строка с @username дополнительных каналов -> проверенная строка."""
    names = [] if text.strip() in ("", "-") else text.replace("https://t.me/", "@").split()
    if len(names) > 5 or any(not re.fullmatch(r"@\w{4,32}", n) for n in names):
        raise Refused("До 5 каналов вида @username.")
    for name in names:
        try:
            ok = (await bot.get_chat_member(name, bot.id)).status == "administrator"
        except Exception:
            ok = False
        if not ok:
            raise Refused(f"В {name} бот не администратор: проверить подписку не получится.")
    return " ".join(names)


async def remember_channel(user_id, chat_id, title):
    await db.query("INSERT INTO channels (owner, chat, title) VALUES (?,?,?) "
                   "ON CONFLICT (owner, chat) DO UPDATE SET title=excluded.title", user_id, chat_id, title or "Канал")


async def is_member(bot: Bot, chat, user_id):
    """True/False. Ошибку доступа не прячем: из-за неё нельзя считать человека неподписанным."""
    try:
        member = await bot.get_chat_member(chat, user_id)
    except TelegramBadRequest as error:
        if "user not found" in str(error).lower() or "participant_id_invalid" in str(error).lower():
            return False
        raise
    if member.status == "restricted":
        return member.is_member
    return member.status in ("creator", "administrator", "member")


async def missing(bot, drop, user_id):
    """Что человеку ещё нужно сделать."""
    lacking = []
    own = channels_of(drop)
    for chat, title in own + [(name, name) for name in drop["required"].split()]:
        if not await is_member(bot, chat, user_id):
            lacking.append(f"подписаться на {title}")
    if drop["boost"] and not (await bot.get_user_chat_boosts(own[0][0], user_id)).boosts:
        lacking.append(f"дать буст каналу {own[0][1]}")
    return lacking


# ---------------------------------------------------------------- участие
def new_captcha(drop_id, user_id, referrer):
    now = time.time()
    for key in [k for k, v in _captcha.items() if v["until"] < now]:
        _captcha.pop(key)
    a, b = RANDOM.randint(2, 9), RANDOM.randint(2, 9)
    options = {a + b}
    while len(options) < 6:
        options.add(RANDOM.randint(4, 18))
    options = sorted(options)
    old = _captcha.get((drop_id, user_id))
    _captcha[(drop_id, user_id)] = {"answer": a + b, "referrer": referrer or (old or {}).get("referrer"),
                                    "until": now + 600}
    return {"question": f"{a} + {b}", "options": options}


def solve_captcha(drop_id, user_id, value):
    """(верно, кто пригласил). Одна попытка на задачу."""
    task = _captcha.pop((drop_id, user_id), None)
    if not task or task["until"] < time.time() or task["answer"] != value:
        return False, None
    return True, task["referrer"]


async def join(bot, drop_id, user_id, name, premium=False, referrer=None, human=False):
    """(код, текст). Коды: ok, already, captcha, no."""
    drop = await get(drop_id)
    if not drop or drop["status"] != "active" or (drop["ends"] and drop["ends"] <= time.time()):
        return "no", "Этот розыгрыш сейчас не принимает участников"
    if await db.query("SELECT user_id FROM entries WHERE drop_id=? AND user_id=?", drop_id, user_id):
        return "already", "Вы уже участвуете"
    if drop["premium"] and not premium:
        return "no", "Участвовать могут только владельцы Telegram Premium"
    lacking = await missing(bot, drop, user_id)
    if lacking:
        return "no", ("Сначала нужно: " + ", ".join(lacking))[:190]
    if drop["max_people"] and await count(drop_id) >= drop["max_people"]:
        return "no", "Все места уже заняты"
    if drop["captcha"] and not human:
        return "captcha", "Решите короткий пример, чтобы участвовать"
    if not drop["refs"] or referrer == user_id:
        referrer = None
    added = await db.query("INSERT INTO entries (drop_id, user_id, name, ref) VALUES (?,?,?,?) ON CONFLICT DO NOTHING "
                           "RETURNING user_id", drop_id, user_id, name[:64], referrer)
    if not added:
        return "already", "Вы уже участвуете"
    if referrer:      # шанс получает только тот, кто сам участвует
        await db.query("UPDATE entries SET tickets=tickets+1 WHERE drop_id=? AND user_id=? AND tickets<=? "
                       "RETURNING user_id", drop_id, referrer, MAX_BONUS)
    return "ok", "Вы участвуете"


# ---------------------------------------------------------------- публикация
def validate(data):
    if not 1 <= data["winners"] <= 50:
        raise Refused("Победителей от 1 до 50")
    if bool(data["seconds"]) == bool(data["people"]) or (data["people"] and data["people"] < data["winners"]):
        raise Refused("Проверьте условие окончания")
    if len(data["button"]) > 30:
        raise Refused("Текст кнопки до 30 символов")
    if data["starts"] and not time.time() < data["starts"] <= time.time() + 60 * 86400:
        raise Refused("Начало должно быть в будущем, не дальше 60 дней")
    if not 1 <= len(data["channels"]) <= 5:
        raise Refused("Выберите от 1 до 5 каналов")


async def publish(bot, owner, data):
    """Создаёт розыгрыш и публикует сразу или ставит в очередь. data: channels [(id, название)], body, media,
    media_kind, button, winners, starts, seconds, people, required, captcha, premium, boost, refs."""
    validate(data)
    busy = await db.query("SELECT COUNT(*) AS n FROM drops WHERE owner=? AND status IN ('active','scheduled')", owner)
    if busy[0]["n"] >= 10:
        raise Refused("Уже 10 активных розыгрышей")
    first = data["channels"][0]
    row = await db.query(
        "INSERT INTO drops (owner, chat, chat_title, body, media, media_kind, button, winners, starts, duration, "
        "max_people, required, channels, captcha, premium, boost, refs, status, created) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id",
        owner, first[0], first[1], data["body"], data["media"], data["media_kind"], data["button"], data["winners"],
        data["starts"], data["seconds"], data["people"], data["required"],
        json.dumps([list(c) for c in data["channels"]]), int(data["captcha"]), int(data["premium"]),
        int(data["boost"]), int(data["refs"]), "scheduled" if data["starts"] else "draft", int(time.time()))
    drop_id = row[0]["id"]
    if not data["starts"]:
        await post(bot, drop_id)
    return drop_id


async def post(bot, drop_id):
    """Публикует черновик во все каналы. Не вышло хотя бы в один — убирает отправленное и бросает Refused."""
    drop = await get(drop_id)
    markup, sent = join_button(drop, 0), []
    try:
        for chat, title in channels_of(drop):
            if not await can_manage(bot, chat, drop["owner"]):
                raise Refused(f"Вы больше не администратор канала {title}")
            if drop["media"]:
                send = {"photo": bot.send_photo, "video": bot.send_video, "animation": bot.send_animation}
                message = await send[drop["media_kind"]](chat, drop["media"], caption=drop["body"], reply_markup=markup)
            else:
                message = await bot.send_message(chat, drop["body"], reply_markup=markup)
            sent.append([chat, message.message_id])
    except Exception as error:
        log.warning("Публикация %s", drop_id, exc_info=True)
        for chat, message_id in sent:
            try:
                await bot.delete_message(chat, message_id)
            except Exception:
                log.warning("Пост %s в %s не удалён", message_id, chat)
        await db.query("UPDATE drops SET status='failed' WHERE id=?", drop_id)
        raise error if isinstance(error, Refused) else Refused("Не получилось опубликовать, проверьте права бота")
    ends = int(time.time()) + drop["duration"] if drop["duration"] else None
    await db.query("UPDATE drops SET posts=?, ends=?, status='active' WHERE id=?", json.dumps(sent), ends, drop_id)


async def buttons(bot, drop, markup):
    for chat, message_id in json.loads(drop["posts"]):
        try:
            await bot.edit_message_reply_markup(chat_id=chat, message_id=message_id, reply_markup=markup)
        except Exception:
            log.info("Кнопка розыгрыша %s в %s не обновлена", drop["id"], chat)


async def cancel(bot, drop):
    done = await db.query("UPDATE drops SET status='cancelled' WHERE id=? AND status IN ('active','scheduled') "
                          "RETURNING id", drop["id"])
    if done:
        await buttons(bot, drop, None)
    return bool(done)


async def notify(bot, user_id, text, markup=None):
    try:
        await bot.send_message(user_id, text, reply_markup=markup)
        return True
    except Exception:
        log.info("Не доставлено %s", user_id)
        return False


# ---------------------------------------------------------------- итоги
def weighted_order(people):
    """Случайный порядок, где число шансов повышает вероятность оказаться раньше (метод Эфраимидиса — Спиракиса)."""
    return sorted(people, key=lambda p: RANDOM.random() ** (1 / p["tickets"]), reverse=True)


async def pick(bot, drop, how_many):
    """Случайные участники, которые всё ещё выполняют условия. Отмечает их победителями."""
    pool = weighted_order(await db.query("SELECT user_id, name, tickets FROM entries WHERE drop_id=? AND win=0",
                                         drop["id"]))
    chosen = []
    for person in pool:
        if len(chosen) >= how_many:
            break
        if not await missing(bot, drop, person["user_id"]):
            chosen.append(person)
        await asyncio.sleep(0.05)
    for person in chosen:      # отмечаем только когда проверки прошли целиком
        await db.query("UPDATE entries SET win=1 WHERE drop_id=? AND user_id=?", drop["id"], person["user_id"])
    return chosen


async def winners(drop_id):
    return await db.query("SELECT user_id, name FROM entries WHERE drop_id=? AND win=1 ORDER BY user_id", drop_id)


async def results_text(drop_id):
    found = await winners(drop_id)
    names = "\n".join(f"{i}. {mention(w['user_id'], w['name'])}" for i, w in enumerate(found, 1))
    return (f"<b>Итоги розыгрыша №{drop_id}</b>\nУчастников: {await count(drop_id)}\n\n"
            + (f"Победители:\n{names}" if found else "Победителей нет: никто не выполнил условия."))


def proof_button(drop_id):
    if not public_url():
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Проверить итоги", url=f"{public_url()}/r/{drop_id}")]])


async def announce(bot, drop):
    text, ok = await results_text(drop["id"]), True
    for chat, message_id in json.loads(drop["posts"]):
        try:
            await bot.send_message(chat, text, reply_markup=proof_button(drop["id"]),
                                   reply_parameters=ReplyParameters(message_id=message_id,
                                                                    allow_sending_without_reply=True))
        except Exception:
            ok = False
            log.warning("Итоги %s не опубликованы в %s", drop["id"], chat, exc_info=True)
    return ok


def won_text(drop):
    return f"Вы выиграли в розыгрыше №{drop['id']} канала «{escape(drop['chat_title'])}»."


async def finish(bot, drop_id):
    """Подводит итоги один раз. False — розыгрыш уже не активен."""
    async with _lock:
        drop = await get(drop_id)
        if not drop or drop["status"] != "active":
            return False
        # после сбоя посреди проверки победители могли отметиться частично
        await pick(bot, drop, drop["winners"] - len(await winners(drop_id)))
        await db.query("UPDATE drops SET status='done', ends=? WHERE id=?", int(time.time()), drop_id)
    await buttons(bot, drop, None)
    note = "" if await announce(bot, drop) else "\n\nНе во все каналы удалось отправить, перешлите итоги сами."
    await notify(bot, drop["owner"], await results_text(drop_id) + note, proof_button(drop_id))
    for w in await winners(drop_id):
        await notify(bot, w["user_id"], won_text(drop))
    return True


async def reroll(bot, drop_id, user_id):
    """Заменяет одного победителя. Возвращает нового или None, если заменить некем."""
    async with _lock:
        drop = await get(drop_id)
        removed = await db.query("UPDATE entries SET win=-1 WHERE drop_id=? AND user_id=? AND win=1 RETURNING name",
                                 drop_id, user_id)
        if not removed:
            return None
        chosen = []
        try:
            chosen = await pick(bot, drop, 1)
        finally:
            if not chosen:      # заменить некем или проверка сорвалась: прежний остаётся
                await db.query("UPDATE entries SET win=1 WHERE drop_id=? AND user_id=?", drop_id, user_id)
    if not chosen:
        return None
    new = chosen[0]
    text = (f"<b>Розыгрыш №{drop_id}: замена победителя</b>\n{escape(removed[0]['name'])} → "
            f"{mention(new['user_id'], new['name'])}")
    for chat, _ in channels_of(drop):
        await notify(bot, chat, text, proof_button(drop_id))
    await notify(bot, new["user_id"], won_text(drop))
    return new


async def tick(bot):
    """Запускает отложенные, закрывает по времени и числу участников, обновляет счётчики на кнопках."""
    due = await db.query("UPDATE drops SET status='draft' WHERE status='scheduled' AND starts<=? RETURNING id, owner",
                         int(time.time()))
    for drop in due:
        try:
            await post(bot, drop["id"])
            await notify(bot, drop["owner"], f"Розыгрыш №{drop['id']} опубликован.")
        except Exception as error:
            await notify(bot, drop["owner"], f"Розыгрыш №{drop['id']} не опубликован: {escape(str(error))}")
    for drop in await db.query("SELECT * FROM drops WHERE status='active'"):
        try:
            people = await count(drop["id"])
            if (drop["ends"] and drop["ends"] <= time.time()) or (drop["max_people"] and people >= drop["max_people"]):
                await finish(bot, drop["id"])
            elif people != drop["shown"]:
                await buttons(bot, drop, join_button(drop, people))
                await db.query("UPDATE drops SET shown=? WHERE id=?", people, drop["id"])
        except Exception:
            log.warning("Розыгрыш %s", drop["id"], exc_info=True)
