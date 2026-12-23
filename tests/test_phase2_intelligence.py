"""Phase 2 tests: AsyncEventBus, Upstox v3 protobuf WS, DataHub, Loop A/B, and Replay."""

from __future__ import annotations

import asyncio
import json
import math
import threading
import urllib.request
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agents.continuous_market_intel import ContinuousMarketIntelligenceAgent
from agents.contracts import EventEnvelope
from agents.market_state import PROBABILITY_REGIMES
from backend.dashboard.server import DashboardConfig, create_dashboard_server
from backend.marketdata.hub import LiveMarketDataHub
from backend.marketdata.models import Candle, Interval, Tick
from backend.marketdata.upstox_live import UpstoxLiveProvider, UpstoxV3WebSocketConnector
from backend.marketdata.upstox_v3_proto import (
    DecodedFeedTick,
    DecodedOHLC,
    ProtobufDecodeError,
    decode_feed_response,
    encode_feed_response,
)
from backend.runtime import (
    AsyncEventBus,
    DataAcquisitionLoop,
    EventPriority,
    EventType,
    IntelligenceRuntime,
    build_event,
)
from broker.models import Quote
from database.store import SQLiteKnowledgeStore


def _make_candles(
    sym: str,
    closes: list[float],
    *,
    start: datetime,
    volumes: list[int] | None = None,
) -> list[Candle]:
    out: list[Candle] = []
    for i, c in enumerate(closes):
        vol = volumes[i] if volumes is not None else 100_000
        out.append(
            Candle(
                instrument_token=sym,
                interval=Interval.ONE_DAY,
                open=c * 0.998,
                high=c * 1.004,
                low=c * 0.995,
                close=c,
                volume=vol,
                start_time=start + timedelta(days=i),
            )
        )
    return out


class _FakeWsSession:
    """Async context manager simulating an Upstox v3 WebSocket stream."""

    def __init__(self, frames: list[bytes | str], *, fail_after_send: bool = False) -> None:
        self._frames = frames
        self._fail_after_send = fail_after_send
        self.sent: list[bytes | str] = []

    async def __aenter__(self) -> _FakeWsSession:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def send(self, data: bytes | str) -> None:
        self.sent.append(data)

    def __aiter__(self) -> AsyncIterator[bytes | str]:
        return self._gen()

    async def _gen(self) -> AsyncIterator[bytes | str]:
        for frame in self._frames:
            yield frame
        if self._fail_after_send:
            raise ConnectionError("simulated ws socket drop")


@pytest.mark.asyncio
async def test_upstox_v3_protobuf_roundtrip_and_ws_reconnect() -> None:
    """Binary protobuf encode/decode + Upstox v3 reconnect & malformed-frame resilience."""
    ts = datetime(2026, 12, 17, 7, 30, 0, tzinfo=UTC)
    sample_tick = DecodedFeedTick(
        instrument_token="NSE_EQ|INE062A01020",
        last_price=1092.45,
        last_traded_qty=12,
        close_price=1085.0,
        volume_traded_today=450_000,
        atp=1089.10,
        timestamp=ts,
        ohlc=(
            DecodedOHLC(
                interval="I1",
                open=1091.0,
                high=1093.0,
                low=1090.5,
                close=1092.45,
                volume=12_000,
                timestamp=ts,
            ),
        ),
    )
    raw_bytes = encode_feed_response([sample_tick], feed_type=3, current_ts=ts)
    decoded = decode_feed_response(raw_bytes)
    assert decoded.feed_type == 3
    assert len(decoded.ticks) == 1
    dt = decoded.ticks[0]
    assert dt.instrument_token == "NSE_EQ|INE062A01020"
    assert dt.last_price == pytest.approx(1092.45)
    assert dt.volume_traded_today == 450_000
    assert dt.ohlc[0].interval == "I1"
    assert dt.ohlc[0].close == pytest.approx(1092.45)

    with pytest.raises(ProtobufDecodeError):
        decode_feed_response(b"")
    with pytest.raises(ProtobufDecodeError):
        decode_feed_response(b"\xff")

    # Simulate disconnect on connection 1 (after valid tick + corrupt frame) -> reconnect on conn 2!
    health_events: list[str] = []
    auth_calls = 0

    async def fake_auth(_token: str) -> str:
        nonlocal auth_calls
        auth_calls += 1
        return f"wss://mock.upstox.com/v3?code={auth_calls}"

    tick2_bytes = encode_feed_response(
        [
            DecodedFeedTick(
                instrument_token="NSE_EQ|INE062A01020",
                last_price=1095.0,
                last_traded_qty=5,
                close_price=1085.0,
                volume_traded_today=452_000,
                atp=1090.0,
                timestamp=ts + timedelta(seconds=10),
            )
        ],
        current_ts=ts + timedelta(seconds=10),
    )
    ws_sessions = [
        _FakeWsSession([raw_bytes, b"\xff"], fail_after_send=True),
        _FakeWsSession([tick2_bytes], fail_after_send=False),
    ]
    conn_idx = 0

    def fake_ws_connect(_uri: str) -> _FakeWsSession:
        nonlocal conn_idx
        s = ws_sessions[min(conn_idx, len(ws_sessions) - 1)]
        conn_idx += 1
        return s

    connector = UpstoxV3WebSocketConnector(
        access_token="mock-oauth-token",
        auth_fetcher=fake_auth,
        ws_connect=fake_ws_connect,
        on_health_event=lambda ev, _data: health_events.append(ev),
    )
    provider = UpstoxLiveProvider(
        connector=connector,
        on_health_event=lambda ev, _data: health_events.append(ev),
        initial_backoff_seconds=0.01,
    )

    ticks: list[Tick] = []
    async for t in provider.stream(["NSE_EQ|INE062A01020"]):
        ticks.append(t)
        if len(ticks) == 2:
            break

    assert [t.last_price for t in ticks] == [1092.45, 1095.0]
    assert auth_calls >= 2
    assert "feed_decode_error" in health_events
    assert "feed_disconnected" in health_events
    assert "feed_reconnected" in health_events


