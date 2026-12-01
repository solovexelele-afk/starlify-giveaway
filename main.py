"""Starlify Giveaway: розыгрыши в Telegram-каналах."""
import asyncio
import logging
import os
import re
from html import escape

import aiohttp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (BotCommand, CallbackQuery, ChatMemberUpdated, InlineKeyboardButton, InlineKeyboardMarkup,
                           MenuButtonWebApp, Message, WebAppInfo)
from aiohttp import web
from dotenv import load_dotenv

import core
import db
import webapp

load_dotenv()
log = logging.getLogger("giveaway")
router = Router()
private = F.chat.type == "private"
HOME = ("<b>Starlify Giveaway</b>\n\nРозыгрыши в ваших каналах: участие по кнопке, проверка подписки, "
        "случайные победители.\n\nСначала добавьте бота в администраторы канала с правом публикации.")
OPTIONS = (("captcha", "Капча"), ("premium", "Только Premium"), ("boost", "Нужен буст канала"),
           ("refs", "Шансы за приглашения"))


class New(StatesGroup):
    channels = State()
    post = State()
    button = State()
    winners = State()
    end = State()
    start = State()
    required = State()
    options = State()


def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=text, callback_data=data) for text, data in row] for row in rows])


MENU = [("‹ В меню", "menu")]


def app_url():
    base = core.public_url()
    return os.getenv("APP_URL", "").strip() or (f"{base}/app" if base else "")


def home_kb():
    markup = kb([("Создать розыгрыш", "new")], [("Мои розыгрыши", "mine")])
    if app_url():
        markup.inline_keyboard.insert(0, [InlineKeyboardButton(text="Открыть приложение",
                                                               web_app=WebAppInfo(url=app_url()))])
    return markup


# ---------------------------------------------------------------- участие
def captcha_kb(drop_id, task):
    buttons = [(str(n), f"cap:{drop_id}:{n}") for n in task["options"]]
    return kb(buttons[:3], buttons[3:])


async def enter(bot, user, drop_id, referrer=None, solved=False):
    """Участие из лички: отвечает текстом, капчей и ссылкой для приглашений."""
    code, text = await core.join(bot, drop_id, user.id, user.full_name, bool(user.is_premium), referrer, solved)
    if code == "captcha":
        task = core.new_captcha(drop_id, user.id, referrer)
        return await core.notify(bot, user.id, f"{text}:\n<b>{task['question']} = ?</b>", captcha_kb(drop_id, task))
    drop = await core.get(drop_id)
    if code in ("ok", "already") and drop["refs"]:
        text += (f"\n\nКаждый приглашённый друг даёт дополнительный шанс. Ваша ссылка:\n"
                 f"{await core.join_link(bot, drop_id, user.id)}")
    await core.notify(bot, user.id, text)


@router.message(CommandStart(deep_link=True, magic=F.args.regexp(r"^join_\d{1,12}(_\d{1,15})?$")), private)
async def deep_join(message: Message, command: CommandObject, bot: Bot):
    parts = command.args.split("_")
    referrer = int(parts[2]) if len(parts) > 2 else None
    try:
        await enter(bot, message.from_user, int(parts[1]), referrer)
    except Exception:
        log.warning("Участие %s", command.args, exc_info=True)
        await message.answer("Не получилось проверить условия, попробуйте позже.")


@router.callback_query(F.data.regexp(r"^join:\d+$"))
async def join(call: CallbackQuery, bot: Bot):
    drop_id, user = int(call.data[5:]), call.from_user
    try:
        code, text = await core.join(bot, drop_id, user.id, user.full_name, bool(user.is_premium))
        drop = await core.get(drop_id)
        if code == "captcha" or (drop and drop["refs"] and code in ("ok", "already")):
            # капча и ссылка приглашения показываются в личке с ботом
            return await call.answer(url=await core.join_link(bot, drop_id))
    except Exception:
        log.warning("Участие %s", call.data, exc_info=True)
        text = "Не получилось проверить условия, попробуйте позже"
    await call.answer(text, show_alert=True)


@router.callback_query(F.data.regexp(r"^cap:\d+:\d+$"))
async def captcha(call: CallbackQuery, bot: Bot):
    _, drop_id, value = call.data.split(":")
    ok, referrer = core.solve_captcha(int(drop_id), call.from_user.id, int(value))
    await call.answer("Верно" if ok else "Неверно, вот новый пример")
    try:
        await call.message.delete()
    except Exception:
        log.debug("Капча не удалена")
    try:
        await enter(bot, call.from_user, int(drop_id), referrer, ok)
    except Exception:
        log.warning("Участие после капчи %s", drop_id, exc_info=True)
        await core.notify(bot, call.from_user.id, "Не получилось, нажмите кнопку под постом ещё раз.")


