import os
import csv
import asyncio
import logging
from io import StringIO
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from db import SessionLocal, Bot, Preset, User  # користи ги постоечките модели/табели
from telegram import error as tg_error
from telegram.ext import Application
from handlers import get_handlers

app = FastAPI(title="Telegram Multi-Bot Control Panel")

# -------------------- Pydantic models --------------------
class BotCreate(BaseModel):
    name: Optional[str] = None
    bot_username: str = Field(..., description="Без @")
    bot_token: str
    default_channel_id: Optional[str] = None
    auto_approve_enabled: bool = True
    auto_reply_enabled: bool = True
    auto_reply_type: str = "text"
    auto_reply_text: Optional[str] = None
    auto_reply_media_file_id: Optional[str] = None
    enabled: bool = True

class BotUpdate(BaseModel):
    name: Optional[str] = None
    bot_username: Optional[str] = None
    bot_token: Optional[str] = None
    default_channel_id: Optional[str] = None
    auto_approve_enabled: Optional[bool] = None
    auto_reply_enabled: Optional[bool] = None
    auto_reply_type: Optional[str] = None
    auto_reply_text: Optional[str] = None
    auto_reply_media_file_id: Optional[str] = None
    enabled: Optional[bool] = None
    active_preset_id: Optional[int] = None

class PresetCreate(BaseModel):
    type: str = "text"            # text|photo|video
    text: Optional[str] = None
    media_file_id: Optional[str] = None

class PresetUpdate(BaseModel):
    type: Optional[str] = None
    text: Optional[str] = None
    media_file_id: Optional[str] = None

class MessageCreate(BaseModel):
    telegram_user_id: int
    type: str = "text"            # text|photo|video
    content: Optional[str] = None # text или caption
    media_file_id: Optional[str] = None

class BroadcastCreate(BaseModel):
    type: str = "text"            # text|photo|video
    content: Optional[str] = None
    media_file_id: Optional[str] = None


# -------------------- UI --------------------
@app.get("/", response_class=HTMLResponse)
def admin_ui():
    with open("admin.html", "r", encoding="utf-8") as f:
        return HTMLResponse(f.read())


# -------------------- Lifecycle --------------------
@app.on_event("startup")
async def startup_event():
    # логирај ја локацијата на DB (за сигурност)
    logging.basicConfig(level=logging.INFO)
    logging.info("DB file: %s", os.path.abspath("app.db"))
    from bot_runtime import start_all_bots  # избегни циклични импорти
    await start_all_bots()
    logging.info("Application started")


# -------------------- Bots --------------------
@app.get("/bots")
def list_bots():
    db = SessionLocal()
    try:
        bots = db.query(Bot).all()
        return [
            {
                "id": b.id,
                "username": b.bot_username,
                "name": b.name,
                "channel": b.default_channel_id,
                "enabled": b.enabled,
                "autoApprove": b.auto_approve_enabled,
                "autoReply": b.auto_reply_enabled,
                "activePresetId": b.active_preset_id,
            }
            for b in bots
        ]
    finally:
        db.close()


@app.post("/bots")
async def create_bot(bot: BotCreate):
    db = SessionLocal()
    try:
        b = Bot(
            name=bot.name,
            bot_username=bot.bot_username.strip().lstrip("@"),
            bot_token=bot.bot_token.strip(),
            default_channel_id=bot.default_channel_id,
            auto_approve_enabled=bot.auto_approve_enabled,
            auto_reply_enabled=bot.auto_reply_enabled,
            auto_reply_type=bot.auto_reply_type,
            auto_reply_text=bot.auto_reply_text,
            auto_reply_media_file_id=bot.auto_reply_media_file_id,
            enabled=bot.enabled,
        )
        db.add(b)
        db.commit()
        db.refresh(b)
        new_id = b.id
    finally:
        db.close()

    # стартувај го ботот
    from bot_runtime import add_and_start_bot
    db2 = SessionLocal()
    try:
        b2 = db2.query(Bot).get(new_id)
    finally:
        db2.close()
    await add_and_start_bot(b2)

    return {"ok": True, "id": new_id}