def test_unified_data_hub_freshness_sector_and_degraded_health() -> None:
    """DataHub validates timestamps/prices, fetches sector indices, and reports DEGRADED."""
    now = datetime(2026, 12, 17, 7, 30, tzinfo=UTC)
    start = now - timedelta(days=90)

    class _StubBroker:
        def get_quotes(self, tokens: list[str]) -> list[Quote]:
            out: list[Quote] = []
            for idx, tok in enumerate(tokens):
                # Make first stock stale (>60s) and leave second stock missing; rest fresh!
                if idx == 0:
                    out.append(Quote(tok, 1000.0, 5000, now - timedelta(seconds=300)))
                elif idx == 2:
                    out.append(Quote(tok, 0.0, 5000, now - timedelta(seconds=5)))  # zero invalid
                else:
                    out.append(Quote(tok, 1000.0 + idx, 5000, now - timedelta(seconds=5)))
            return out

        def get_quote(self, token: str) -> Quote:
            raise AssertionError("Expected batched get_quotes")

    def fake_hist(syms: list[str], _iv: Interval, _days: int) -> dict[str, list[Candle]]:
        out: dict[str, list[Candle]] = {}
        for s in syms:
            closes = [100.0 + i * 0.5 for i in range(90)]
            if s == "GOLDBEES.NS":
                closes[40] = closes[39] * 0.01  # inject 100:1 split glitch -> sanitized causally
            out[s] = _make_candles(s, closes, start=start)
        return out

    hub = LiveMarketDataHub(
        broker=_StubBroker(),  # type: ignore[arg-type]
        yfinance_downloader=lambda _missing: {},
        history_fetcher=fake_hist,
        now_fn=lambda: now,
    )
    bundle = hub.fetch_market_observation(
        ["SBIN.NS", "TCS.NS", "INFY.NS", "RELIANCE.NS", "LT.NS"],
        max_quote_age_seconds=60.0,
        enforce_freshness=True,
    )

    assert "SBIN.NS" not in bundle.quote_batch.valid_marks  # stale rejected
    assert "INFY.NS" not in bundle.quote_batch.valid_marks  # zero rejected
    assert "BANKING" in bundle.sector_index_candles
    assert bundle.health.status == "DEGRADED"
    # GOLDBEES split glitch was sanitized causally (> 0.15x prev close).
    gold_closes = [c.close for c in bundle.safe_haven_candles]
    assert min(gold_closes) > 50.0


