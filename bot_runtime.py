# bot_runtime.py
# Python-Telegram-Bot v21.x (async)
import logging
from typing import Dict, Set

from telegram.ext import Application
from db import SessionLocal, Bot
from handlers import get_handlers

# Живо map на стартувани PTB Application-и по bot_id
APPS: Dict[int, Application] = {}

# Сет од токени што моментално се во polling (против дупликат инстанци)
RUNNING_TOKENS: Set[str] = set()


async def _start_application_for_bot(bot_row: Bot):
    """
    Стартува PTB Application за дадениот Bot запис (ако веќе не работи ист токен).
    """
    if not bot_row.enabled:
        logging.info(f"Bot #{bot_row.id} @{bot_row.bot_username} is disabled. Skip start.")
        return

    # Ако токенот веќе е во употреба -> не стартувај втор updater (ќе фрли Conflict)
    if bot_row.bot_token in RUNNING_TOKENS:
        logging.info(f"Token already running, skip start: @{bot_row.bot_username}")
        return

    app = Application.builder().token(bot_row.bot_token).build()

    # Додај handlers (join request, /start, итн.)
    for h in get_handlers():
        app.add_handler(h)

    # Async lifecycle без run_polling() за да не го блокира FastAPI loop-от
    await app.initialize()
    await app.start()

    # Стартувај polling експлицитно преку updater (ова прави getUpdates во позадина)
    await app.updater.start_polling(
        allowed_updates=["chat_join_request", "message", "callback_query"],
        drop_pending_updates=True,  # игнорирај стари редици
    )

    APPS[bot_row.id] = app
    RUNNING_TOKENS.add(bot_row.bot_token)
    logging.info(f"Started bot #{bot_row.id} @{bot_row.bot_username}")


async def add_and_start_bot(bot_row: Bot):
    """
    Јавно API за старт на еден бот (користено кога ќе креираш нов преку /bots).
    """
    try:
        await _start_application_for_bot(bot_row)
    except Exception as e:
        logging.error(f"Bot start failed for id={bot_row.id}: {e}")
        # чистење ако делумно стартувал
        try:
            await stop_bot(bot_row.id)
        except Exception:
            pass
        raise


async def start_all_bots():
    """
    Ги стартува сите enabled=true ботови од базата (повикувано на FastAPI startup).
    """
    db = SessionLocal()
    try:
        rows = db.query(Bot).filter(Bot.enabled == True).all()
        for b in rows:
            try:
                await _start_application_for_bot(b)
            except Exception as e:
                logging.error(f"Bot start failed for id={b.id}: {e}")
    finally:
        db.close()


async def stop_bot(bot_id: int):
    """
    Го стопира одреден бот по ID, гаси polling и го вади токенот од RUNNING_TOKENS.
    """
    app = APPS.get(bot_id)
    if not app:
        # Сепак тргни го токенот ако можеш да го добиеш од DB
        try:
            db = SessionLocal()
            b = db.query(Bot).get(bot_id)
            if b:
                RUNNING_TOKENS.discard(b.bot_token)
            db.close()
        except Exception:
            pass
        return

    try:
        # Стопирај polling па самата апликација
        await app.updater.stop()
        await app.stop()
        await app.shutdown()
    except Exception as e:
        logging.warning(f"Error while stopping bot #{bot_id}: {e}")
    finally:
        # Тргни од регистарите
        try:
            db = SessionLocal()
            b = db.query(Bot).get(bot_id)
            if b:
                RUNNING_TOKENS.discard(b.bot_token)
            db.close()
        except Exception:
            pass

        APPS.pop(bot_id, None)
        logging.info(f"Stopped bot #{bot_id}")


async def restart_bot(bot_id: int):
    """
    Погодно ако уредиш конфигурација: стопирај и пак стартувај.
    """
    await stop_bot(bot_id)
    db = SessionLocal()
    try:
        b = db.query(Bot).get(bot_id)
        if b:
            await add_and_start_bot(b)
    finally:
        db.close()