@app.put("/bots/{bot_id}")
def update_bot(bot_id: int, patch: BotUpdate):
    db = SessionLocal()
    try:
        b = db.query(Bot).get(bot_id)
        if not b:
            raise HTTPException(404, "Bot not found")
        for field, value in patch.dict(exclude_unset=True).items():
            if field == "bot_username" and value:
                setattr(b, field, value.strip().lstrip("@"))
            else:
                setattr(b, field, value)
        db.commit()
        return {"ok": True}
    finally:
        db.close()


@app.delete("/bots/{bot_id}")
def delete_bot(bot_id: int):
    db = SessionLocal()
    try:
        b = db.query(Bot).get(bot_id)
        if not b:
            raise HTTPException(404, "Bot not found")
        db.delete(b)
        db.commit()
        return {"ok": True}
    finally:
        db.close()


# -------------------- Presets --------------------
@app.get("/bots/{bot_id}/presets")
def list_presets(bot_id: int):
    db = SessionLocal()
    try:
        ps = db.query(Preset).filter(Preset.bot_id == bot_id).all()
        return [{"id": p.id, "type": p.type, "text": p.text, "media_file_id": p.media_file_id} for p in ps]
    finally:
        db.close()


@app.post("/bots/{bot_id}/presets")
def create_preset(bot_id: int, body: PresetCreate):
    db = SessionLocal()
    try:
        if not db.query(Bot).get(bot_id):
            raise HTTPException(404, "Bot not found")
        p = Preset(bot_id=bot_id, type=body.type, text=body.text, media_file_id=body.media_file_id)
        db.add(p)
        db.commit()
        db.refresh(p)
        return {"ok": True, "id": p.id}
    finally:
        db.close()


@app.put("/bots/{bot_id}/presets/{preset_id}")
def update_preset(bot_id: int, preset_id: int, body: PresetUpdate):
    db = SessionLocal()
    try:
        p = db.query(Preset).filter(Preset.id == preset_id, Preset.bot_id == bot_id).first()
        if not p:
            raise HTTPException(404, "Preset not found")
        for k, v in body.dict(exclude_unset=True).items():
            setattr(p, k, v)
        db.commit()
        return {"ok": True}
    finally:
        db.close()


@app.post("/bots/{bot_id}/presets/{preset_id}/activate")
def activate_preset(bot_id: int, preset_id: int):
    db = SessionLocal()
    try:
        b = db.query(Bot).get(bot_id)
        p = db.query(Preset).filter(Preset.id == preset_id, Preset.bot_id == bot_id).first()
        if not b or not p:
            raise HTTPException(404, "Bot or Preset not found")
        b.active_preset_id = p.id
        db.commit()
        return {"ok": True}
    finally:
        db.close()


@app.delete("/bots/{bot_id}/presets/{preset_id}")
def delete_preset(bot_id: int, preset_id: int):
    db = SessionLocal()
    try:
        p = db.query(Preset).filter(Preset.id == preset_id, Preset.bot_id == bot_id).first()
        if not p:
            raise HTTPException(404, "Preset not found")
        db.delete(p)
        db.commit()
        return {"ok": True}
    finally:
        db.close()


# -------------------- Send 1:1 --------------------
@app.post("/bots/{bot_id}/message")
async def send_one(bot_id: int, m: MessageCreate):
    db = SessionLocal()
    try:
        b = db.query(Bot).get(bot_id)
        if not b:
            raise HTTPException(404, "Bot not found")
    finally:
        db.close()

    app_obj = Application.builder().token(b.bot_token).build()
    for h in get_handlers():
        app_obj.add_handler(h)
    await app_obj.initialize()
    await app_obj.start()

    try:
        if m.type == "text":
            await app_obj.bot.send_message(m.telegram_user_id, m.content or "")
        elif m.type == "photo":
            if not m.media_file_id:
                raise HTTPException(400, "media_file_id required for photo")
            await app_obj.bot.send_photo(m.telegram_user_id, photo=m.media_file_id, caption=m.content or None)
        elif m.type == "video":
            if not m.media_file_id:
                raise HTTPException(400, "media_file_id required for video")
            await app_obj.bot.send_video(m.telegram_user_id, video=m.media_file_id, caption=m.content or None)
        else:
            raise HTTPException(400, "Invalid type")
    except tg_error.Forbidden:
        raise HTTPException(403, "User hasn't opened a chat with the bot.")
    finally:
        await app_obj.stop()
        await app_obj.shutdown()

    return {"ok": True}