@pytest.mark.asyncio
async def test_event_bus_priority_dedup_expiry_isolation_and_restart_recovery(
    tmp_path: Path,
) -> None:
    """AsyncEventBus enforces priority, dedup, expiry, subscriber isolation & WAL recovery."""
    now = datetime(2026, 12, 17, 7, 30, tzinfo=UTC)
    db_path = tmp_path / "knowledge.db"
    store = SQLiteKnowledgeStore(db_path)

    # 1. Persist events BEFORE crash (PENDING normal, PENDING critical, EXPIRED).
    pre_bus = AsyncEventBus(store=store, dedup_window_seconds=30.0, now_fn=lambda: now)
    ev_low = build_event(
        EventType.MARKET_OBSERVATION_UPDATED,
        "test",
        priority=EventPriority.LOW,
        dedup_key="k_low",
        ttl_seconds=300.0,
        now=now,
    )
    ev_crit = build_event(
        EventType.MARKET_ANOMALY_DETECTED,
        "test",
        priority=EventPriority.CRITICAL,
        dedup_key="k_crit",
        ttl_seconds=300.0,
        now=now,
    )
    ev_expired = EventEnvelope(
        event_type=EventType.MARKET_OBSERVATION_UPDATED.value,
        source_agent="test",
        priority=EventPriority.HIGH,
        expires_at=now - timedelta(seconds=1),
        timestamp=now - timedelta(seconds=10),
    )
    store.enqueue_event(ev_low)
    store.enqueue_event(ev_crit)
    store.enqueue_event(ev_expired)

    # Verify dedup & expiry at publish() time
    assert await pre_bus.publish(ev_expired) is False
    assert pre_bus.stats().expired_dropped == 1

    ev_dup1 = build_event(
        EventType.BREADTH_DETERIORATION, "test", dedup_key="same_k", ttl_seconds=60.0, now=now
    )
    ev_dup2 = build_event(
        EventType.BREADTH_DETERIORATION, "test", dedup_key="same_k", ttl_seconds=60.0, now=now
    )
    assert await pre_bus.publish(ev_dup1) is True
    assert await pre_bus.publish(ev_dup2) is False
    assert pre_bus.stats().dedup_dropped == 1

    # 2. Restart bus on same SQLite WAL DB and verify recovery + priority + error isolation.
    restarted_bus = AsyncEventBus(store=store, dedup_window_seconds=30.0, now_fn=lambda: now)
    order_seen: list[str] = []
    errors_seen: list[EventEnvelope] = []

    def healthy_sub(evt: EventEnvelope) -> None:
        order_seen.append(evt.event_type)

    def failing_sub(_evt: EventEnvelope) -> None:
        raise RuntimeError("subscriber crashed intentionally")

    restarted_bus.subscribe(EventType.MARKET_ANOMALY_DETECTED, healthy_sub)
    restarted_bus.subscribe(EventType.MARKET_ANOMALY_DETECTED, failing_sub)
    restarted_bus.subscribe(EventType.MARKET_OBSERVATION_UPDATED, healthy_sub)
    restarted_bus.subscribe(EventType.AGENT_ERROR, lambda e: errors_seen.append(e))

    recovered = await restarted_bus.start(recover=True)
    assert recovered == 3  # ev_low, ev_crit, ev_dup1; ev_expired was dropped on recovery
    await restarted_bus.drain(timeout=3.0)
    await restarted_bus.stop()

    # CRITICAL anomaly was dispatched strictly before LOW observation!
    assert order_seen[0] == EventType.MARKET_ANOMALY_DETECTED.value
    assert EventType.MARKET_OBSERVATION_UPDATED.value in order_seen
    assert len(errors_seen) >= 1  # Failing subscriber triggered isolated AGENT_ERROR
    assert restarted_bus.stats().handler_errors >= 1
    assert store.load_pending_events() == []  # Queue completely drained & updated in WAL


