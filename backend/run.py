"""Local backend launcher with Psycopg-compatible Windows asyncio setup."""

import asyncio
import sys

from backend.config import configure_asyncio_runtime


def main() -> None:
    configure_asyncio_runtime()
    import uvicorn

    config = uvicorn.Config("backend.main:app", host="127.0.0.1", port=8000)
    server = uvicorn.Server(config)
    if sys.platform == "win32":
        # Uvicorn deliberately chooses Proactor on Windows. Psycopg async
        # requires Selector, so create Uvicorn's owning loop explicitly.
        try:
            with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                runner.run(server.serve())
        except KeyboardInterrupt:
            pass
        return
    server.run()


if __name__ == "__main__":
    main()
