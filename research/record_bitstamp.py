"""
Record live Bitstamp fiat/fiat order books as research quotes.

Writes one JSON quote per line to ``<root>/<YYYY-MM-DD UTC>/bitstamp.jsonl`` --
the same schema and day layout as the app's recorder, under a SEPARATE root. It must
not write into the app's recordings root: the pre-registered loaders (for example
``research/run_h6b.py``) read every ``*.jsonl`` in a day folder there as quotes.
The root defaults to ``ARBEX_BITSTAMP_DIR`` when set, else ``research/recordings_bitstamp``.

Usage:
    python -m research.record_bitstamp --pairs eurusd,gbpusd
    python -m research.record_bitstamp --duration-s 20

Bitstamp may be unreachable from some networks: the TCP connection opens but no
data is returned. The recorder connects with a 15 s timeout, reconnects with
exponential backoff (max 60 s), and warns after 30 s without a message. A VPN may
be needed.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

import websockets

logger = logging.getLogger("record_bitstamp")

WS_URL = "wss://ws.bitstamp.net"
PAIRS_INFO_URL = "https://www.bitstamp.net/api/v2/trading-pairs-info/"
DEFAULT_PAIRS = ("eurusd", "gbpusd")
OUTPUT_NAME = "bitstamp.jsonl"

CONNECT_TIMEOUT_S = 15.0
STALL_WARN_S = 30.0
HEARTBEAT_S = 60.0
BASE_BACKOFF_S = 1.0
MAX_BACKOFF_S = 60.0
DEPTH_LEVELS = 5

# Currency codes Bitstamp may quote on either side of a fiat/fiat pair.
FIAT_CODES = frozenset({
    "aud", "brl", "cad", "chf", "cny", "czk", "dkk", "eur", "gbp", "hkd",
    "huf", "idr", "ils", "inr", "isk", "jpy", "krw", "mxn", "myr", "nok",
    "nzd", "php", "pln", "ron", "rub", "sek", "sgd", "thb", "try", "usd",
    "zar",
})


# --------------------------------------------------------------------------- #
# Pure functions
# --------------------------------------------------------------------------- #

def _microseconds_to_ms(microtimestamp: Any, timestamp: Any) -> Optional[int]:
    """Bitstamp ``microtimestamp`` (microseconds, as a string) -> milliseconds."""
    try:
        return int(microtimestamp) // 1000
    except (TypeError, ValueError):
        pass
    try:
        return int(float(timestamp) * 1000)
    except (TypeError, ValueError):
        return None


def _levels(rows: Iterable[Sequence[Any]], *, reverse: bool) -> List[dict]:
    """[price, amount] string rows -> float {price, qty}, best first, top N."""
    out: List[dict] = []
    for row in rows or ():
        try:
            price, qty = float(row[0]), float(row[1])
        except (TypeError, ValueError, IndexError):
            continue
        out.append({"price": price, "qty": qty})
    out.sort(key=lambda level: level["price"], reverse=reverse)
    return out[:DEPTH_LEVELS]


def to_record(pair: str, msg_data: dict, recv_ms: int) -> dict:
    """
    Convert one Bitstamp ``order_book_<pair>`` message body to a quote record.

    Same schema as the app's recorder: ``symbol`` is ``EURUSD``, the instrument
    key is ``bitstamp:eurusd``, prices/quantities are floats, ``depth`` holds the
    top five levels, and ``exchange_ts_ms`` comes from Bitstamp's microtimestamp.
    """
    pair = str(pair).lower()
    symbol = pair.upper()
    data = msg_data or {}
    bids = _levels(data.get("bids") or [], reverse=True)
    asks = _levels(data.get("asks") or [], reverse=False)
    bid = bids[0]["price"] if bids else None
    ask = asks[0]["price"] if asks else None
    last = (bid + ask) / 2 if bid is not None and ask is not None else None
    return {
        "symbol": symbol,
        "instrument_key": f"bitstamp:{pair}",
        "provider": "bitstamp",
        "exchange": "BITSTAMP",
        "trading_symbol": f"{symbol} spot ({pair})",
        "expiry": None,
        "bid": bid,
        "ask": ask,
        "bid_qty": bids[0]["qty"] if bids else None,
        "ask_qty": asks[0]["qty"] if asks else None,
        "last": last,
        "exchange_ts_ms": _microseconds_to_ms(data.get("microtimestamp"), data.get("timestamp")),
        "recv_ts_ms": int(recv_ms),
        "depth": {"bids": bids, "asks": asks},
    }


def output_path(root: Path | str, recv_ms: int) -> Path:
    """``<root>/<UTC day of recv_ms>/bitstamp.jsonl``."""
    day = datetime.fromtimestamp(recv_ms / 1000, tz=timezone.utc).date().isoformat()
    return Path(root) / day / OUTPUT_NAME


def subscription(pair: str) -> dict:
    return {"event": "bts:subscribe", "data": {"channel": f"order_book_{pair.lower()}"}}


def parse_pairs(value: str) -> List[str]:
    pairs: List[str] = []
    for part in value.split(","):
        pair = part.strip().lower()
        if pair and pair not in pairs:
            pairs.append(pair)
    return pairs


def fiat_pairs(pairs_info: Iterable[dict]) -> List[str]:
    """Every ``url_symbol`` in trading-pairs-info whose two sides are both fiat."""
    found = set()
    for info in pairs_info or ():
        symbol = str(info.get("url_symbol") or "").lower()
        if len(symbol) == 6 and symbol[:3] in FIAT_CODES and symbol[3:] in FIAT_CODES:
            found.add(symbol)
    return sorted(found)


def fetch_fiat_pairs(url: str = PAIRS_INFO_URL, timeout: float = 10.0) -> List[str]:
    """Ask Bitstamp which fiat/fiat pairs it lists. Empty list on any failure."""
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "arbex-record-bitstamp/1"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            info = json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # network blocked, DNS, bad JSON: fall back to --pairs
        logger.warning("could not fetch %s (%s); falling back to --pairs", url, exc)
        return []
    return fiat_pairs(info)


# --------------------------------------------------------------------------- #
# Recording state
# --------------------------------------------------------------------------- #

@dataclass
class Stats:
    pairs: Sequence[str]
    lines: Dict[str, int] = field(default_factory=dict)
    last_ms: Dict[str, Optional[int]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for pair in self.pairs:
            self.lines.setdefault(pair, 0)
            self.last_ms.setdefault(pair, None)

    def record(self, pair: str, recv_ms: int) -> None:
        self.lines[pair] = self.lines.get(pair, 0) + 1
        self.last_ms[pair] = recv_ms

    def snapshot(self, now_ms: int) -> str:
        parts = []
        for pair in self.pairs:
            last = self.last_ms.get(pair)
            age = "no quote yet" if last is None else f"last {max(0, now_ms - last) / 1000:.1f}s ago"
            parts.append(f"{pair.upper()} {self.lines.get(pair, 0)} lines ({age})")
        return ", ".join(parts)

    @property
    def total(self) -> int:
        return sum(self.lines.values())


class LineWriter:
    """Append JSONL to ``output_path``, rolling over at UTC midnight and flushing."""

    def __init__(self, root: Path | str):
        self.root = Path(root)
        self._fh = None
        self._path: Optional[Path] = None

    def write(self, record: dict, recv_ms: int) -> Path:
        path = output_path(self.root, recv_ms)
        if path != self._path:
            self.close()
            path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = path.open("a", encoding="utf-8")
            self._path = path
        if self._fh is None:
            raise RuntimeError(f"could not open {path}")
        self._fh.write(json.dumps(record) + "\n")
        self._fh.flush()
        return path

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None


# --------------------------------------------------------------------------- #
# Message handling
# --------------------------------------------------------------------------- #

def handle_message(raw: str | bytes, pairs: Sequence[str], writer: LineWriter,
                   stats: Stats) -> Optional[str]:
    """Record one raw message. Returns ``"reconnect"`` when Bitstamp asks for it."""
    try:
        msg = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(msg, dict):
        return None
    event = msg.get("event")
    if event == "bts:request_reconnect":
        return "reconnect"
    if event != "data":
        return None
    channel = str(msg.get("channel") or "")
    pair = channel[len("order_book_"):] if channel.startswith("order_book_") else ""
    if pair not in pairs:
        return None
    recv_ms = int(time.time() * 1000)
    writer.write(to_record(pair, msg.get("data") or {}, recv_ms), recv_ms)
    stats.record(pair, recv_ms)
    return None


_CLOSED = object()


async def pump(ws, pairs: Sequence[str], writer: LineWriter, stats: Stats, *,
               stop_at: Optional[float] = None,
               stall_s: float = STALL_WARN_S,
               heartbeat_s: float = HEARTBEAT_S,
               max_messages: Optional[int] = None) -> str:
    """
    Consume one socket until it closes, asks for a reconnect, the deadline passes
    or ``max_messages`` arrive. Returns ``"closed"``, ``"reconnect"`` or
    ``"stopped"``. Reading happens in a task so heartbeats and the no-message
    warning still fire while the socket is silent.
    """
    queue: asyncio.Queue = asyncio.Queue()

    async def reader() -> None:
        try:
            async for raw in ws:
                await queue.put(raw)
        except Exception as exc:  # surfaced to pump, then to the reconnect loop
            await queue.put(exc)
        finally:
            await queue.put(_CLOSED)

    task = asyncio.create_task(reader())
    last_msg = time.monotonic()
    next_heartbeat = last_msg + heartbeat_s
    warned = False
    seen = 0
    try:
        while True:
            now = time.monotonic()
            if stop_at is not None and now >= stop_at:
                return "stopped"
            if now >= next_heartbeat:
                logger.info("heartbeat: %s", stats.snapshot(int(time.time() * 1000)))
                next_heartbeat = now + heartbeat_s
            timeout = 1.0
            if stop_at is not None:
                timeout = max(0.01, min(timeout, stop_at - now))
            try:
                item = await asyncio.wait_for(queue.get(), timeout=timeout)
            except asyncio.TimeoutError:
                idle = time.monotonic() - last_msg
                if not warned and idle >= stall_s:
                    logger.warning(
                        "no Bitstamp message for %.0fs; the connection may be blocked "
                        "(TCP connects, then nothing) - a VPN may be needed", idle)
                    warned = True
                continue
            if item is _CLOSED:
                return "closed"
            if isinstance(item, Exception):
                raise item
            last_msg = time.monotonic()
            warned = False
            seen += 1
            if handle_message(item, pairs, writer, stats) == "reconnect":
                return "reconnect"
            if max_messages is not None and seen >= max_messages:
                return "stopped"
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def record(url: str, pairs: Sequence[str], writer: LineWriter, stats: Stats, *,
                 stop_at: Optional[float] = None,
                 connect=None,
                 heartbeat_s: float = HEARTBEAT_S,
                 stall_s: float = STALL_WARN_S,
                 max_connections: Optional[int] = None,
                 open_timeout: float = CONNECT_TIMEOUT_S) -> int:
    """
    Connect, subscribe, and keep recording until the deadline. Network errors
    never escape: log, back off exponentially (max 60 s) and reconnect.
    """
    connect = connect or websockets.connect
    attempt = 0
    connections = 0
    while True:
        if stop_at is not None and time.monotonic() >= stop_at:
            break
        connections += 1
        timeout = open_timeout
        if stop_at is not None:
            timeout = max(0.01, min(timeout, stop_at - time.monotonic()))
        try:
            async with connect(url, open_timeout=timeout) as ws:
                attempt = 0
                for pair in pairs:
                    await ws.send(json.dumps(subscription(pair)))
                logger.info("connected to %s; subscribed to %s",
                            url, ", ".join(p.upper() for p in pairs))
                result = await pump(ws, pairs, writer, stats, stop_at=stop_at,
                                    stall_s=stall_s, heartbeat_s=heartbeat_s)
            if result == "stopped":
                break
            if result == "reconnect":
                logger.info("Bitstamp asked for a reconnect")
                attempt = 0
                if max_connections is not None and connections >= max_connections:
                    break
                continue
            logger.info("Bitstamp connection closed")
        except Exception as exc:
            logger.warning("Bitstamp connection failed: %s", exc)
        if max_connections is not None and connections >= max_connections:
            break
        delay = min(MAX_BACKOFF_S, BASE_BACKOFF_S * (2 ** attempt))
        attempt += 1
        if stop_at is not None:
            remaining = stop_at - time.monotonic()
            if remaining <= 0:
                break
            delay = min(delay, remaining)
        logger.info("reconnecting in %.1fs", delay)
        await asyncio.sleep(delay)
    return connections


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m research.record_bitstamp",
        description="Record Bitstamp fiat/fiat order books under their own root (never the app's recordings root).")
    parser.add_argument(
        "--pairs", default=None,
        help="comma-separated Bitstamp pairs (default: discovered fiat/fiat pairs, "
             f"else {','.join(DEFAULT_PAIRS)})")
    parser.add_argument(
        "--root", default=os.environ.get("ARBEX_BITSTAMP_DIR", "research/recordings_bitstamp"),
        help="output root (default: ARBEX_BITSTAMP_DIR or research/recordings_bitstamp); "
             "never the app's recordings root, whose day folders the pre-registered loaders read")
    parser.add_argument(
        "--duration-s", type=float, default=None,
        help="stop after N seconds (default: run until interrupted)")
    parser.add_argument(
        "--no-discover", action="store_true",
        help="skip the trading-pairs-info request and use --pairs")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    discovered: List[str] = [] if args.no_discover else fetch_fiat_pairs()
    if discovered:
        logger.info("Bitstamp fiat/fiat pairs: %s", ", ".join(discovered))
    explicit = parse_pairs(args.pairs) if args.pairs else []
    if explicit:
        pairs = explicit
        missing = [p for p in pairs if discovered and p not in discovered]
        if missing:
            logger.warning("not listed as fiat/fiat on Bitstamp: %s", ", ".join(missing))
    else:
        pairs = discovered or list(DEFAULT_PAIRS)
    if not pairs:
        logger.error("no pairs to record")
        return 2

    root = Path(args.root)
    writer = LineWriter(root)
    stats = Stats(pairs)
    stop_at = time.monotonic() + args.duration_s if args.duration_s else None
    logger.info("recording %s to %s", ", ".join(p.upper() for p in pairs),
                root / "<UTC day>" / OUTPUT_NAME)
    try:
        asyncio.run(record(WS_URL, pairs, writer, stats, stop_at=stop_at))
    except KeyboardInterrupt:
        logger.info("interrupted")
    finally:
        writer.close()
        logger.info("stopped: %s (%d lines total)",
                    stats.snapshot(int(time.time() * 1000)), stats.total)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
