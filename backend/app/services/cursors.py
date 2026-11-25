"""Opaque q1 cursors for this local API process, not snapshot identifiers."""

import base64
import hmac
import secrets
from datetime import datetime

from backend.app.schemas.query import MAX_ID, Search, wall_time

_MAC_BYTES = 32  # SHA-256
_KEY = secrets.token_bytes(_MAC_BYTES)


class InvalidCursor(ValueError):
    pass


def signature(payload: bytes, query: Search) -> bytes:
    scope = query.model_dump_json(exclude={"cursor"}).encode()
    return hmac.digest(_KEY, b"q1:v1\0" + scope + b"\0" + payload, "sha256")


def encode(created: datetime, request_id: int, query: Search) -> str:
    payload = f"{created.isoformat()}|{request_id}".encode("ascii")
    return base64.urlsafe_b64encode(signature(payload, query) + payload).decode("ascii")


def decode(query: Search) -> tuple[datetime | None, int | None]:
    if query.cursor is None:
        return None, None
    try:
        raw = base64.b64decode(query.cursor, altchars=b"-_", validate=True)
        mac, payload = raw[:_MAC_BYTES], raw[_MAC_BYTES:]
        if not hmac.compare_digest(mac, signature(payload, query)):
            raise ValueError
        timestamp, pk = payload.decode("ascii").split("|")
        created, request_id = wall_time(timestamp), int(pk)
        if not query.start <= created < query.end or not 1 <= request_id <= MAX_ID:
            raise ValueError
        if query.cursor != encode(created, request_id, query):
            raise ValueError
        return created, request_id
    except ValueError:
        raise InvalidCursor from None
