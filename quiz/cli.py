"""Command line for setup and maintenance: python -m quiz.cli --help"""

import argparse
import json
import os
import re
import secrets
import sys
from pathlib import Path

from pydantic import ValidationError

from . import content, db, game
from .config import load_settings
from .security import generate_pin, hash_secret

ROLE_KEYS = {"host": "QUIZ_HOST_PASSWORD_HASH", "scorer": "QUIZ_SCORER_PASSWORD_HASH",
             "display": "QUIZ_DISPLAY_CODE_HASH"}
PIN_FORMAT = re.compile(r"^\d{4,8}$")


def _db_path():
    return Path(os.environ.get("QUIZ_DATA_DIR", "var")).resolve() / "quiz.sqlite3"


def _set_env_value(path, key, value):
    text = Path(path).read_text() if Path(path).exists() else ""
    line = f"{key}={value}"
    text, n = re.subn(rf"^{re.escape(key)}=.*$", lambda m: line, text, flags=re.M)
    if not n:
        text = text.rstrip("\n") + ("\n" if text else "") + line + "\n"
    tmp = Path(str(path) + ".new")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    st = Path(path).stat() if Path(path).exists() else None
    if st:
        os.chown(tmp, st.st_uid, st.st_gid)
    os.replace(tmp, path)


def cmd_init_secrets(args):
    """Fill in the secret key and any missing credentials in an env file; print new credentials once."""
    env = {}
    if Path(args.env).exists():
        for line in Path(args.env).read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    if len(env.get("QUIZ_SECRET_KEY", "")) < 32 or env["QUIZ_SECRET_KEY"].startswith("change-me"):
        _set_env_value(args.env, "QUIZ_SECRET_KEY", secrets.token_urlsafe(48))
        print("QUIZ_SECRET_KEY: generated")
    for role, key in ROLE_KEYS.items():
        if not env.get(key, "").startswith("scrypt:"):
            pin = generate_pin()
            _set_env_value(args.env, key, hash_secret(pin))
            print(f"{role}: {pin}")


def cmd_set_password(args):
    pin = args.pin or generate_pin()
    if not PIN_FORMAT.match(pin):
        print("A PIN is 4 to 8 digits.", file=sys.stderr)
        return 1
    _set_env_value(args.env, ROLE_KEYS[args.role], hash_secret(pin))
    print(f"{args.role}: {pin}")
    print("Restart the service for this to take effect (existing sign-ins stay valid until they expire).")


def cmd_import(args):
    data = json.loads(Path(args.file).read_text())
    try:
        cfg = content.QuizConfig.model_validate(data)
    except ValidationError as exc:
        print("Not imported:", *content.validation_errors(exc), sep="\n  ", file=sys.stderr)
        return 1
    path = _db_path()
    db.migrate(path)
    if path.exists():
        print("backup:", db.backup(path, path.parent / "backups", "before-import").name)
    conn = db.connect(path)
    try:
        with db.transaction(conn):
            pins = content.import_config(conn, cfg, clear_results=args.clear)
            game.audit(conn, "admin command", "import quiz", detail=cfg.title)
    except content.QuizError as exc:
        print("Not imported:", exc, file=sys.stderr)
        return 1
    finally:
        conn.close()
    print(f"Imported '{cfg.title}': {len(cfg.rounds)} rounds.")
    for slug, info in pins.items():
        print(f"  {info['name']} ({slug}): PIN {info['pin']}")
    return 0


def cmd_validate(args):
    try:
        cfg = content.QuizConfig.model_validate(json.loads(Path(args.file).read_text()))
    except ValidationError as exc:
        print("Not valid:", *content.validation_errors(exc), sep="\n  ", file=sys.stderr)
        return 1
    print(json.dumps(content.summarise(cfg), indent=2))
    return 0


def cmd_set_pin(args):
    conn = db.connect(_db_path())
    try:
        with db.transaction(conn):
            team = conn.execute("SELECT id, name FROM teams WHERE slug = ?", (args.slug,)).fetchone()
            if team is None:
                print("No team with that slug", file=sys.stderr)
                return 1
            pin = content.set_team_pin(conn, team["id"], args.pin)
            game.audit(conn, "admin command", "change team PIN", team_id=team["id"])
    finally:
        conn.close()
    print(f"{team['name']}: PIN {pin}")
    return 0


def cmd_backup(args):
    path = _db_path()
    keep = int(os.environ.get("QUIZ_BACKUP_KEEP", "60"))
    print(db.backup(path, path.parent / "backups", args.reason, keep))


def cmd_list_backups(args):
    for p in db.list_backups(_db_path().parent / "backups"):
        print(p)


def cmd_restore(args):
    path = _db_path()
    if path.exists():
        print("current database saved as", db.backup(path, path.parent / "backups", "before-restore").name)
    db.restore(path, args.file)
    db.migrate(path)
    print("restored", args.file)


def cmd_schema(args):
    schema = content.QuizConfig.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    print(json.dumps(schema, indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="christmasquiz-admin")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-secrets", help="generate the secret key and any missing credentials in an env file")
    p.add_argument("--env", required=True)
    p.set_defaults(func=cmd_init_secrets)

    p = sub.add_parser("set-password", help="set (or generate) the host, scorer or display PIN")
    p.add_argument("role", choices=list(ROLE_KEYS))
    p.add_argument("--pin", help="4 to 8 digits; leave out to generate 6")
    p.add_argument("--env", required=True)
    p.set_defaults(func=cmd_set_password)

    p = sub.add_parser("validate", help="check a quiz JSON file without importing it")
    p.add_argument("file")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("import", help="import a quiz JSON file (replaces rounds and questions)")
    p.add_argument("file")
    p.add_argument("--clear", action="store_true", help="also clear existing answers and scores")
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("set-pin", help="set or generate a team's PIN")
    p.add_argument("slug")
    p.add_argument("pin", nargs="?")
    p.set_defaults(func=cmd_set_pin)

    p = sub.add_parser("backup", help="write a database backup now")
    p.add_argument("reason", nargs="?", default="manual")
    p.set_defaults(func=cmd_backup)

    sub.add_parser("list-backups", help="list backups, newest first").set_defaults(func=cmd_list_backups)

    p = sub.add_parser("restore", help="replace the database with a backup (stop the service first)")
    p.add_argument("file")
    p.set_defaults(func=cmd_restore)

    sub.add_parser("schema", help="print the JSON schema of the quiz file").set_defaults(func=cmd_schema)

    args = parser.parse_args(argv)
    return args.func(args) or 0


if __name__ == "__main__":
    sys.exit(main())