# -------------------- Broadcast --------------------
@app.post("/bots/{bot_id}/broadcast")
async def broadcast(bot_id: int, b: BroadcastCreate):
    db = SessionLocal()
    try:
        bot_row = db.query(Bot).get(bot_id)
        if not bot_row:
            raise HTTPException(404, "Bot not found")
        users = db.query(User).filter(User.bot_id == bot_id).all()
        user_ids = [u.telegram_user_id for u in users]
    finally:
        db.close()

    if not user_ids:
        return {"ok": True, "total": 0, "sent": 0, "blocked": 0, "errors": 0}

    app_obj = Application.builder().token(bot_row.bot_token).build()
    await app_obj.initialize()
    await app_obj.start()

    sent = blocked = errors = 0
    try:
        for uid in user_ids:
            try:
                if b.type == "text":
                    await app_obj.bot.send_message(uid, b.content or "")
                elif b.type == "photo":
                    if not b.media_file_id:
                        raise HTTPException(400, "media_file_id required for photo")
                    await app_obj.bot.send_photo(uid, photo=b.media_file_id, caption=b.content or None)
                elif b.type == "video":
                    if not b.media_file_id:
                        raise HTTPException(400, "media_file_id required for video")
                    await app_obj.bot.send_video(uid, video=b.media_file_id, caption=b.content or None)
                else:
                    raise HTTPException(400, "Invalid type")
                sent += 1
            except tg_error.Forbidden:
                blocked += 1
            except Exception:
                errors += 1
            await asyncio.sleep(0.05)
    finally:
        await app_obj.stop()
        await app_obj.shutdown()

    return {"ok": True, "total": len(user_ids), "sent": sent, "blocked": blocked, "errors": errors}


# -------------------- Users (NEW) --------------------
@app.get("/bots/{bot_id}/users")
def list_users(bot_id: int):
    db = SessionLocal()
    try:
        rows = (
            db.query(User)
            .filter(User.bot_id == bot_id)
            .order_by(getattr(User, "created_at", User.id).desc())
            .all()
        )
        return [
            {
                "id": u.id,
                "telegram_user_id": u.telegram_user_id,
                "username": u.username,
                "first_name": u.first_name,
                "last_name": u.last_name,
                "created_at": (u.created_at.isoformat() if getattr(u, "created_at", None) else None),
            }
            for u in rows
        ]
    finally:
        db.close()


@app.get("/bots/{bot_id}/users/export")
def export_users_csv(bot_id: int):
    db = SessionLocal()
    try:
        rows = (
            db.query(User)
            .filter(User.bot_id == bot_id)
            .order_by(getattr(User, "created_at", User.id).desc())
            .all()
        )
        sio = StringIO()
        writer = csv.writer(sio)
        writer.writerow(["id","telegram_user_id","username","first_name","last_name","created_at"])
        for u in rows:
            writer.writerow([
                u.id,
                u.telegram_user_id,
                u.username or "",
                u.first_name or "",
                u.last_name or "",
                (u.created_at.isoformat() if getattr(u, "created_at", None) else "")
            ])
        sio.seek(0)
        return StreamingResponse(
            sio,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="bot_{bot_id}_users.csv"'},
        )
    finally:
        db.close()


# -------------------- Entrypoint --------------------
if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="0.0.0.0", port=8000)
