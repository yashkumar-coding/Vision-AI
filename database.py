from datetime import datetime, timezone
import os
from pathlib import Path
import tempfile
from typing import Generator

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    create_engine,
    inspect,
)
from sqlalchemy.engine import Engine, URL
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker


BASE_DIR = Path(__file__).resolve().parent
DATABASE_URL = os.getenv("DATABASE_URL")
if DATABASE_URL:
    engine = create_engine(
        DATABASE_URL,
        connect_args={"check_same_thread": False},
    )
else:
    database_path = (
        Path(tempfile.gettempdir()) / "vision_ai.db"
        if os.getenv("VERCEL") == "1"
        else BASE_DIR / "vision_ai.db"
    )
    DATABASE_URL = URL.create("sqlite", database=str(database_path)).render_as_string(hide_password=False)
    engine = create_engine(
        DATABASE_URL,
        connect_args={"check_same_thread": False},
    )
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)

    conversations: Mapped[list["Conversation"]] = relationship(
        back_populates="owner",
        cascade="all, delete-orphan",
    )
    messages: Mapped[list["ChatMessage"]] = relationship(
        back_populates="owner",
        cascade="all, delete-orphan",
    )


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(120), nullable=False, default="New chat")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)

    owner: Mapped[User] = relationship(back_populates="conversations")
    messages: Mapped[list["ChatMessage"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="ChatMessage.id",
    )


class ChatMessage(Base):
    __tablename__ = "chat_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    conversation_id: Mapped[int | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    image: Mapped[str | None] = mapped_column(String(255), nullable=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime, default=utc_now)

    owner: Mapped[User] = relationship(back_populates="messages")
    conversation: Mapped[Conversation | None] = relationship(back_populates="messages")


CHAT_MESSAGE_CONTEXT_INDEX = Index(
    "ix_chat_messages_conversation_timestamp",
    ChatMessage.conversation_id,
    ChatMessage.timestamp,
)


def _add_column(engine: Engine, table_name: str, column_name: str, definition: str) -> None:
    columns = {column["name"] for column in inspect(engine).get_columns(table_name)}
    if column_name not in columns:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                f'ALTER TABLE "{table_name}" ADD COLUMN "{column_name}" {definition}'
            )


def _rebuild_username_only_users_table(bind: Engine) -> None:
    columns = {column["name"] for column in inspect(bind).get_columns("users")}
    if "email" not in columns and "password" not in columns:
        return
    if bind.dialect.name != "sqlite":
        raise RuntimeError("The username-only users migration requires SQLite.")

    password_hash = (
        'COALESCE(NULLIF("password_hash", \'\'), "password", \'\')'
        if "password" in columns and "password_hash" in columns
        else 'COALESCE("password", \'\')'
        if "password" in columns
        else 'COALESCE("password_hash", \'\')'
    )
    created_at = (
        'COALESCE("created_at", CURRENT_TIMESTAMP)'
        if "created_at" in columns
        else "CURRENT_TIMESTAMP"
    )

    connection = bind.connect()
    try:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        connection.commit()
        with connection.begin():
            connection.exec_driver_sql(
                """
                CREATE TABLE users_username_only (
                    id INTEGER NOT NULL PRIMARY KEY,
                    username VARCHAR(50) NOT NULL UNIQUE,
                    password_hash VARCHAR(255) NOT NULL,
                    created_at DATETIME NOT NULL
                )
                """
            )
            connection.exec_driver_sql(
                f"""
                INSERT INTO users_username_only (id, username, password_hash, created_at)
                SELECT id, username, {password_hash}, {created_at}
                FROM users
                """
            )
            connection.exec_driver_sql("DROP TABLE users")
            connection.exec_driver_sql("ALTER TABLE users_username_only RENAME TO users")
            connection.exec_driver_sql("CREATE INDEX ix_users_id ON users (id)")
            connection.exec_driver_sql("CREATE INDEX ix_users_username ON users (username)")
    finally:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
        connection.commit()
        connection.close()


def migrate_database(bind: Engine = engine) -> None:
    Base.metadata.create_all(bind=bind)

    user_columns = {column["name"] for column in inspect(bind).get_columns("users")}
    if "password_hash" not in user_columns:
        _add_column(bind, "users", "password_hash", "VARCHAR(255)")
        user_columns.add("password_hash")
    if "created_at" not in user_columns:
        _add_column(bind, "users", "created_at", "DATETIME")
        user_columns.add("created_at")

    with bind.begin() as connection:
        if "password" in user_columns:
            connection.exec_driver_sql(
                """
                UPDATE users
                SET password_hash = password
                WHERE (password_hash IS NULL OR password_hash = '')
                  AND password IS NOT NULL
                """
            )
        connection.exec_driver_sql(
            "UPDATE users SET created_at = CURRENT_TIMESTAMP WHERE created_at IS NULL"
        )

    _rebuild_username_only_users_table(bind)

    message_columns = {column["name"] for column in inspect(bind).get_columns("chat_messages")}
    if "timestamp" not in message_columns:
        _add_column(bind, "chat_messages", "timestamp", "DATETIME")
    if "conversation_id" not in message_columns:
        _add_column(
            bind,
            "chat_messages",
            "conversation_id",
            "INTEGER REFERENCES conversations(id) ON DELETE CASCADE",
        )

    with bind.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE chat_messages SET timestamp = CURRENT_TIMESTAMP WHERE timestamp IS NULL"
        )
        legacy_users = connection.exec_driver_sql(
            """
            SELECT DISTINCT user_id
            FROM chat_messages
            WHERE conversation_id IS NULL
            ORDER BY user_id
            """
        ).fetchall()
        for (user_id,) in legacy_users:
            first_message = connection.exec_driver_sql(
                """
                SELECT message
                FROM chat_messages
                WHERE user_id = ? AND role = 'user'
                ORDER BY timestamp, id
                LIMIT 1
                """,
                (user_id,),
            ).scalar_one_or_none()
            title_source = (first_message or "Previous conversation").strip().replace("\n", " ")
            title = title_source[:117]
            if len(title_source) > 117:
                title += "..."
            created_at = connection.exec_driver_sql(
                "SELECT MIN(timestamp) FROM chat_messages WHERE user_id = ?",
                (user_id,),
            ).scalar_one()
            updated_at = connection.exec_driver_sql(
                "SELECT MAX(timestamp) FROM chat_messages WHERE user_id = ?",
                (user_id,),
            ).scalar_one()
            result = connection.exec_driver_sql(
                """
                INSERT INTO conversations (user_id, title, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (user_id, title, created_at, updated_at),
            )
            conversation_id = result.lastrowid
            connection.exec_driver_sql(
                """
                UPDATE chat_messages
                SET conversation_id = ?
                WHERE user_id = ? AND conversation_id IS NULL
                """,
                (conversation_id, user_id),
            )

    CHAT_MESSAGE_CONTEXT_INDEX.create(bind=bind, checkfirst=True)


def init_db() -> None:
    migrate_database()


def get_db() -> Generator:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