def _build_synthetic_bundle(
    *,
    ts: datetime,
    bench_closes: list[float],
    eq_map: dict[str, list[float]],
    gold_closes: list[float],
    eq_vols: dict[str, list[int]] | None = None,
    stale_count: int = 0,
) -> Any:
    start = ts - timedelta(days=len(bench_closes) - 1)
    bench_candles = _make_candles("^NSEI", bench_closes, start=start)
    gold_candles = _make_candles("GOLDBEES.NS", gold_closes, start=start)
    univ_candles = {
        sym: _make_candles(
            sym,
            cls,
            start=start,
            volumes=eq_vols.get(sym) if eq_vols else None,
        )
        for sym, cls in eq_map.items()
    }
    marks = {sym: cls[-1] for sym, cls in eq_map.items()}
    marks["^NSEI"] = bench_closes[-1]
    marks["GOLDBEES.NS"] = gold_closes[-1]

    def fake_hist(syms: list[str], _iv: Interval, _days: int) -> dict[str, list[Candle]]:
        res = dict(univ_candles)
        res["^NSEI"] = bench_candles
        res["GOLDBEES.NS"] = gold_candles
        return {s: res.get(s, []) for s in syms}

    class _MockBroker:
        def get_quotes(self, tokens: list[str]) -> list[Quote]:
            from strategies.portfolio.base import resolve_nse_symbol

            out: list[Quote] = []
            for idx, tok in enumerate(tokens):
                sym = resolve_nse_symbol(tok)
                q_ts = (
                    ts - timedelta(seconds=300)
                    if idx < stale_count
                    else ts - timedelta(seconds=2)
                )
                out.append(Quote(tok, marks.get(sym, 100.0), 100_000, q_ts))
            return out

        def get_quote(self, token: str) -> Quote:
            raise AssertionError("batched expected")

    hub = LiveMarketDataHub(
        broker=_MockBroker(),  # type: ignore[arg-type]
        yfinance_downloader=lambda missing: {
            s: (marks[s], 100_000, ts) for s in missing if s in marks
        },
        history_fetcher=fake_hist,
        now_fn=lambda: ts,
    )
    return hub.fetch_market_observation(
        list(eq_map),
        lookback_days=len(bench_closes),
        max_quote_age_seconds=60.0,
        enforce_freshness=True,
    )


