"""Checks on every state-changing request before any of its body is parsed."""

import hmac

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_FILE = 5 * 1024 * 1024
UPLOAD_PATH = "/api/invoices"
# the multipart envelope around the file
MAX_UPLOAD_BODY = MAX_FILE + 64 * 1024
# a review carries up to 20,000 characters of dispute text
MAX_JSON_BODY = 256 * 1024
TOO_LARGE = "The file is larger than 5 MB."


class ResponseHeaders:
    """No sniffing of any reply, and no caching of JSON."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def add(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Content-Type-Options"] = "nosniff"
                if headers.get("content-type", "").startswith("application/json"):
                    headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, add if scope["type"] == "http" else send)


class Guard:
    """Bearer token and body size for POSTs. The body is read here, up to its limit."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.token = token.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)

        async def refuse(status: int, detail: str) -> None:
            await JSONResponse({"detail": detail}, status)(scope, receive, send)

        if not self.token:
            await refuse(503, "Changes are switched off: the service has no API_TOKEN set.")
            return
        sent = headers.get("authorization", "").encode("latin-1")
        if not hmac.compare_digest(sent, b"Bearer " + self.token):
            await refuse(401, "Missing or wrong API token.")
            return

        upload = scope["path"] == UPLOAD_PATH
        limit = MAX_UPLOAD_BODY if upload else MAX_JSON_BODY
        too_large = TOO_LARGE if upload else "The request is too large."
        declared = headers.get("content-length", "")
        if declared.isdigit() and int(declared) > limit:
            await refuse(413, too_large)
            return
        body = bytearray()
        more = True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) > limit:
                await refuse(413, too_large)
                return

        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)
