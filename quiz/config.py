"""Settings from the environment (see .env.example)."""

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    base_path: str
    public_origin: str
    secret_key: str
    host_password_hash: str
    scorer_password_hash: str
    display_code_hash: str
    cookie_secure: bool
    trusted_proxies: tuple
    backup_keep: int

    @property
    def db_path(self) -> Path:
        return self.data_dir / "quiz.sqlite3"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"


def load_settings(env=None) -> Settings:
    env = os.environ if env is None else env
    base = env.get("QUIZ_BASE_PATH", "/quiz").rstrip("/")
    if base and not base.startswith("/"):
        raise ValueError("QUIZ_BASE_PATH must start with /")
    secret = env.get("QUIZ_SECRET_KEY", "")
    if len(secret) < 32:
        raise ValueError("QUIZ_SECRET_KEY must be at least 32 characters")
    return Settings(
        data_dir=Path(env.get("QUIZ_DATA_DIR", "var")).resolve(),
        base_path=base,
        public_origin=env.get("QUIZ_PUBLIC_ORIGIN", "").rstrip("/"),
        secret_key=secret,
        host_password_hash=env.get("QUIZ_HOST_PASSWORD_HASH", ""),
        scorer_password_hash=env.get("QUIZ_SCORER_PASSWORD_HASH", ""),
        display_code_hash=env.get("QUIZ_DISPLAY_CODE_HASH", ""),
        cookie_secure=env.get("QUIZ_COOKIE_SECURE", "1") == "1",
        trusted_proxies=tuple(p.strip() for p in env.get("QUIZ_TRUSTED_PROXIES", "127.0.0.1,::1").split(",") if p.strip()),
        backup_keep=int(env.get("QUIZ_BACKUP_KEEP", "60")),
    )
