"""Container entry point: build the app, explain a broken deployment, serve it.

`uvicorn ... --factory` turns every start problem into a traceback. The two that
actually happen on a fresh deployment - a missing configuration file and a
misconfigured single sign-on - deserve one readable line instead.
"""

from __future__ import annotations

import logging
import re
import sys
from datetime import datetime

import uvicorn

from .app import _LOG_DATEFORMAT, _LOG_FORMAT, create_app
from .config import ConfigError
from .oidc import OidcError


class StreamLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if "/api/library/stream/" in message:
            record.msg = re.sub(r"(/api/library/stream/)[^\s?]+", r"\1[redacted]", message)
            record.args = ()
        return True


# Every container log line starts with a timestamp. Uvicorn applies this
# config when the server starts, after the import-time formatter tweak in
# app.py, so the format has to be handed to uvicorn.run itself to stick.
LOG_CONFIG = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"stream": {"()": StreamLogFilter}},
    "formatters": {
        "default": {"format": _LOG_FORMAT, "datefmt": _LOG_DATEFORMAT},
        "access": {"format": _LOG_FORMAT, "datefmt": _LOG_DATEFORMAT},
    },
    "handlers": {
        "default": {
            "level": "INFO",
            "class": "logging.StreamHandler",
            "filters": ["stream"],
            "formatter": "default",
        },
        "access": {
            "level": "INFO",
            "class": "logging.StreamHandler",
            "filters": ["stream"],
            "formatter": "access",
        },
    },
    "loggers": {
        "": {"handlers": ["default"], "level": "INFO"},
        "uvicorn": {"handlers": ["default"], "level": "INFO", "propagate": False},
        "uvicorn.error": {
            "handlers": ["default"],
            "level": "INFO",
            "propagate": False,
        },
        "uvicorn.access": {
            "handlers": ["access"],
            "level": "INFO",
            "propagate": False,
        },
    },
}


def _stamped(message: str) -> str:
    return f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}"


def main() -> int:
    try:
        app = create_app()
    except ConfigError as exc:
        print(_stamped(f"[config] {exc}"), file=sys.stderr, flush=True)
        return 2
    except OidcError as exc:
        print(_stamped(f"[auth] {exc}"), file=sys.stderr, flush=True)
        return 2
    uvicorn.run(app, host="0.0.0.0", port=8080, log_level="info", log_config=LOG_CONFIG,
                timeout_graceful_shutdown=10)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
