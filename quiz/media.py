"""Pictures and sound clips for the display: checked by content, stored outside the code and the database."""

import hashlib
import os
import re
from pathlib import Path

from . import db
from .errors import NotFound, QuizError

KINDS = ("image", "audio")
MAX_SIZE = {"image": 10_000_000, "audio": 20_000_000}
NAME_RE = r"^[0-9a-f]{32}\.(png|jpg|webp|gif|mp3|m4a|ogg|wav)$"
TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "gif": "image/gif",
         "mp3": "audio/mpeg", "m4a": "audio/mp4", "ogg": "audio/ogg", "wav": "audio/wav"}


def sniff(data: bytes) -> tuple:
    """(kind, extension) from the file's first bytes; its name and claimed type are never trusted."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image", "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image", "jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image", "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image", "webp"
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio", "wav"
    if data.startswith(b"OggS"):
        return "audio", "ogg"
    if data[4:8] == b"ftyp" and data[8:12] in (b"M4A ", b"M4B ", b"mp41", b"mp42", b"isom", b"iso2", b"dash"):
        return "audio", "m4a"
    if data.startswith(b"ID3") or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xE6 == 0xE2):
        return "audio", "mp3"
    return None, None


def store(conn, folder: Path, kind: str, data: bytes, original="") -> str:
    """Save the file under a name made from its content, so the same file is only kept once."""
    if kind not in KINDS:
        raise NotFound("Not found")
    if len(data) > MAX_SIZE[kind]:
        raise QuizError(f"That file is too large: the limit is {MAX_SIZE[kind] // 1_000_000} MB")
    found, ext = sniff(data)
    if found != kind:
        raise QuizError("Choose a JPEG, PNG, WebP or GIF picture" if kind == "image"
                        else "Choose an MP3, M4A, OGG or WAV sound file")
    name = f"{hashlib.sha256(data).hexdigest()[:32]}.{ext}"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / name
    if not target.is_file():
        part = folder / f".{name}.{os.getpid()}.part"
        part.write_bytes(data)
        os.replace(part, target)
    original = re.sub(r"[\x00-\x1f\x7f]", "", original)[:120]
    conn.execute("INSERT INTO media (name, kind, size, original, uploaded_at) VALUES (?, ?, ?, ?, ?) "
                 "ON CONFLICT(name) DO UPDATE SET original = excluded.original",
                 (name, kind, len(data), original, db.now()))
    return name


def known(conn, name, kind) -> bool:
    return bool(name) and conn.execute("SELECT 1 FROM media WHERE name = ? AND kind = ?", (name, kind)).fetchone() is not None


def attach(conn, question_id, kind, name):
    """Put a stored file on a question, or take it off with None. Allowed at any time: it changes no scoring."""
    if kind not in KINDS:
        raise NotFound("Not found")
    if conn.execute(f"UPDATE questions SET {kind} = ? WHERE id = ?", (name, question_id)).rowcount == 0:
        raise NotFound("No such question")


def originals(conn) -> dict:
    return {r["name"]: r["original"] for r in conn.execute("SELECT name, original FROM media")}
