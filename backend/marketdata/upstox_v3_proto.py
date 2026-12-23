"""Pure-Python wire-level protobuf codec for Upstox Market Data Feed v3.

Implements the official ``MarketDataFeedV3.proto`` schema without requiring ``protoc``:
- ``FeedResponse``: ``type=1, feeds=2 (map<string, Feed>), currentTs=3``
- ``Feed``: ``ltpc=1, fullFeed=2, requestMode=4``
- ``LTPC``: ``ltp=1 (double), ltt=2 (int64 ms), ltq=3 (int64), cp=4 (double), ctsVwap=5 (double)``
- ``FullFeed``: ``marketFF=1, indexFF=2, vtt=4 (int64)``
- ``MarketFullFeed``: ``ltpc=1, marketOHLC=4, atp=5 (double)``
- ``IndexFullFeed``: ``ltpc=1, marketOHLC=2``
- ``MarketOHLC``: ``ohlc=1 (repeated OHLC)``
- ``OHLC``: ``interval=1 (str), open=2, high=3, low=4, close=5, vol=6, ts=7``
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


class ProtobufDecodeError(ValueError):
    """Raised when binary WebSocket payload cannot be parsed as FeedResponse."""


@dataclass(slots=True, frozen=True)
class DecodedOHLC:
    interval: str
    open: float
    high: float
    low: float
    close: float
    volume: int
    timestamp: datetime | None


@dataclass(slots=True, frozen=True)
class DecodedDepthLevel:
    bid_qty: int
    bid_price: float
    ask_qty: int
    ask_price: float


@dataclass(slots=True, frozen=True)
class DecodedFeedTick:
    instrument_token: str
    last_price: float
    last_traded_qty: int
    close_price: float
    volume_traded_today: int
    atp: float
    timestamp: datetime
    ohlc: tuple[DecodedOHLC, ...] = ()
    depth: tuple[DecodedDepthLevel, ...] = ()

    @property
    def best_bid_price(self) -> float:
        return self.depth[0].bid_price if self.depth else 0.0

    @property
    def best_ask_price(self) -> float:
        return self.depth[0].ask_price if self.depth else 0.0

    @property
    def best_bid_qty(self) -> int:
        return self.depth[0].bid_qty if self.depth else 0

    @property
    def best_ask_qty(self) -> int:
        return self.depth[0].ask_qty if self.depth else 0

    def to_raw_dict(self) -> dict[str, Any]:
        return {
            "instrument_token": self.instrument_token,
            "last_price": self.last_price,
            "ltq": self.last_traded_qty,
            "close_price": self.close_price,
            "volume": self.volume_traded_today or self.last_traded_qty,
            "volume_traded_today": self.volume_traded_today,
            "atp": self.atp,
            "timestamp": self.timestamp,
            "exchange_timestamp": self.timestamp,
            "bid_price": self.best_bid_price,
            "ask_price": self.best_ask_price,
            "bid_qty": self.best_bid_qty,
            "ask_qty": self.best_ask_qty,
            "depth": [
                {
                    "bid_qty": lvl.bid_qty,
                    "bid_price": lvl.bid_price,
                    "ask_qty": lvl.ask_qty,
                    "ask_price": lvl.ask_price,
                }
                for lvl in self.depth
            ],
            "ohlc": [
                {
                    "interval": bar.interval,
                    "open": bar.open,
                    "high": bar.high,
                    "low": bar.low,
                    "close": bar.close,
                    "volume": bar.volume,
                    "timestamp": bar.timestamp,
                }
                for bar in self.ohlc
            ],
        }


@dataclass(slots=True, frozen=True)
class DecodedFeedResponse:
    feed_type: int
    current_ts: datetime | None
    ticks: list[DecodedFeedTick] = field(default_factory=list)


# -- Wire primitives ---------------------------------------------------
def _read_varint(buf: memoryview, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
        if shift > 70:
            raise ProtobufDecodeError("Varint overflow in protobuf payload")
    raise ProtobufDecodeError("Truncated varint in protobuf payload")


def _read_double(buf: memoryview, pos: int) -> tuple[float, int]:
    if pos + 8 > len(buf):
        raise ProtobufDecodeError("Truncated 64-bit double in protobuf payload")
    val = struct.unpack_from("<d", buf, pos)[0]
    return float(val), pos + 8


def _read_bytes(buf: memoryview, pos: int) -> tuple[memoryview, int]:
    length, pos = _read_varint(buf, pos)
    if length < 0 or pos + length > len(buf):
        raise ProtobufDecodeError("Truncated length-delimited field in protobuf payload")
    return buf[pos : pos + length], pos + length


def _skip_field(buf: memoryview, pos: int, wire_type: int) -> int:
    if wire_type == 0:
        _, pos = _read_varint(buf, pos)
        return pos
    if wire_type == 1:
        if pos + 8 > len(buf):
            raise ProtobufDecodeError("Truncated 64-bit field while skipping")
        return pos + 8
    if wire_type == 2:
        _, pos = _read_bytes(buf, pos)
        return pos
    if wire_type == 5:
        if pos + 4 > len(buf):
            raise ProtobufDecodeError("Truncated 32-bit field while skipping")
        return pos + 4
    raise ProtobufDecodeError(f"Unsupported protobuf wire type: {wire_type}")


def _ms_to_utc(ms: int) -> datetime | None:
    if ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=UTC)


def _decode_ltpc(buf: memoryview) -> tuple[float, int, int, float]:
    ltp = 0.0
    ltt_ms = 0
    ltq = 0
    cp = 0.0
    pos = 0
    while pos < len(buf):
        tag, pos = _read_varint(buf, pos)
        fno, wtype = tag >> 3, tag & 0x07
        if fno == 1 and wtype == 1:
            ltp, pos = _read_double(buf, pos)
        elif fno == 2 and wtype == 0:
            ltt_ms, pos = _read_varint(buf, pos)
        elif fno == 3 and wtype == 0:
            ltq, pos = _read_varint(buf, pos)
        elif fno == 4 and wtype == 1:
            cp, pos = _read_double(buf, pos)
        else:
            pos = _skip_field(buf, pos, wtype)
    return ltp, ltt_ms, ltq, cp


def _decode_ohlc(buf: memoryview) -> DecodedOHLC:
    interval = ""
    op = hi = lo = cl = 0.0
    vol = ts_ms = 0
    pos = 0
    while pos < len(buf):
        tag, pos = _read_varint(buf, pos)
        fno, wtype = tag >> 3, tag & 0x07
        if fno == 1 and wtype == 2:
            raw, pos = _read_bytes(buf, pos)
            interval = bytes(raw).decode("utf-8", errors="replace")
        elif fno == 2 and wtype == 1:
            op, pos = _read_double(buf, pos)
        elif fno == 3 and wtype == 1:
            hi, pos = _read_double(buf, pos)
        elif fno == 4 and wtype == 1:
            lo, pos = _read_double(buf, pos)
        elif fno == 5 and wtype == 1:
            cl, pos = _read_double(buf, pos)
        elif fno == 6 and wtype == 0:
            vol, pos = _read_varint(buf, pos)
        elif fno == 7 and wtype == 0:
            ts_ms, pos = _read_varint(buf, pos)
        else:
            pos = _skip_field(buf, pos, wtype)
    return DecodedOHLC(
        interval=interval,
        open=op,
        high=hi,
        low=lo,
        close=cl,
        volume=vol,
        timestamp=_ms_to_utc(ts_ms),
    )


def _decode_market_ohlc(buf: memoryview) -> list[DecodedOHLC]:
    bars: list[DecodedOHLC] = []
    pos = 0
    while pos < len(buf):
        tag, pos = _read_varint(buf, pos)
        fno, wtype = tag >> 3, tag & 0x07
        if fno == 1 and wtype == 2:
            raw, pos = _read_bytes(buf, pos)
            bars.append(_decode_ohlc(raw))
        else:
            pos = _skip_field(buf, pos, wtype)
    return bars


def _decode_depth_quote(buf: memoryview) -> DecodedDepthLevel:
    bid_qty = ask_qty = 0
    bid_price = ask_price = 0.0
    pos = 0
    while pos < len(buf):
        tag, pos = _read_varint(buf, pos)
        fno, wtype = tag >> 3, tag & 0x07
        if fno == 1 and wtype == 0:
            bid_qty, pos = _read_varint(buf, pos)
        elif fno == 2 and wtype == 1:
            bid_price, pos = _read_double(buf, pos)
        elif fno == 3 and wtype == 0:
            ask_qty, pos = _read_varint(buf, pos)
        elif fno == 4 and wtype == 1:
            ask_price, pos = _read_double(buf, pos)
        else:
            pos = _skip_field(buf, pos, wtype)
    return DecodedDepthLevel(
        bid_qty=bid_qty,
        bid_price=bid_price,
        ask_qty=ask_qty,
        ask_price=ask_price,
    )


def _decode_market_level(buf: memoryview) -> list[DecodedDepthLevel]:
    levels: list[DecodedDepthLevel] = []
    pos = 0
    while pos < len(buf):
        tag, pos = _read_varint(buf, pos)
        fno, wtype = tag >> 3, tag & 0x07
        if fno == 1 and wtype == 2:
            raw, pos = _read_bytes(buf, pos)
            levels.append(_decode_depth_quote(raw))
        else:
            pos = _skip_field(buf, pos, wtype)
    return levels


def _decode_market_or_index_ff(
    buf: memoryview, *, is_index: bool
) -> tuple[tuple[float, int, int, float], list[DecodedOHLC], float, list[DecodedDepthLevel]]:
    ltpc = (0.0, 0, 0, 0.0)
    ohlc: list[DecodedOHLC] = []
    depth: list[DecodedDepthLevel] = []
    atp = 0.0
    pos = 0
    while pos < len(buf):
        tag, pos = _read_varint(buf, pos)
        fno, wtype = tag >> 3, tag & 0x07
        if fno == 1 and wtype == 2:
            raw, pos = _read_bytes(buf, pos)
            ltpc = _decode_ltpc(raw)
        elif not is_index and fno == 2 and wtype == 2:
            raw, pos = _read_bytes(buf, pos)
            depth = _decode_market_level(raw)
        elif (not is_index and fno == 4 and wtype == 2) or (is_index and fno == 2 and wtype == 2):
            raw, pos = _read_bytes(buf, pos)
            ohlc = _decode_market_ohlc(raw)
        elif not is_index and fno == 5 and wtype == 1:
            atp, pos = _read_double(buf, pos)
        else:
            pos = _skip_field(buf, pos, wtype)
    return ltpc, ohlc, atp, depth


def _decode_full_feed(
    buf: memoryview,
) -> tuple[tuple[float, int, int, float], list[DecodedOHLC], float, int, list[DecodedDepthLevel]]:
    ltpc = (0.0, 0, 0, 0.0)
    ohlc: list[DecodedOHLC] = []
    depth: list[DecodedDepthLevel] = []
    atp = 0.0
    vtt = 0
    pos = 0
    while pos < len(buf):
        tag, pos = _read_varint(buf, pos)
        fno, wtype = tag >> 3, tag & 0x07
        if fno == 1 and wtype == 2:
            raw, pos = _read_bytes(buf, pos)
            ltpc, ohlc, atp, depth = _decode_market_or_index_ff(raw, is_index=False)
        elif fno == 2 and wtype == 2:
            raw, pos = _read_bytes(buf, pos)
            ltpc, ohlc, atp, depth = _decode_market_or_index_ff(raw, is_index=True)
        elif fno == 4 and wtype == 0:
            vtt, pos = _read_varint(buf, pos)
        else:
            pos = _skip_field(buf, pos, wtype)
    return ltpc, ohlc, atp, vtt, depth


def _decode_feed(
    buf: memoryview,
) -> tuple[tuple[float, int, int, float], list[DecodedOHLC], float, int, list[DecodedDepthLevel]]:
    ltpc = (0.0, 0, 0, 0.0)
    ohlc: list[DecodedOHLC] = []
    depth: list[DecodedDepthLevel] = []
    atp = 0.0
    vtt = 0
    pos = 0
    while pos < len(buf):
        tag, pos = _read_varint(buf, pos)
        fno, wtype = tag >> 3, tag & 0x07
        if fno == 1 and wtype == 2:
            raw, pos = _read_bytes(buf, pos)
            ltpc = _decode_ltpc(raw)
        elif fno == 2 and wtype == 2:
            raw, pos = _read_bytes(buf, pos)
            ltpc, ohlc, atp, vtt, depth = _decode_full_feed(raw)
        else:
            pos = _skip_field(buf, pos, wtype)
    return ltpc, ohlc, atp, vtt, depth


def _decode_feed_entry(
    buf: memoryview, *, fallback_ts: datetime
) -> DecodedFeedTick | None:
    key = ""
    feed_data: (
        tuple[
            tuple[float, int, int, float],
            list[DecodedOHLC],
            float,
            int,
            list[DecodedDepthLevel],
        ]
        | None
    ) = None
    pos = 0
    while pos < len(buf):
        tag, pos = _read_varint(buf, pos)
        fno, wtype = tag >> 3, tag & 0x07
        if fno == 1 and wtype == 2:
            raw, pos = _read_bytes(buf, pos)
            key = bytes(raw).decode("utf-8", errors="replace")
        elif fno == 2 and wtype == 2:
            raw, pos = _read_bytes(buf, pos)
            feed_data = _decode_feed(raw)
        else:
            pos = _skip_field(buf, pos, wtype)

    if not key or feed_data is None:
        return None
    (ltp, ltt_ms, ltq, cp), ohlc, atp, vtt, depth = feed_data
    ts = _ms_to_utc(ltt_ms) or fallback_ts
    return DecodedFeedTick(
        instrument_token=key,
        last_price=ltp,
        last_traded_qty=ltq,
        close_price=cp,
        volume_traded_today=vtt,
        atp=atp,
        timestamp=ts,
        ohlc=tuple(ohlc),
        depth=tuple(depth),
    )


def decode_feed_response(payload: bytes) -> DecodedFeedResponse:
    """Decode binary Upstox v3 protobuf ``FeedResponse`` bytes."""
    if not payload:
        raise ProtobufDecodeError("Empty binary feed payload")
    buf = memoryview(payload)
    feed_type = 0
    current_ts_ms = 0
    raw_entries: list[memoryview] = []
    pos = 0
    while pos < len(buf):
        tag, pos = _read_varint(buf, pos)
        fno, wtype = tag >> 3, tag & 0x07
        if fno == 1 and wtype == 0:
            feed_type, pos = _read_varint(buf, pos)
        elif fno == 2 and wtype == 2:
            entry_buf, pos = _read_bytes(buf, pos)
            raw_entries.append(entry_buf)
        elif fno == 3 and wtype == 0:
            current_ts_ms, pos = _read_varint(buf, pos)
        else:
            pos = _skip_field(buf, pos, wtype)

    resp_ts = _ms_to_utc(current_ts_ms)
    fallback_ts = resp_ts or datetime.now(UTC)
    ticks: list[DecodedFeedTick] = []
    for entry_buf in raw_entries:
        tick = _decode_feed_entry(entry_buf, fallback_ts=fallback_ts)
        if tick is not None:
            ticks.append(tick)

    return DecodedFeedResponse(feed_type=feed_type, current_ts=resp_ts, ticks=ticks)


# -- Wire encoder (used in tests & local protobuf feed replay) ---------
def _encode_varint(val: int) -> bytes:
    if val < 0:
        val &= (1 << 64) - 1
    out = bytearray()
    while True:
        byte = val & 0x7F
        val >>= 7
        if val:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def _tag(fno: int, wire_type: int) -> bytes:
    return _encode_varint((fno << 3) | wire_type)


def _ld(fno: int, data: bytes) -> bytes:
    return _tag(fno, 2) + _encode_varint(len(data)) + data


def _dbl(fno: int, value: float) -> bytes:
    return _tag(fno, 1) + struct.pack("<d", float(value))


def encode_feed_response(
    ticks: list[DecodedFeedTick],
    *,
    feed_type: int = 1,
    current_ts: datetime | None = None,
) -> bytes:
    """Serialize ``DecodedFeedTick`` list into authentic Upstox v3 protobuf bytes."""
    chunks: list[bytes] = []
    if feed_type:
        chunks.append(_tag(1, 0) + _encode_varint(feed_type))

    for tick in ticks:
        ltt_ms = int(tick.timestamp.timestamp() * 1000)
        ltpc_bytes = (
            _dbl(1, tick.last_price)
            + (_tag(2, 0) + _encode_varint(ltt_ms) if ltt_ms > 0 else b"")
            + (_tag(3, 0) + _encode_varint(tick.last_traded_qty) if tick.last_traded_qty else b"")
            + (_dbl(4, tick.close_price) if tick.close_price else b"")
        )
        if tick.ohlc or tick.depth or tick.volume_traded_today or tick.atp:
            depth_chunks = b""
            for lvl in tick.depth:
                q_bytes = (
                    (_tag(1, 0) + _encode_varint(lvl.bid_qty) if lvl.bid_qty else b"")
                    + (_dbl(2, lvl.bid_price) if lvl.bid_price else b"")
                    + (_tag(3, 0) + _encode_varint(lvl.ask_qty) if lvl.ask_qty else b"")
                    + (_dbl(4, lvl.ask_price) if lvl.ask_price else b"")
                )
                depth_chunks += _ld(1, q_bytes)
            ohlc_chunks = b""
            for bar in tick.ohlc:
                ts_ms = int(bar.timestamp.timestamp() * 1000) if bar.timestamp else 0
                b_bytes = (
                    _ld(1, bar.interval.encode("utf-8"))
                    + _dbl(2, bar.open)
                    + _dbl(3, bar.high)
                    + _dbl(4, bar.low)
                    + _dbl(5, bar.close)
                    + (_tag(6, 0) + _encode_varint(bar.volume) if bar.volume else b"")
                    + (_tag(7, 0) + _encode_varint(ts_ms) if ts_ms > 0 else b"")
                )
                ohlc_chunks += _ld(1, b_bytes)
            market_ff = (
                _ld(1, ltpc_bytes)
                + (_ld(2, depth_chunks) if depth_chunks else b"")
                + (_ld(4, ohlc_chunks) if ohlc_chunks else b"")
                + (_dbl(5, tick.atp) if tick.atp else b"")
            )
            full_ff = _ld(1, market_ff) + (
                _tag(4, 0) + _encode_varint(tick.volume_traded_today)
                if tick.volume_traded_today
                else b""
            )
            feed_bytes = _ld(2, full_ff)
        else:
            feed_bytes = _ld(1, ltpc_bytes)

        entry = _ld(1, tick.instrument_token.encode("utf-8")) + _ld(2, feed_bytes)
        chunks.append(_ld(2, entry))

    if current_ts is not None:
        chunks.append(_tag(3, 0) + _encode_varint(int(current_ts.timestamp() * 1000)))
    return b"".join(chunks)
