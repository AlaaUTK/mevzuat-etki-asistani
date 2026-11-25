"""
Mevzuat Copilot — Kullanıcı Hesapları ve Oturum (Giriş) Yönetimi (app/auth.py).

Ek bağımlılık gerektirmeden Python standart kütüphanesiyle çalışır:
  - Kullanıcılar ve oturumlar `data/app/app.db` SQLite veritabanında tutulur.
  - Şifreler `hashlib.scrypt` (rastgele tuz + yavaş özet fonksiyonu) ile saklanır; düz metin şifre tutulmaz.
  - Giriş başarılı olunca rastgele bir oturum anahtarı üretilir; tarayıcıya yalnızca bu anahtar
    HttpOnly çerez olarak verilir, veritabanında ise anahtarın SHA-256 özeti saklanır.
  - Aynı e-posta için kısa sürede çok sayıda hatalı deneme yapılırsa giriş geçici olarak engellenir.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import hmac
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[1]
APP_DATA_DIR = PROJECT_ROOT / "data" / "app"
DB_PATH = APP_DATA_DIR / "app.db"

SESSION_COOKIE_NAME = "mevzuat_oturum"
SESSION_TTL_HOURS = int(os.getenv("SESSION_TTL_HOURS", "12"))
MIN_PASSWORD_LENGTH = 8

# scrypt parametreleri (OWASP önerisi: N=2^14, r=8, p=1 ≈ 16 MB bellek / deneme)
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**14, 8, 1

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Kaba kuvvet (brute-force) koruması: e-posta başına 5 dakikada en fazla 5 hatalı deneme
_MAX_FAILED_ATTEMPTS = 5
_FAILED_WINDOW_SEC = 300


class AuthError(Exception):
    """Kullanıcıya gösterilebilecek kimlik doğrulama hatası."""


def registration_allowed() -> bool:
    """`.env` içindeki ALLOW_REGISTRATION ayarı (varsayılan: açık) ile kendi kendine kayıt izni."""
    return os.getenv("ALLOW_REGISTRATION", "true").strip().lower() in ("1", "true", "evet", "yes")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_hex, hash_hex = stored.split("$")
        if algo != "scrypt":
            return False
        digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(bytes.fromhex(hash_hex)),
        )
        return hmac.compare_digest(digest.hex(), hash_hex)
    except (ValueError, TypeError):
        return False


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AuthStore:
    """SQLite tabanlı kullanıcı ve oturum deposu (iş parçacığı güvenli)."""

    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._failed_attempts: Dict[str, List[float]] = {}
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    email         TEXT NOT NULL UNIQUE,
                    full_name     TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    role          TEXT NOT NULL DEFAULT 'kullanici',
                    is_active     INTEGER NOT NULL DEFAULT 1,
                    created_at    TEXT NOT NULL,
                    last_login_at TEXT
                );
                CREATE TABLE IF NOT EXISTS auth_sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id);
                """
            )

    @staticmethod
    def _public_user(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "email": row["email"],
            "full_name": row["full_name"],
            "role": row["role"],
            "created_at": row["created_at"],
            "last_login_at": row["last_login_at"],
        }

    # ------------------------------------------------------------------
    # Kullanıcı işlemleri
    # ------------------------------------------------------------------
    def create_user(
        self, email: str, full_name: str, password: str, role: str = "kullanici"
    ) -> Dict[str, Any]:
        clean_email = (email or "").strip().lower()
        clean_name = (full_name or "").strip()
        if not _EMAIL_RE.match(clean_email):
            raise AuthError("Geçerli bir e-posta adresi girin.")
        if len(clean_name) < 2:
            raise AuthError("Ad soyad en az 2 karakter olmalıdır.")
        if len(password or "") < MIN_PASSWORD_LENGTH:
            raise AuthError(f"Şifre en az {MIN_PASSWORD_LENGTH} karakter olmalıdır.")
        if role not in ("kullanici", "yonetici"):
            raise AuthError("Geçersiz kullanıcı rolü.")
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock, self._connect() as conn:
            exists = conn.execute("SELECT 1 FROM users WHERE email = ?", (clean_email,)).fetchone()
            if exists:
                raise AuthError("Bu e-posta adresiyle kayıtlı bir hesap zaten var.")
            cur = conn.execute(
                "INSERT INTO users (email, full_name, password_hash, role, created_at) VALUES (?, ?, ?, ?, ?)",
                (clean_email, clean_name, hash_password(password), role, now),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
        return self._public_user(row)

    def set_password(self, email: str, new_password: str) -> None:
        if len(new_password or "") < MIN_PASSWORD_LENGTH:
            raise AuthError(f"Şifre en az {MIN_PASSWORD_LENGTH} karakter olmalıdır.")
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE users SET password_hash = ? WHERE email = ?",
                (hash_password(new_password), (email or "").strip().lower()),
            )
            if cur.rowcount == 0:
                raise AuthError("Kullanıcı bulunamadı.")
            # Şifre değişince açık oturumların hepsi kapatılır
            conn.execute(
                "DELETE FROM auth_sessions WHERE user_id = (SELECT id FROM users WHERE email = ?)",
                ((email or "").strip().lower(),),
            )

    def list_users(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM users ORDER BY id").fetchall()
        return [self._public_user(r) for r in rows]

    def user_count(self) -> int:
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])

    # ------------------------------------------------------------------
    # Giriş / çıkış ve oturum doğrulama
    # ------------------------------------------------------------------
    def _check_rate_limit(self, email: str) -> None:
        now = time.time()
        attempts = [t for t in self._failed_attempts.get(email, []) if now - t < _FAILED_WINDOW_SEC]
        self._failed_attempts[email] = attempts
        if len(attempts) >= _MAX_FAILED_ATTEMPTS:
            wait_min = max(1, int((_FAILED_WINDOW_SEC - (now - attempts[0])) // 60) + 1)
            raise AuthError(
                f"Çok sayıda hatalı deneme yapıldı. Lütfen yaklaşık {wait_min} dakika sonra tekrar deneyin."
            )

    def authenticate(self, email: str, password: str) -> tuple[Dict[str, Any], str]:
        """E-posta ve şifreyi doğrular; başarılıysa (kullanıcı, oturum_anahtarı) döndürür."""
        clean_email = (email or "").strip().lower()
        self._check_rate_limit(clean_email)
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE email = ?", (clean_email,)).fetchone()
        if not row or not row["is_active"] or not verify_password(password or "", row["password_hash"]):
            self._failed_attempts.setdefault(clean_email, []).append(time.time())
            raise AuthError("E-posta adresi veya şifre hatalı.")
        self._failed_attempts.pop(clean_email, None)

        token = secrets.token_urlsafe(32)
        now = datetime.now()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO auth_sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (
                    _token_digest(token),
                    row["id"],
                    now.isoformat(timespec="seconds"),
                    (now + timedelta(hours=SESSION_TTL_HOURS)).isoformat(timespec="seconds"),
                ),
            )
            conn.execute(
                "UPDATE users SET last_login_at = ? WHERE id = ?",
                (now.isoformat(timespec="seconds"), row["id"]),
            )
            # Süresi dolmuş eski oturum kayıtlarını temizle
            conn.execute("DELETE FROM auth_sessions WHERE expires_at < ?", (now.isoformat(timespec="seconds"),))
            fresh = conn.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone()
        return self._public_user(fresh), token

    def get_user_by_token(self, token: Optional[str]) -> Optional[Dict[str, Any]]:
        if not token:
            return None
        now_iso = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT u.* FROM auth_sessions s JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ? AND s.expires_at > ? AND u.is_active = 1
                """,
                (_token_digest(token), now_iso),
            ).fetchone()
        return self._public_user(row) if row else None

    def logout(self, token: Optional[str]) -> None:
        if not token:
            return
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM auth_sessions WHERE token_hash = ?", (_token_digest(token),))
