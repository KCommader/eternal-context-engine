"""Keeps web pages out of the local API.

The engine listens on 127.0.0.1, but a browser on the same machine is also "local": without
this, any page open in it could search the vault and read the answer. Two checks:

  * Origin: browsers always send it on such requests. Only pages served from this machine pass.
  * Host: must be a local name, so a website cannot point its own domain at 127.0.0.1.

Programs (AI clients, curl, scripts) send no Origin and are not affected.
More names:  OMNI_ALLOWED_ORIGINS=https://my.page   OMNI_ALLOWED_HOSTS=nas.local
"""
from __future__ import annotations

import os
from urllib.parse import urlsplit

LOCAL = {"localhost", "127.0.0.1", "::1"}


def is_local(host: str) -> bool:
    return host.strip("[]").lower() in LOCAL


def _listed(name: str) -> set[str]:
    return {item.strip().rstrip("/").lower() for item in os.getenv(name, "").split(",") if item.strip()}


def allowed_origin(origin: str) -> bool:
    try:
        parts = urlsplit(origin)
        local = parts.scheme in {"http", "https"} and is_local(parts.hostname or "")
    except ValueError:
        return False
    return local or origin.rstrip("/").lower() in _listed("OMNI_ALLOWED_ORIGINS")


def allowed_host(host: str) -> bool:
    try:
        name = urlsplit(f"//{host}").hostname or ""
    except ValueError:
        return False
    return is_local(name) or name.lower() in _listed("OMNI_ALLOWED_HOSTS")


class LocalGuard:
    """ASGI middleware. `check_host` is off when the server is meant for the network, where
    the access key does that job."""

    def __init__(self, app, check_host: bool = True):
        self.app, self.check_host = app, check_host

    async def __call__(self, scope, receive, send):
        if scope["type"] not in {"http", "websocket"}:
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        origin = headers.get("origin")
        problem = None
        # On the network the key is the protection, and the engine's own page has the engine's address.
        own_page = not self.check_host and (origin or "").partition("://")[2].lower() == headers.get("host", "-").lower()
        if origin is not None and not own_page and not allowed_origin(origin):
            problem = "web pages from other sites cannot use this API"
        elif self.check_host and not allowed_host(headers.get("host", "")):
            problem = "unknown host name (see OMNI_ALLOWED_HOSTS)"
        if problem is None:
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        body = ('{"detail": "%s"}' % problem).encode()
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