# ---------------------------------------------------------------- меню и каналы
@router.message(CommandStart(), private)
@router.message(Command("menu", "cancel"), private)
async def start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(HOME, reply_markup=home_kb())


@router.callback_query(F.data == "menu")
async def menu(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.message.answer(HOME, reply_markup=home_kb())
    await call.answer()


@router.my_chat_member(F.chat.type == "channel")
async def added(event: ChatMemberUpdated, bot: Bot):
    if event.new_chat_member.status != "administrator":
        await db.query("DELETE FROM channels WHERE chat=?", event.chat.id)
        return
    await core.remember_channel(event.from_user.id, event.chat.id, event.chat.title)
    await core.notify(bot, event.from_user.id, f"Канал «{escape(event.chat.title or '')}» подключён.", home_kb())


# ---------------------------------------------------------------- создание
@router.callback_query(F.data == "new")
async def new(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await state.set_state(New.channels)
    await state.update_data(channels=[])
    await call.message.answer("Пришлите @username канала или перешлите пост из него. Каналов может быть до 5.",
                              reply_markup=kb(MENU))
    await call.answer()


@router.message(New.channels, private)
async def got_channel(message: Message, state: FSMContext, bot: Bot):
    origin = getattr(message.forward_origin, "chat", None)
    target = origin.id if origin else (message.text or "").strip().replace("https://t.me/", "@")
    if isinstance(target, str) and not target.startswith("@"):
        return await message.answer("Нужен @username или пересланный пост из канала.")
    try:
        chat = await core.check_channel(bot, target, message.from_user.id)
    except core.Refused as error:
        return await message.answer(escape(str(error)))
    await core.remember_channel(message.from_user.id, chat.id, chat.title)
    channels = (await state.get_data())["channels"]
    if all(c[0] != chat.id for c in channels):
        channels = (channels + [[chat.id, chat.title]])[:5]
    await state.update_data(channels=channels)
    names = ", ".join(escape(c[1]) for c in channels)
    await message.answer(f"Каналы: {names}\nМожно прислать ещё один.",
                         reply_markup=kb([("Дальше", "channels_ok")], MENU))


@router.callback_query(New.channels, F.data == "channels_ok")
async def channels_done(call: CallbackQuery, state: FSMContext):
    if not (await state.get_data())["channels"]:
        return await call.answer("Сначала пришлите канал", show_alert=True)
    await state.set_state(New.post)
    await call.message.answer("Пришлите пост: текст, фото, видео или GIF с подписью. Напишите приз и условия.",
                              reply_markup=kb(MENU))
    await call.answer()


@router.message(New.post, private, F.text | F.photo | F.video | F.animation)
async def got_post(message: Message, state: FSMContext):
    media, kind = None, None
    if message.animation:
        media, kind = message.animation.file_id, "animation"
    elif message.video:
        media, kind = message.video.file_id, "video"
    elif message.photo:
        media, kind = message.photo[-1].file_id, "photo"
    raw = message.text or message.caption or ""
    limit = 900 if media else 3800
    if not raw or len(raw) > limit:
        return await message.answer(f"Нужен текст не длиннее {limit} символов.")
    await state.update_data(body=message.html_text, media=media, media_kind=kind)
    await state.set_state(New.button)
    await message.answer("Какой текст на кнопке? До 30 символов или <code>-</code> для «Участвовать».",
                         reply_markup=kb(MENU))


@router.message(New.button, private, F.text)
async def got_button(message: Message, state: FSMContext):
    label = "" if message.text.strip() == "-" else message.text.strip()
    if len(label) > 30:
        return await message.answer("До 30 символов.")
    await state.update_data(button=label)
    await state.set_state(New.winners)
    await message.answer("Сколько победителей? От 1 до 50.", reply_markup=kb(MENU))


@router.message(New.winners, private, F.text)
async def got_winners(message: Message, state: FSMContext):
    if not message.text.isdigit() or not 1 <= int(message.text) <= 50:
        return await message.answer("Число от 1 до 50.")
    await state.update_data(winners=int(message.text))
    await state.set_state(New.end)
    await message.answer("Когда подвести итоги?\n\nСрок: <code>2ч</code>, <code>3д</code>, <code>1д 12ч</code>\n"
                         "Или число участников: <code>100</code>", reply_markup=kb(MENU))


@router.message(New.end, private, F.text)
async def got_end(message: Message, state: FSMContext):
    parsed = core.parse_end(message.text)
    data = await state.get_data()
    if not parsed or (parsed[1] and parsed[1] < data["winners"]):
        return await message.answer("Не понял. Примеры: <code>30м</code>, <code>2д</code>, <code>100</code>. "
                                    "Участников должно быть не меньше, чем победителей.")
    await state.update_data(seconds=parsed[0], people=parsed[1])
    await state.set_state(New.start)
    await message.answer("Когда опубликовать? <code>-</code> — сразу, или через сколько: <code>3ч</code>, "
                         "<code>1д 2ч</code>.", reply_markup=kb(MENU))


@router.message(New.start, private, F.text)
async def got_start(message: Message, state: FSMContext):
    delay = None
    if message.text.strip() != "-":
        parsed = core.parse_end(message.text)
        if not parsed or not parsed[0] or parsed[0] > 60 * 86400:
            return await message.answer("Пример: <code>3ч</code> или <code>-</code>.")
        delay = parsed[0]
    await state.update_data(delay=delay)
    await state.set_state(New.required)
    await message.answer("На какие ещё каналы нужно подписаться? @username через пробел (до 5, бот там "
                         "администратор) или <code>-</code>.", reply_markup=kb(MENU))


def options_kb(data):
    rows = [[(f"{'✓ ' if data.get(key) else ''}{name}", f"opt:{key}")] for key, name in OPTIONS]
    return kb(*rows, [("Опубликовать", "publish")], [("Заново", "new")], MENU)


@router.message(New.required, private, F.text)
async def got_required(message: Message, state: FSMContext, bot: Bot):
    try:
        required = await core.check_required(bot, message.text)
    except core.Refused as error:
        return await message.answer(escape(str(error)))
    data = await state.update_data(required=required)
    await state.set_state(New.options)
    if data["media"]:
        send = {"photo": message.answer_photo, "video": message.answer_video, "animation": message.answer_animation}
        await send[data["media_kind"]](data["media"], caption=data["body"])
    else:
        await message.answer(data["body"])
    end = f"когда наберётся {data['people']} участников" if data["people"] else "по времени"
    await message.answer(
        f"<b>Проверьте</b>\nКаналы: {', '.join(escape(c[1]) for c in data['channels'])}\n"
        f"Победителей: {data['winners']}\nИтоги: {end}\nДоп. каналы: {escape(required) or 'нет'}\n"
        f"Кнопка: {escape(data['button'] or core.DEFAULT_BUTTON)}\n\nОтметьте нужные условия:",
        reply_markup=options_kb(data))


@router.callback_query(New.options, F.data.regexp(r"^opt:(captcha|premium|boost|refs)$"))
async def option(call: CallbackQuery, state: FSMContext):
    key = call.data[4:]
    data = await state.get_data()
    data = await state.update_data({key: not data.get(key)})
    await call.message.edit_reply_markup(reply_markup=options_kb(data))
    await call.answer()


@router.callback_query(New.options, F.data == "publish")
async def publish(call: CallbackQuery, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    await call.answer()
    starts = int(call.message.date.timestamp()) + data["delay"] if data["delay"] else None
    try:
        drop_id = await core.publish(bot, call.from_user.id, {
            **data, "starts": starts, **{key: bool(data.get(key)) for key, _ in OPTIONS}})
    except core.Refused as error:
        return await call.message.answer(escape(str(error)), reply_markup=home_kb())
    done = "запланирован" if starts else "опубликован"
    await call.message.answer(f"Розыгрыш №{drop_id} {done}.", reply_markup=manage_kb(drop_id, "active"))


# ---------------------------------------------------------------- управление
STATUS = {"scheduled": "запланирован", "active": "идёт", "done": "завершён", "cancelled": "отменён",
          "failed": "не опубликован", "draft": "готовится"}


def manage_kb(drop_id, status, found=()):
    if status == "active":
        return kb([("Подвести итоги сейчас", f"m:finish:{drop_id}")], [("Отменить", f"m:cancel:{drop_id}")], MENU)
    if status == "scheduled":
        return kb([("Отменить", f"m:cancel:{drop_id}")], MENU)
    rows = [[(f"Заменить {i}. {w['name'][:30]}", f"r:{drop_id}:{w['user_id']}")] for i, w in enumerate(found, 1)]
    return kb(*rows, MENU)


@router.callback_query(F.data == "mine")
async def mine(call: CallbackQuery):
    found = await db.query("SELECT id, chat_title, status FROM drops WHERE owner=? ORDER BY id DESC LIMIT 15",
                           call.from_user.id)
    rows = [[(f"№{d['id']} · {d['chat_title'][:25]} · {STATUS[d['status']]}", f"m:open:{d['id']}")] for d in found]
    await call.message.answer("Ваши розыгрыши:" if found else "Розыгрышей пока нет.", reply_markup=kb(*rows, MENU))
    await call.answer()


async def own(call, drop_id):
    drop = await core.get(drop_id)
    if not drop or drop["owner"] != call.from_user.id:
        await call.answer("Розыгрыш не найден", show_alert=True)
        return None
    return drop


@router.callback_query(F.data.regexp(r"^m:(open|finish|cancel):\d+$"))
async def manage(call: CallbackQuery, bot: Bot):
    _, action, number = call.data.split(":")
    if not (drop := await own(call, int(number))):
        return
    await call.answer()
    if action == "finish":
        try:
            if not await core.finish(bot, drop["id"]):
                await call.message.answer("Этот розыгрыш уже не идёт.")
        except Exception:
            log.warning("Итоги %s", drop["id"], exc_info=True)
            return await call.message.answer("Не получилось проверить участников. Проверьте права бота в каналах.")
    elif action == "cancel":
        await core.cancel(bot, drop)
    drop = await core.get(drop["id"])
    found = await core.winners(drop["id"])
    text = (await core.results_text(drop["id"]) if drop["status"] == "done" else
            f"<b>Розыгрыш №{drop['id']}</b>\n{escape(drop['chat_title'])}\nУчастников: {await core.count(drop['id'])}\n"
            f"Статус: {STATUS[drop['status']]}")
    await call.message.answer(text, reply_markup=manage_kb(drop["id"], drop["status"], found))


@router.callback_query(F.data.regexp(r"^r:\d+:\d+$"))
async def replace(call: CallbackQuery, bot: Bot):
    _, number, user_id = call.data.split(":")
    if not (drop := await own(call, int(number))) or drop["status"] != "done":
        return
    await call.answer("Выбираю…")
    try:
        new_winner = await core.reroll(bot, drop["id"], int(user_id))
    except Exception:
        log.warning("Замена %s", drop["id"], exc_info=True)
        new_winner = None
    if not new_winner:
        return await call.message.answer("Заменить не получилось: нет подходящих участников или победитель уже заменён.")
    await call.message.answer(await core.results_text(drop["id"]),
                              reply_markup=manage_kb(drop["id"], "done", await core.winners(drop["id"])))


@router.message(private)
async def fallback(message: Message, state: FSMContext):
    if await state.get_state():
        return await message.answer("Пришлите то, что просил выше, или /cancel")
    await message.answer(HOME, reply_markup=home_kb())


# ---------------------------------------------------------------- запуск
async def watch(bot):
    while True:
        try:
            await core.tick(bot)
        except Exception:
            log.exception("Проверка розыгрышей")
        await asyncio.sleep(10)


async def serve(bot):
    """Мини-приложение и API. На Render ещё самопинг, чтобы бесплатный сервис не засыпал."""
    runner = web.AppRunner(webapp.build(bot))
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.environ["PORT"])).start()
    url = core.public_url()
    while True:
        await asyncio.sleep(600)
        if url:
            try:
                async with aiohttp.ClientSession() as session:
                    await session.get(url)
            except Exception:
                log.warning("Самопинг не прошёл", exc_info=True)


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    token = os.getenv("BOT_TOKEN", "").strip()
    if not re.match(r"^\d+:", token):
        raise SystemExit("Впиши BOT_TOKEN в .env")
    await db.init()
    bot = Bot(token, default=DefaultBotProperties(parse_mode="HTML", link_preview_is_disabled=True))
    dp = Dispatcher()
    dp.include_router(router)
    await bot.set_my_commands([BotCommand(command="start", description="Меню"),
                               BotCommand(command="cancel", description="Отменить ввод")])
    if app_url():
        await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Giveaway", web_app=WebAppInfo(url=app_url())))
    tasks = [asyncio.create_task(watch(bot))]
    if os.getenv("PORT"):
        tasks.append(asyncio.create_task(serve(bot)))
    try:
        await dp.start_polling(bot)
    finally:
        for task in tasks:
            task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