@pytest.mark.asyncio
async def test_market_intelligence_evolves_state_and_emits_taxonomy_events(
    tmp_path: Path,
) -> None:
    """Loop B evolves MarketState probabilities & emits intelligence delta events."""
    t1 = datetime(2026, 12, 17, 6, 0, tzinfo=UTC)
    bus_clock = t1
    store = SQLiteKnowledgeStore(tmp_path / "intel.db")
    bus = AsyncEventBus(store=store, dedup_window_seconds=0.0, now_fn=lambda: bus_clock)
    agent = ContinuousMarketIntelligenceAgent(bus=bus, store=store)
    captured: list[EventEnvelope] = []
    bus.subscribe("*", lambda evt: captured.append(evt))

    n = 220
    # Step 1: Calm uptrend across Nifty + all sectors, IT leading strongly,
    # with realistic idiosyncratic sector/stock noise (low baseline correlation).
    bench_bull = [20_000.0 + i * 25.0 + ((i % 3) - 1) * 10.0 for i in range(n)]
    gold_flat = [100.0 + (i % 4) * 0.1 for i in range(n)]
    base_specs = [
        ("TCS.NS", 3_000.0, 9.0, 1.3),
        ("INFY.NS", 1_500.0, 4.5, 2.1),
        ("HDFCBANK.NS", 1_500.0, 1.5, 3.0),
        ("ICICIBANK.NS", 1_100.0, 1.1, 4.2),
        ("SBIN.NS", 800.0, 0.8, 5.1),
        ("RELIANCE.NS", 2_400.0, 2.4, 6.0),
        ("LT.NS", 3_200.0, 3.0, 7.3),
        ("SUNPHARMA.NS", 1_400.0, 1.2, 8.4),
        ("ITC.NS", 450.0, 0.4, 9.5),
        ("TITAN.NS", 3_400.0, 2.8, 10.7),
    ]
    eq_bull = {
        sym: [
            base + i * slope + math.sin(i * (0.45 + 0.13 * phase) + phase) * (base * 0.004)
            for i in range(n)
        ]
        for sym, base, slope, phase in base_specs
    }

    await bus.start(recover=False)
    b1 = _build_synthetic_bundle(
        ts=t1, bench_closes=bench_bull, eq_map=eq_bull, gold_closes=gold_flat
    )
    ms1 = await agent.process_bundle(b1)
    await bus.drain(timeout=3.0)
    assert math.isclose(sum(ms1.regime_probabilities.values()), 1.0, rel_tol=1e-4)
    assert set(ms1.regime_probabilities) == set(PROBABILITY_REGIMES)
    assert ms1.primary_regime == "TRENDING_BULL"
    assert ms1.leading_sectors[0] == "IT"

    # Step 2: Sharp correlated crash, vol shock, breadth washout, sector rotation & thin liq.
    t2 = t1 + timedelta(minutes=15)
    bus_clock = t2
    bench_shock = list(bench_bull)
    for k in range(1, 22):
        # 20-day whipsaw shock ending in -4.2% crash bar
        sign = -1.0 if k % 2 == 0 else 1.0
        bench_shock[-k] = bench_shock[-(k + 1)] * (1.0 + sign * 0.025)
    bench_shock[-1] = bench_shock[-2] * 0.955  # -4.5% anomaly drop!

    eq_shock: dict[str, list[float]] = {}
    eq_vols: dict[str, list[int]] = {}
    for sym, series in eq_bull.items():
        s = list(series)
        vols = [100_000 for _ in range(n)]
        if sym in {"SUNPHARMA.NS", "ITC.NS"}:
            # Defensive / Metals holding relatively better while still negative on crash
            for j in range(1, 21):
                s[-j] = s[-22] * (1.04 - 0.003 * j)
            s[-1] = s[-2] * 0.99
        else:
            # Correlated sell-off across all risk equities + collapsing liquidity
            for j in range(1, 21):
                s[-j] = s[-22] * (0.98 - 0.014 * (21 - j) / 20.0)
            s[-1] = s[-2] * 0.955
            for j in range(1, 6):
                vols[-j] = 15_000  # 0.15x 20d avg volume -> LIQUIDITY_DETERIORATION!
        eq_shock[sym] = s
        eq_vols[sym] = vols

    b2 = _build_synthetic_bundle(
        ts=t2,
        bench_closes=bench_shock,
        eq_map=eq_shock,
        gold_closes=gold_flat,
        eq_vols=eq_vols,
    )
    ms2 = await agent.process_bundle(b2)
    await bus.drain(timeout=3.0)
    await bus.stop()

    emitted_types = {e.event_type for e in captured}
    assert ms2.state_version == 2
    assert ms2.primary_regime != "TRENDING_BULL"
    assert EventType.MARKET_REGIME_CHANGED.value in emitted_types
    assert EventType.VOLATILITY_EXPANSION_DETECTED.value in emitted_types
    assert EventType.BREADTH_DETERIORATION.value in emitted_types
    assert EventType.CORRELATION_BREAKDOWN.value in emitted_types
    assert EventType.LIQUIDITY_DETERIORATION.value in emitted_types
    assert EventType.MARKET_ANOMALY_DETECTED.value in emitted_types
    assert EventType.SECTOR_ROTATION_DETECTED.value in emitted_types
    assert len(ms2.unresolved_hypotheses) >= 2
    assert store.load_latest_market_state() is not None


