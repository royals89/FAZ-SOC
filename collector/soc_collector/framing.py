"""Syslog-over-TCP framing.

FortiAnalyzer's TCP framing is not stated in the official documentation
(docs/milestone-0/03, item 1), so both RFC 6587 framings are supported and
detected per frame:

* octet-counting:   ``<decimal length> SP <message>``
* non-transparent:  ``<message> LF``

Nothing is ever discarded. A message larger than ``max_message_bytes`` is
emitted in pieces (OVERSIZE_PART ... OVERSIZE_END) so the caller can preserve
it on disk without holding it in memory.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

_OCTET_HEADER = re.compile(rb"([1-9][0-9]{0,8}) ")
_DIGITS_ONLY = re.compile(rb"[0-9]{1,10}\Z")


class FrameKind(Enum):
    MSG = "msg"
    OVERSIZE_PART = "oversize_part"
    OVERSIZE_END = "oversize_end"


@dataclass(frozen=True)
class Frame:
    kind: FrameKind
    data: bytes
    # True when the connection ended before the frame was complete.
    truncated: bool = False


class Framer:
    """Incremental frame decoder for one TCP connection."""

    def __init__(self, mode: str = "auto", max_message_bytes: int = 262_144) -> None:
        if mode not in ("auto", "octet", "lf"):
            raise ValueError(f"unknown framing mode: {mode}")
        self.mode = mode
        self.max = max_message_bytes
        self._buf = bytearray()
        self._octet_remaining: int | None = None  # normal octet frame in progress
        self._oversize_octet_remaining: int | None = None
        self._oversize_lf = False
        self.octet_frames = 0
        self.lf_frames = 0

    @property
    def buffered(self) -> int:
        return len(self._buf)

    def feed(self, data: bytes) -> list[Frame]:
        self._buf += data
        out: list[Frame] = []
        buf = self._buf
        while buf:
            if self._oversize_lf:
                i = buf.find(b"\n")
                if i < 0:
                    out.append(Frame(FrameKind.OVERSIZE_PART, bytes(buf)))
                    buf.clear()
                    break
                out.append(Frame(FrameKind.OVERSIZE_END, bytes(buf[:i])))
                del buf[: i + 1]
                self._oversize_lf = False
                continue

            if self._oversize_octet_remaining is not None:
                take = min(len(buf), self._oversize_octet_remaining)
                self._oversize_octet_remaining -= take
                done = self._oversize_octet_remaining == 0
                kind = FrameKind.OVERSIZE_END if done else FrameKind.OVERSIZE_PART
                out.append(Frame(kind, bytes(buf[:take])))
                del buf[:take]
                if done:
                    self._oversize_octet_remaining = None
                continue

            if self._octet_remaining is not None:
                if len(buf) < self._octet_remaining:
                    break
                n = self._octet_remaining
                out.append(Frame(FrameKind.MSG, bytes(buf[:n])))
                del buf[:n]
                self._octet_remaining = None
                self.octet_frames += 1
                continue

            # --- at a frame boundary ---
            if buf[0] in (0x0A, 0x0D):  # stray CR/LF between frames carries no message
                del buf[:1]
                continue

            if self.mode != "lf":
                m = _OCTET_HEADER.match(buf)
                if m:
                    n = int(m.group(1))
                    del buf[: m.end()]
                    if n > self.max:
                        self._oversize_octet_remaining = n
                    else:
                        self._octet_remaining = n
                    continue
                if _DIGITS_ONLY.match(buf):
                    break  # could still become an octet-count header; wait for more bytes
                if self.mode == "octet":
                    # Protocol violation in forced octet mode: fall back to LF for
                    # this frame rather than lose the bytes.
                    pass

            i = buf.find(b"\n")
            if i < 0:
                if len(buf) > self.max:
                    self._oversize_lf = True
                    out.append(Frame(FrameKind.OVERSIZE_PART, bytes(buf)))
                    buf.clear()
                break
            msg = bytes(buf[:i])
            del buf[: i + 1]
            self.lf_frames += 1
            if len(msg) > self.max:
                out.append(Frame(FrameKind.OVERSIZE_END, msg))
            elif msg:
                out.append(Frame(FrameKind.MSG, msg))
        return out

    def eof(self) -> list[Frame]:
        """Flush whatever is left when the peer closes. Incomplete data is kept, flagged truncated."""
        out: list[Frame] = []
        buf = self._buf
        if self._oversize_lf or self._oversize_octet_remaining is not None:
            out.append(Frame(FrameKind.OVERSIZE_END, bytes(buf), truncated=True))
        elif self._octet_remaining is not None:
            if buf:
                out.append(Frame(FrameKind.MSG, bytes(buf), truncated=True))
        elif buf.strip(b"\r\n"):
            # LF mode: final line without a terminator.
            out.append(Frame(FrameKind.MSG, bytes(buf), truncated=True))
        buf.clear()
        self._oversize_lf = False
        self._oversize_octet_remaining = None
        self._octet_remaining = None
        return out
