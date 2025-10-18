import os
from datetime import datetime
from sqlalchemy import (
    create_engine, Column, Integer, String, Boolean, DateTime,
    ForeignKey, Text
)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker
from sqlalchemy.exc import OperationalError

DB_URL = os.getenv("DB_URL", "sqlite:///app.db")
engine = create_engine(DB_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
Base = declarative_base()


class Bot(Base):
    __tablename__ = "bots"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=True)
    bot_username = Column(String, nullable=False)  # без @
    bot_token = Column(String, nullable=False, unique=True)
    default_channel_id = Column(String, nullable=True)

    # флагови
    enabled = Column(Boolean, default=True)
    auto_approve_enabled = Column(Boolean, default=True)
    auto_reply_enabled = Column(Boolean, default=True)

    # legacy auto-reply (fallback ако нема активен preset)
    auto_reply_type = Column(String, default="text")  # text|photo|video
    auto_reply_text = Column(Text, nullable=True)
    auto_reply_media_file_id = Column(String, nullable=True)

    # активен preset (FK кон presets.id)
    active_preset_id = Column(Integer, ForeignKey("presets.id"), nullable=True)

    # кажи експлицитно кој FK ја врзува оваа релација
    presets = relationship(
        "Preset",
        back_populates="bot",
        cascade="all, delete-orphan",
        foreign_keys="Preset.bot_id",
    )

    # helper до активниот preset
    active_preset = relationship(
        "Preset",
        foreign_keys=[active_preset_id],
        uselist=False,
        viewonly=True,
    )


class Preset(Base):
    __tablename__ = "presets"
    id = Column(Integer, primary_key=True)
    bot_id = Column(Integer, ForeignKey("bots.id"))
    type = Column(String, default="text")  # text|photo|video
    text = Column(Text, nullable=True)
    media_file_id = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    bot = relationship(
        "Bot",
        back_populates="presets",
        foreign_keys=[bot_id],
    )


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    bot_id = Column(Integer, ForeignKey("bots.id"))
    telegram_user_id = Column(Integer, index=True)
    first_name = Column(String, nullable=True)
    last_name = Column(String, nullable=True)
    username = Column(String, nullable=True)
    last_seen_at = Column(DateTime, default=datetime.utcnow, nullable=True)


class JoinRequest(Base):
    __tablename__ = "join_requests"
    id = Column(Integer, primary_key=True)
    bot_id = Column(Integer, ForeignKey("bots.id"))
    telegram_user_id = Column(Integer, index=True)
    channel_id = Column(String, nullable=True)
    status = Column(String, default="pending")  # pending|approved|failed
    created_at = Column(DateTime, default=datetime.utcnow)  # за debounce


class Message(Base):
    __tablename__ = "messages"
    id = Column(Integer, primary_key=True)
    bot_id = Column(Integer, ForeignKey("bots.id"))
    telegram_user_id = Column(Integer, index=True)
    type = Column(String)  # text|photo|video
    content = Column(Text, nullable=True)
    file_id = Column(String, nullable=True)
    status = Column(String, default="sent")
    created_at = Column(DateTime, default=datetime.utcnow)


def soft_migrate():
    """Лесни ALTER-и за SQLite + создавање табели."""
    Base.metadata.create_all(engine)
    with engine.connect() as cx:
        def add_col(table, coldef):
            try:
                cx.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {coldef}")
            except OperationalError:
                pass

        add_col("join_requests", "created_at DATETIME")
        add_col("bots", "active_preset_id INTEGER")
        add_col("bots", "auto_reply_type VARCHAR")
        add_col("bots", "auto_reply_text TEXT")
        add_col("bots", "auto_reply_media_file_id VARCHAR")
        add_col("bots", "enabled BOOLEAN")
        add_col("bots", "auto_approve_enabled BOOLEAN")
        add_col("bots", "auto_reply_enabled BOOLEAN")


soft_migrate()
