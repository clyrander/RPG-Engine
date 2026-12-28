"""Run the server: python -m app"""

from __future__ import annotations

import logging

import uvicorn

from app.config import load_settings
from app.main import create_app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    settings = load_settings()
    # Only the app's own messages, not those of the libraries.
    logging.getLogger("app").setLevel(settings.log_level)
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        # The app reads X-Forwarded-For itself, using RPG_TRUSTED_PROXIES.
        proxy_headers=False,
        server_header=False,
    )


if __name__ == "__main__":
    main()