@pytest.mark.asyncio
async def test_end_to_end_concurrent_loops_a_b_subscriber_and_dashboard_api(
    tmp_path: Path,
) -> None:
    """E2E: DataHub -> Loop A -> WAL -> Loop B MarketState -> Subscriber -> /api/intelligence."""
    now = datetime(2026, 12, 17, 7, 30, tzinfo=UTC)
    db_path = tmp_path / "decisions.db"
    store = SQLiteKnowledgeStore(db_path)
    bus = AsyncEventBus(store=store, dedup_window_seconds=0.0, now_fn=lambda: now)

    bench_closes = [21_000.0 + i * 20.0 for i in range(210)]
    eq_map = {
        "SBIN.NS": [800.0 + i * 1.5 for i in range(210)],
        "TCS.NS": [3_200.0 + i * 4.0 for i in range(210)],
        "INFY.NS": [1_500.0 + i * 2.0 for i in range(210)],
        "RELIANCE.NS": [2_500.0 + i * 3.0 for i in range(210)],
        "LT.NS": [3_400.0 + i * 3.5 for i in range(210)],
    }
    gold_closes = [100.0 + i * 0.05 for i in range(210)]
    bundle_src = _build_synthetic_bundle(
        ts=now, bench_closes=bench_closes, eq_map=eq_map, gold_closes=gold_closes
    )

    class _StubHub(LiveMarketDataHub):
        def fetch_market_observation(self, *_args: Any, **_kwargs: Any) -> Any:
            return bundle_src

    loop_a = DataAcquisitionLoop(
        hub=_StubHub(now_fn=lambda: now),
        bus=bus,
        universe_symbols=list(eq_map),
        store=store,
        poll_interval_seconds=0.05,
        now_fn=lambda: now,
    )
    loop_b = ContinuousMarketIntelligenceAgent(bus=bus, store=store, now_fn=lambda: now)
    loop_b.register_subscriptions()

    # Independent downstream subscribing agent that reacts to Market Intelligence updates.
    subscriber_reactions: list[dict[str, Any]] = []

    async def downstream_strategy_listener(evt: EventEnvelope) -> None:
        state_snap = store.load_latest_market_state()
        subscriber_reactions.append(
            {
                "received_event": evt.event_type,
                "regime": evt.payload.get("primary_regime"),
                "persisted_version": state_snap.state_version if state_snap else None,
            }
        )

    bus.subscribe(EventType.MARKET_OBSERVATION_UPDATED, downstream_strategy_listener)

    runtime = IntelligenceRuntime(
        bus=bus, store=store, heartbeat_interval_seconds=0.1, now_fn=lambda: now
    )
    runtime.register_loop("loop_a_data", lambda: loop_a.run(max_cycles=1))
    await runtime.start(recover_events=False)

    # Wait briefly for concurrent Loop A -> Bus -> Loop B -> Subscriber pipeline to complete.
    for _ in range(40):
        if subscriber_reactions:
            break
        await asyncio.sleep(0.05)

    await runtime.stop()

    assert len(subscriber_reactions) == 1
    assert subscriber_reactions[0]["received_event"] == EventType.MARKET_OBSERVATION_UPDATED.value
    assert subscriber_reactions[0]["persisted_version"] == 1

    # Verify read-only Dashboard HTTP API serves the evolved MarketState cleanly.
    cfg = DashboardConfig(
        host="127.0.0.1",
        port=0,
        state_path=tmp_path / "missing_state.json",
        journal_path=tmp_path / "missing_journal.json",
        reports_dir=tmp_path / "reports",
        logs_dir=tmp_path / "logs",
        knowledge_db_path=db_path,
    )
    server = create_dashboard_server(cfg)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/api/intelligence"
        with urllib.request.urlopen(url, timeout=5) as resp:
            assert resp.status == 200
            intel = json.loads(resp.read().decode("utf-8"))
        assert intel["available"] is True
        assert intel["market_state"]["primary_regime"] in PROBABILITY_REGIMES
        assert len(intel["recent_events"]) >= 2
        assert len(intel["data_source_health"]) >= 1
        assert len(intel["agent_health"]) >= 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.asyncio
async def test_historical_replay_updates_market_state_deterministically(tmp_path: Path) -> None:
    """Chronological replay across multiple bars yields identical MarketState trajectories."""
    base_t = datetime(2026, 12, 1, 7, 30, tzinfo=UTC)
    bench_full = [20_000.0 + i * 18.0 for i in range(215)]
    eq_full = {
        "SBIN.NS": [800.0 + i * 1.2 for i in range(215)],
        "TCS.NS": [3_100.0 + i * 5.0 for i in range(215)],
        "INFY.NS": [1_400.0 + i * 1.8 for i in range(215)],
    }
    gold_full = [100.0 + i * 0.1 for i in range(215)]

    async def _run_replay(run_dir: Path) -> list[tuple[int, str, float]]:
        st = SQLiteKnowledgeStore(run_dir / "replay.db")
        b = AsyncEventBus(store=st, dedup_window_seconds=0.0)
        ag = ContinuousMarketIntelligenceAgent(bus=b, store=st)
        await b.start(recover=False)
        trail: list[tuple[int, str, float]] = []
        for step in range(205, 215):
            ts = base_t + timedelta(days=step - 205)
            bundle = _build_synthetic_bundle(
                ts=ts,
                bench_closes=bench_full[:step],
                eq_map={k: v[:step] for k, v in eq_full.items()},
                gold_closes=gold_full[:step],
            )
            ms = await ag.process_bundle(bundle)
            trail.append((ms.state_version, ms.primary_regime, ms.regime_confidence))
        await b.drain()
        await b.stop()
        return trail

    trail1 = await _run_replay(tmp_path / "r1")
    trail2 = await _run_replay(tmp_path / "r2")
    assert trail1 == trail2
    assert len(trail1) == 10
