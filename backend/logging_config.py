"""Request-correlated JSON logging without payloads or exception messages."""

import json
import logging
import os
import traceback
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
from time import perf_counter
from uuid import uuid4

from fastapi.responses import JSONResponse

request_id = ContextVar("request_id", default="-")
logger = logging.getLogger("backend")


class JsonFormatter(logging.Formatter):
    def format(self, record):
        data = {
            "time": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "request_id": request_id.get(),
            "event": record.getMessage(),
            **getattr(record, "fields", {}),
        }
        if record.exc_info and record.exc_info[1]:
            # SDK exception messages can contain request content or credentials.
            data["error_type"] = type(record.exc_info[1]).__name__
            data["frames"] = [
                {"file": frame.filename, "line": frame.lineno, "function": frame.name}
                for frame in traceback.extract_tb(record.exc_info[2])
            ]
        return json.dumps(data, ensure_ascii=True)


def configure_logging():
    if not any(getattr(h, "repopilot", False) for h in logger.handlers):
        handler = logging.StreamHandler()
        handler.repopilot = True
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
    logger.setLevel(getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO))
    logger.propagate = False


@contextmanager
def step(name, **fields):
    started = perf_counter()
    logger.info(name + ".started", extra={"fields": fields})
    try:
        yield
    except BaseException:
        logger.error(name + ".failed", exc_info=True, extra={"fields": {
            **fields, "duration_ms": round((perf_counter() - started) * 1000, 2),
        }})
        raise
    else:
        logger.info(name + ".completed", extra={"fields": {
            **fields, "duration_ms": round((perf_counter() - started) * 1000, 2),
        }})


def traced(name):
    def decorate(function):
        @wraps(function)
        async def wrapped(*args, **kwargs):
            with step(name):
                result = await function(*args, **kwargs)
                if hasattr(result, "content_status"):
                    logger.info("file.result", extra={"fields": {
                        "content_status": result.content_status, "size_bytes": result.size_bytes,
                    }})
                return result
        return wrapped
    return decorate


async def log_request(request, call_next):
    identifier = uuid4().hex
    token = request_id.set(identifier)
    try:
        with step("http.request", method=request.method, path=request.url.path):
            try:
                response = await call_next(request)
            except Exception:
                # One recovery boundary for unexpected bugs. The formatter emits
                # exception type and source locations, never exception payloads.
                logger.error("http.request.failed", exc_info=True)
                response = JSONResponse(
                    status_code=500,
                    content={"detail": "An unexpected error occurred. Use X-Request-ID to trace it."},
                )
            response.headers["X-Request-ID"] = identifier
            route = request.scope.get("route")
            log = logger.warning if response.status_code >= 400 else logger.info
            log("http.response", extra={"fields": {
                "status_code": response.status_code,
                "route": getattr(route, "path", "unmatched"),
            }})
            return response
    finally:
        request_id.reset(token)
