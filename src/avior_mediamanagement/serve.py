"""Container entry point: build the app, explain a broken deployment, serve it.

`uvicorn ... --factory` turns every start problem into a traceback. The two that
actually happen on a fresh deployment - a missing configuration file and a
misconfigured single sign-on - deserve one readable line instead.
"""

from __future__ import annotations

import sys

import uvicorn

from .app import create_app
from .config import ConfigError
from .oidc import OidcError


def main() -> int:
    try:
        app = create_app()
    except ConfigError as exc:
        print(f"[config] {exc}", file=sys.stderr, flush=True)
        return 2
    except OidcError as exc:
        print(f"[auth] {exc}", file=sys.stderr, flush=True)
        return 2
    uvicorn.run(app, host="0.0.0.0", port=8080, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
