"""Bitstamp recorder: pure conversion, UTC rollover and reconnect handling (no network)."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from research import record_bitstamp as bs

# Bitstamp order_book_eurusd data, with six levels so the top five are exercised.
SAMPLE = {
    "bids": [["1.10044", "10.0"], ["1.10040", "25.5"], ["1.10036", "3.0"],
             ["1.10030", "8.0"], ["1.10020", "12.0"], ["1.10010", "99.0"]],
    "asks": [["1.10048", "107.0"], ["1.10052", "20.0"], ["1.10060", "5.0"],
             ["1.10070", "9.0"], ["1.10080", "14.0"], ["1.10090", "50.0"]],
    "timestamp": "1794945595",
    "microtimestamp": "1794945595998000",
}


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def test_to_record_matches_recorder_schema_with_floats_and_top_five():
    rec = bs.to_record("eurusd", SAMPLE, 1794945596123)

    assert rec["symbol"] == "EURUSD"
    assert rec["instrument_key"] == "bitstamp:eurusd"
    assert rec["provider"] == "bitstamp"
    assert rec["exchange"] == "BITSTAMP"
    assert rec["trading_symbol"] == "EURUSD spot (eurusd)"
    assert rec["expiry"] is None

    assert rec["bid"] == 1.10044 and isinstance(rec["bid"], float)
    assert rec["ask"] == 1.10048 and isinstance(rec["ask"], float)
    assert rec["bid_qty"] == 10.0 and rec["ask_qty"] == 107.0
    assert rec["last"] == pytest.approx(1.10046)

    assert rec["exchange_ts_ms"] == 1794945595998      # microtimestamp -> ms
    assert rec["recv_ts_ms"] == 1794945596123

    bids, asks = rec["depth"]["bids"], rec["depth"]["asks"]
    assert len(bids) == 5 and len(asks) == 5
    assert bids[0] == {"price": 1.10044, "qty": 10.0}
    assert [b["price"] for b in bids] == [1.10044, 1.10040, 1.10036, 1.10030, 1.10020]
    assert asks[0] == {"price": 1.10048, "qty": 107.0}
    assert [a["price"] for a in asks] == [1.10048, 1.10052, 1.10060, 1.10070, 1.10080]
    assert all(isinstance(level["price"], float) for level in bids + asks)


def test_output_path_rolls_over_at_utc_midnight(tmp_path):
    root = tmp_path / "recordings"
    before = datetime(2026, 11, 18, 23, 59, 59, 999000, tzinfo=timezone.utc)
    after = before + timedelta(milliseconds=1)

    assert bs.output_path(root, _ms(before)) == root / "2026-11-18" / "bitstamp.jsonl"
    assert bs.output_path(root, _ms(after)) == root / "2026-11-19" / "bitstamp.jsonl"

    writer = bs.LineWriter(root)
    writer.write(bs.to_record("eurusd", SAMPLE, _ms(before)), _ms(before))
    writer.write(bs.to_record("eurusd", SAMPLE, _ms(after)), _ms(after))
    writer.close()

    first = (root / "2026-11-18" / "bitstamp.jsonl").read_text(encoding="utf-8").splitlines()
    second = (root / "2026-11-19" / "bitstamp.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(first) == len(second) == 1
    assert json.loads(first[0])["provider"] == "bitstamp"


class FakeWS:
    def __init__(self, messages):
        self._messages = list(messages)
        self.sent = []
        self.closed = False

    async def send(self, raw):
        self.sent.append(json.loads(raw))

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._messages:
            raise StopAsyncIteration
        item = self._messages.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    async def close(self):
        self.closed = True


class FakeConnect:
    def __init__(self, sockets):
        self._sockets = list(sockets)
        self.calls = 0

    def __call__(self, url, **kwargs):
        self.calls += 1
        return _Context(self._sockets.pop(0))


class _Context:
    def __init__(self, ws):
        self._ws = ws

    async def __aenter__(self):
        return self._ws

    async def __aexit__(self, *exc_info):
        return False


def test_request_reconnect_event_reconnects_and_resubscribes(tmp_path):
    reconnect = json.dumps({"event": "bts:request_reconnect",
                            "data": {"channel": "order_book_eurusd"}})
    data = json.dumps({"event": "data", "channel": "order_book_eurusd", "data": SAMPLE})
    first, second = FakeWS([reconnect]), FakeWS([data])
    connect = FakeConnect([first, second])
    root = tmp_path / "recordings"
    writer = bs.LineWriter(root)
    stats = bs.Stats(["eurusd", "gbpusd"])

    connections = asyncio.run(bs.record(
        bs.WS_URL, ["eurusd", "gbpusd"], writer, stats,
        connect=connect, max_connections=2))
    writer.close()

    assert connections == connect.calls == 2
    for socket in (first, second):
        assert [m["data"]["channel"] for m in socket.sent] == [
            "order_book_eurusd", "order_book_gbpusd"]
        assert all(m["event"] == "bts:subscribe" for m in socket.sent)

    files = list(root.rglob("bitstamp.jsonl"))
    assert len(files) == 1
    lines = files[0].read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["instrument_key"] == "bitstamp:eurusd"
    assert stats.lines["eurusd"] == 1 and stats.lines["gbpusd"] == 0


def test_pump_stops_at_message_limit(tmp_path):
    data = json.dumps({"event": "data", "channel": "order_book_gbpusd", "data": SAMPLE})
    writer = bs.LineWriter(tmp_path)
    stats = bs.Stats(["gbpusd"])
    result = asyncio.run(bs.pump(FakeWS([data]), ["gbpusd"], writer, stats, max_messages=1))
    writer.close()
    assert result == "stopped"
    assert stats.lines["gbpusd"] == 1
