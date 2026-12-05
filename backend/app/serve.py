"""Serve the API and built SPA on 127.0.0.1:8103."""

import sys

import uvicorn

from backend.app.api import build_app, ready
from backend.app.store import development_store


def local_server(app) -> uvicorn.Server:
    # Windows Proactor socket resets can skip connection teardown on aborted SSE responses.
    return uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=8103, access_log=False, proxy_headers=False,
        log_level="critical", limit_concurrency=64, timeout_graceful_shutdown=5,
        loop="asyncio:SelectorEventLoop",
    ))


def main() -> int:
    try:
        store = development_store()
        ready(store)
        local_server(build_app(store)).run()
        return 0
    except Exception:
        print("Could not start the local API. Check the migrations, runtime dependencies and port 8103.",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
