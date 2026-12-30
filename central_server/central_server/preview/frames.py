"""Binary stream frames of the preview socket.

A frame is one WebSocket binary message: byte 0 is the type, bytes 1-4 the
stream ID (unsigned, big-endian), the rest the payload. Only the relay opens
streams. See PROTOCOL.md, "Dev-server preview".
"""
from __future__ import annotations

import struct
from collections.abc import Iterable, Sequence

OPEN = 0x01
HEAD = 0x02
DATA = 0x03
WINDOW = 0x04
END = 0x05
RESET = 0x06

MAX_DATA = 65536
INITIAL_WINDOW = 262144
MAX_STREAMS_PER_GRANT = 32
# Headers of an ``OPEN`` or a ``HEAD``; the bytes are those of names and values.
MAX_HEADERS = 256
MAX_HEADER_BYTES = 256 * 1024

# Flag byte at the start of each ``DATA`` payload of an upgraded stream.
WS_TEXT = 0x01
WS_LAST = 0x02

RESET_GRANT_CLOSED = "grant_closed"
RESET_CONNECT_FAILED = "connect_failed"
RESET_UPSTREAM_ERROR = "upstream_error"
RESET_FLOW_CONTROL = "flow_control"
RESET_TOO_MANY_STREAMS = "too_many_streams"
RESET_BAD_REQUEST = "bad_request"
RESET_CANCELLED = "cancelled"

_HEADER = struct.Struct(">BI")
_WINDOW = struct.Struct(">I")
FRAME_HEADER_SIZE = _HEADER.size


def encode_frame(frame_type: int, stream_id: int, payload: bytes = b"") -> bytes:
    return _HEADER.pack(frame_type, stream_id) + payload


def decode_frame(data: bytes) -> tuple[int, int, bytes]:
    if len(data) < _HEADER.size:
        raise ValueError("preview frame shorter than its header")
    frame_type, stream_id = _HEADER.unpack_from(data)
    return frame_type, stream_id, data[_HEADER.size:]


def header_bytes(headers: Iterable[Sequence[str]]) -> int:
    return sum(len(name) + len(value) for name, value in headers)


def encode_window(credit: int) -> bytes:
    return _WINDOW.pack(credit)


def decode_window(payload: bytes) -> int:
    if len(payload) != _WINDOW.size:
        raise ValueError("WINDOW payload is not 4 bytes")
    return _WINDOW.unpack(payload)[0]
