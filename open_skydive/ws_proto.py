"""Minimal stdlib RFC 6455 WebSocket frame and handshake helpers (zero external deps)."""

from __future__ import annotations

import base64
import hashlib
import socket
import struct

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

OPCODE_TEXT = 0x1
OPCODE_CLOSE = 0x8
OPCODE_PING = 0x9
OPCODE_PONG = 0xA


def compute_accept_key(sec_ws_key: str) -> str:
    """Compute the RFC 6455 Sec-WebSocket-Accept header value."""
    digest = hashlib.sha1(((sec_ws_key or "").strip() + _WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def _encode_frame(opcode: int, payload: bytes, mask: bytes | None = None) -> bytes:
    header = bytearray()
    header.append(0x80 | (opcode & 0x0F))
    length = len(payload)
    mask_bit = 0x80 if mask is not None else 0x00
    if length < 126:
        header.append(mask_bit | length)
    elif length < 65536:
        header.append(mask_bit | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack("!Q", length))
    if mask is not None:
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return bytes(header) + masked
    return bytes(header) + payload


def encode_text_frame(text: str, mask: bytes | None = None) -> bytes:
    """Encode a UTF-8 text WebSocket frame (optionally masked for tests/clients)."""
    return _encode_frame(OPCODE_TEXT, text.encode("utf-8"), mask=mask)


def encode_pong_frame(payload: bytes = b"") -> bytes:
    """Encode an unmasked server Pong frame."""
    return _encode_frame(OPCODE_PONG, payload[:125])


def _recv_exact(sock: socket.socket, n: int) -> bytes | None:
    if n <= 0:
        return b""
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def read_frame(sock: socket.socket, max_payload: int = 1_048_576) -> tuple[int, bytes] | None:
    """Read a single WebSocket frame from sock; returns (opcode, payload) or None on EOF/timeout error."""
    head = _recv_exact(sock, 2)
    if head is None:
        return None
    b0, b1 = head[0], head[1]
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    length = b1 & 0x7F
    if length == 126:
        ext = _recv_exact(sock, 2)
        if ext is None:
            return None
        (length,) = struct.unpack("!H", ext)
    elif length == 127:
        ext = _recv_exact(sock, 8)
        if ext is None:
            return None
        (length,) = struct.unpack("!Q", ext)
    if length > max_payload:
        return None
    mask_key = _recv_exact(sock, 4) if masked else None
    if masked and mask_key is None:
        return None
    payload = _recv_exact(sock, length)
    if payload is None:
        return None
    if masked and mask_key is not None:
        payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    return opcode, payload
