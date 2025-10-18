import logging
from datetime import datetime, timedelta

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import Forbidden
from telegram.ext import (
    ContextTypes,
    ChatJoinRequestHandler,
    CommandHandler,
)

from db import SessionLocal, Bot, User, JoinRequest, Message, Preset
from utils import render_template

PROMO_FALLBACK = "✅ Верификувано! Добредојде."
verification_message_ids: dict[int, int] = {}


def _get_bot(db, token: str) -> Bot | None:
    return db.query(Bot).filter(Bot.bot_token == token).first()


def _get_active_preset(db, bot: Bot) -> Preset | None:
    if bot.active_preset_id:
        p = db.query(Preset).filter(
            Preset.id == bot.active_preset_id, Preset.bot_id == bot.id
        ).first()
        if p:
            return p
    return None


async def on_join_request(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    db = SessionLocal()
    try:
        bot = _get_bot(db, ctx.bot.token)
        if not bot or not bot.enabled:
            return

        req = update.chat_join_request
        user_id = req.from_user.id
        channel_id = req.chat.id

        # debounce 2 минути
        recent = (
            db.query(JoinRequest)
            .filter(
                JoinRequest.bot_id == bot.id,
                JoinRequest.telegram_user_id == user_id,
                JoinRequest.channel_id == channel_id,
                JoinRequest.status.in_(["pending", "approved"]),
                JoinRequest.created_at >= datetime.utcnow() - timedelta(minutes=2),
            )
            .order_by(JoinRequest.id.desc())
            .first()
        )

        jr = JoinRequest(
            bot_id=bot.id, telegram_user_id=user_id, channel_id=channel_id, status="pending"
        )
        db.add(jr)
        db.commit()

        if not recent:
            start_link = f"https://t.me/{bot.bot_username}?start={user_id}"
            kb = InlineKeyboardMarkup.from_button(
                InlineKeyboardButton("🤖 Confirm you are not a robot", url=start_link)
            )
            try:
                msg = await ctx.bot.send_message(
                    chat_id=user_id,
                    text=f"To join *{req.chat.title}*, please confirm by tapping the button below:",
                    parse_mode="Markdown",
                    reply_markup=kb,
                )
                verification_message_ids[user_id] = msg.message_id
            except Forbidden as e:
                logging.info(f"DM blocked for {user_id}: {e}")
            except Exception as e:
                logging.warning(f"DM send error to {user_id}: {e}")

    except Exception as e:
        logging.error(f"join_request err: {e}")
    finally:
        db.close()


async def on_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return

    db = SessionLocal()
    try:
        bot = _get_bot(db, ctx.bot.token)
        if not bot or not bot.enabled:
            return

        msg = update.message
        user_id = msg.from_user.id
        chat_id = msg.chat.id

        # unsend /start веднаш
        try:
            await ctx.bot.delete_message(chat_id=chat_id, message_id=msg.message_id)
        except Exception as e:
            logging.warning(f"delete /start failed: {e}")

        # најди pending
        jr = (
            db.query(JoinRequest)
            .filter(
                JoinRequest.bot_id == bot.id,
                JoinRequest.telegram_user_id == user_id,
                JoinRequest.status == "pending",
            )
            .order_by(JoinRequest.id.desc())
            .first()
        )
        if not jr:
            return
        if jr.status != "pending":
            return

        # user upsert
        user = db.query(User).filter(User.bot_id == bot.id, User.telegram_user_id == user_id).first()
        if not user:
            user = User(
                bot_id=bot.id,
                telegram_user_id=user_id,
                first_name=msg.from_user.first_name,
                last_name=msg.from_user.last_name,
                username=msg.from_user.username,
            )
            db.add(user)
        user.last_seen_at = datetime.utcnow()
        db.commit()

        # approve
        if bot.auto_approve_enabled:
            try:
                await ctx.bot.approve_chat_join_request(jr.channel_id, user_id)
                jr.status = "approved"
                db.commit()
            except Exception as e:
                jr.status = "failed"
                db.commit()
                logging.error(f"approve err: {e}")
                return

        # active preset или legacy
        preset = _get_active_preset(db, bot)

        def render_text():
            return render_template(
                (preset.text if preset else bot.auto_reply_text) or PROMO_FALLBACK, user
            )

        if bot.auto_reply_enabled:
            vmid = verification_message_ids.pop(user_id, None)
            typ = (preset.type if preset else bot.auto_reply_type) or "text"
            file_id = (preset.media_file_id if preset else bot.auto_reply_media_file_id) or None
            text = render_text()

            try:
                if typ == "text":
                    if vmid:
                        try:
                            await ctx.bot.edit_message_text(chat_id=chat_id, message_id=vmid, text=text)
                        except Exception:
                            await ctx.bot.send_message(user_id, text)
                    else:
                        await ctx.bot.send_message(user_id, text)
                    db.add(Message(bot_id=bot.id, telegram_user_id=user_id, type="text", content=text))

                elif typ == "photo" and file_id:
                    if vmid:
                        try:
                            await ctx.bot.delete_message(chat_id=chat_id, message_id=vmid)
                        except Exception:
                            pass
                    await ctx.bot.send_photo(user_id, photo=file_id, caption=(preset.text if preset else bot.auto_reply_text) or None)
                    db.add(Message(bot_id=bot.id, telegram_user_id=user_id, type="photo",
                                   content=(preset.text if preset else bot.auto_reply_text), file_id=file_id))

                elif typ == "video" and file_id:
                    if vmid:
                        try:
                            await ctx.bot.delete_message(chat_id=chat_id, message_id=vmid)
                        except Exception:
                            pass
                    await ctx.bot.send_video(user_id, video=file_id, caption=(preset.text if preset else bot.auto_reply_text) or None)
                    db.add(Message(bot_id=bot.id, telegram_user_id=user_id, type="video",
                                   content=(preset.text if preset else bot.auto_reply_text), file_id=file_id))

                db.commit()
            except Exception as e:
                logging.error(f"auto-reply send err: {e}")

    except Exception as e:
        logging.error(f"/start err: {e}")
    finally:
        db.close()


def get_handlers():
    return [
        ChatJoinRequestHandler(on_join_request),
        CommandHandler("start", on_start),
    ]
