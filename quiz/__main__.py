"""Run the quiz: python -m quiz (settings from the environment)."""

import logging
import os

import uvicorn

from .app import create_app


def main():
    # journald adds the time; keep lines short.
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    uvicorn.run(
        create_app(),
        host=os.environ.get("QUIZ_HOST", "127.0.0.1"),
        port=int(os.environ.get("QUIZ_PORT", "8991")),
        proxy_headers=False,      # the app reads X-Real-IP itself, and only from the local proxy
        server_header=False,
        access_log=False,         # nginx keeps the access log
        ws_ping_interval=20,
        ws_ping_timeout=20,
        timeout_graceful_shutdown=5,
    )


if __name__ == "__main__":
    main()
