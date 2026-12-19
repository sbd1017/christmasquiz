"""SQLite access, schema migrations and backups."""

import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"

DEFAULT_SETTINGS = {
    "title": "Christmas Quiz",
    "event_enabled": "0",
    "show_question_text": "0",
    "display_final": "0",
    "final_at": "",   # when the final standings started their reveal on the display
    "reveal_at": "",  # when the latest standings started fading in on the display
    "slide": "",      # the question or answer the host has put on the display (quiz/slides.py)
    "clip_at": "",    # when that slide's sound clip was started
    "closed_text": "The quiz is not currently open",
    "team_waiting_text": "Waiting for the host to open the next round",
    "display_waiting_text": "Waiting for the quiz to start",
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def connect(path) -> sqlite3.Connection:
    # Each request gets its own connection, but FastAPI may run its dependencies and the endpoint on
    # different worker threads, so the connection must be usable from whichever thread runs next.
    # It is never shared between requests, so it is never used by two threads at once.
    conn = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


@contextmanager
def transaction(conn):
    """BEGIN IMMEDIATE so a read-then-write (state checks) can't interleave with another writer."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def migrate(path) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
        done = {r["name"] for r in conn.execute("SELECT name FROM schema_migrations")}
        for file in sorted(MIGRATIONS.glob("*.sql")):
            if file.name in done:
                continue
            with transaction(conn):
                for statement in file.read_text().split(";\n"):
                    if statement.strip():
                        conn.execute(statement)
                conn.execute("INSERT INTO schema_migrations VALUES (?, ?)", (file.name, now()))
        with transaction(conn):
            for key, value in DEFAULT_SETTINGS.items():
                conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, value))
    finally:
        conn.close()


def get_settings(conn) -> dict:
    return {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings")}


def set_setting(conn, key, value) -> None:
    conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))


def backup(db_path, backup_dir, reason, keep=60) -> Path:
    """Consistent copy through SQLite's backup API (safe while the app is writing)."""
    backup_dir = Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    reason = re.sub(r"[^a-z0-9-]+", "-", reason.lower()).strip("-")[:40] or "manual"
    target = backup_dir / f"quiz-{stamp}-{reason}.sqlite3"
    src = connect(db_path)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    target.chmod(0o600)
    for old in list_backups(backup_dir)[keep:]:
        old.unlink(missing_ok=True)
    return target


def list_backups(backup_dir) -> list:
    backup_dir = Path(backup_dir)
    if not backup_dir.is_dir():
        return []
    return sorted(backup_dir.glob("quiz-*.sqlite3"), reverse=True)


def restore(db_path, source) -> None:
    """Replace the live database with a backup. Run with the service stopped."""
    check = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError(f"{source} failed SQLite's integrity check")
        check.execute("SELECT 1 FROM schema_migrations").fetchone()
        dst = connect(db_path)
        try:
            check.backup(dst)
        finally:
            dst.close()
    finally:
        check.close()
