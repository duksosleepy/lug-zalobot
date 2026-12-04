"""SQLite persistence layer powered by APSW."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import apsw

from .phone import normalize_phone


@dataclass(frozen=True, slots=True)
class UserRecord:
    """Stored Zalo user mapping between user/chat IDs and phone number."""

    user_id: str
    chat_id: str
    phone_number: Optional[str]
    display_name: Optional[str]
    account_name: Optional[str]
    created_at: int
    updated_at: int

    def to_dict(self) -> dict[str, Any]:
        """Serialize the record for JSON responses."""
        return {
            "user_id": self.user_id,
            "chat_id": self.chat_id,
            "phone_number": self.phone_number,
            "display_name": self.display_name,
            "account_name": self.account_name,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class UserRepository:
    """Thread-safe APSW repository for Zalo bot users."""

    def __init__(self, db_path: str = "~/mise-data/lug-zalobot/zalobot.db") -> None:
        if db_path == ":memory:":
            self.db_path = ":memory:"
        else:
            expanded = Path(db_path).expanduser()
            expanded.parent.mkdir(parents=True, exist_ok=True)
            self.db_path = str(expanded)
        self._lock = threading.Lock()
        self._conn = apsw.Connection(self.db_path)
        self._configure_connection()
        self.init_schema()

    def _configure_connection(self) -> None:
        self._conn.pragma("busy_timeout", 5000)
        self._conn.pragma("foreign_keys", "ON")
        if self.db_path != ":memory:":
            self._conn.pragma("journal_mode", "WAL")
            self._conn.pragma("synchronous", "NORMAL")

    def init_schema(self) -> None:
        """Create tables and indexes if they do not exist."""
        with self._lock, self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id TEXT PRIMARY KEY,
                    chat_id TEXT NOT NULL,
                    phone_number TEXT UNIQUE,
                    display_name TEXT,
                    account_name TEXT,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_users_phone
                    ON users (phone_number);
                """
            )

    @staticmethod
    def _row_to_record(row: tuple[Any, ...]) -> UserRecord:
        return UserRecord(
            user_id=row[0],
            chat_id=row[1],
            phone_number=row[2],
            display_name=row[3],
            account_name=row[4],
            created_at=row[5],
            updated_at=row[6],
        )

    def upsert_user(
        self,
        *,
        user_id: str,
        chat_id: str,
        phone_number: Optional[str] = None,
        display_name: Optional[str] = None,
        account_name: Optional[str] = None,
    ) -> UserRecord:
        """Insert or update a user record by ``user_id``.

        If ``phone_number`` is provided, it is normalized to canonical E.164 format.
        Existing non-null ``phone_number``, ``display_name``, and ``account_name`` values
        are preserved when the incoming value is ``None``.
        """
        if not user_id or not chat_id:
            raise ValueError("user_id and chat_id are required")

        normalized_phone: Optional[str] = None
        if phone_number is not None:
            normalized_phone = normalize_phone(phone_number)
            if normalized_phone is None:
                raise ValueError(f"Invalid phone number: {phone_number!r}")

        now = int(time.time())
        with self._lock, self._conn:
            if normalized_phone is not None:
                self._conn.execute(
                    """
                    UPDATE users
                    SET phone_number = NULL, updated_at = ?
                    WHERE phone_number = ? AND user_id != ?
                    """,
                    (now, normalized_phone, user_id),
                )

            self._conn.execute(
                """
                INSERT INTO users (
                    user_id, chat_id, phone_number, display_name, account_name,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    chat_id = excluded.chat_id,
                    phone_number = COALESCE(excluded.phone_number, users.phone_number),
                    display_name = COALESCE(excluded.display_name, users.display_name),
                    account_name = COALESCE(excluded.account_name, users.account_name),
                    updated_at = excluded.updated_at
                """,
                (
                    user_id,
                    chat_id,
                    normalized_phone,
                    display_name,
                    account_name,
                    now,
                    now,
                ),
            )
            row = self._conn.execute(
                """
                SELECT user_id, chat_id, phone_number, display_name, account_name,
                       created_at, updated_at
                FROM users
                WHERE user_id = ?
                """,
                (user_id,),
            ).fetchone()

        assert row is not None
        return self._row_to_record(row)

    def get_by_user_id(self, user_id: str) -> Optional[UserRecord]:
        """Fetch a user by Zalo ``user_id``."""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT user_id, chat_id, phone_number, display_name, account_name,
                       created_at, updated_at
                FROM users
                WHERE user_id = ?
                """,
                (user_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def get_by_phone(self, phone_number: str) -> Optional[UserRecord]:
        """Fetch a user by phone number (normalized automatically before lookup)."""
        normalized = normalize_phone(phone_number)
        if normalized is None:
            return None

        with self._lock:
            row = self._conn.execute(
                """
                SELECT user_id, chat_id, phone_number, display_name, account_name,
                       created_at, updated_at
                FROM users
                WHERE phone_number = ?
                """,
                (normalized,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_users(self, *, limit: int = 100, offset: int = 0) -> list[UserRecord]:
        """List stored users ordered by most recently updated."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT user_id, chat_id, phone_number, display_name, account_name,
                       created_at, updated_at
                FROM users
                ORDER BY updated_at DESC, user_id ASC
                LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def close(self) -> None:
        """Close the underlying APSW SQLite connection."""
        with self._lock:
            self._conn.close()
