# Event Taxonomy & Runtime Contracts (`AsyncEventBus`)

**Modules:** [`agents/contracts.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/contracts.py), [`backend/runtime/events.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/runtime/events.py), [`backend/runtime/bus.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/runtime/bus.py), [`database/store.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/database/store.py)

---

## 1. Typed `EventEnvelope` Contract

Defined in `agents/contracts.py`:

| Field | Type | Default | Semantics |
|---|---|---|---|
| `event_type` | `str` | required | Canonical taxonomy identifier from `EventType` |
| `source_agent` | `str` | required | Emitting loop or agent identifier (`loop_a_data_acquisition`, `loop_b_market_intelligence`, `intelligence_runtime`, `event_bus`) |
| `payload` | `dict[str, Any]` | `{}` | Structured JSON-serializable analytical payload (`to_json()` replaces non-serializable objects safely via `default=str`) |
| `instrument` | `str` | `"*"` | NSE symbol/token scope or `"*"` for macro/market-wide events |
| `priority` | `int` | `5` | Numeric dispatch priority (`1=CRITICAL`, `2=HIGH`, `5=NORMAL`, `8=LOW`) |
| `dedup_key` | `str` | `""` | Optional logical key for sliding-window suppression |
| `expires_at` | `datetime \| None` | `None` | UTC expiration timestamp; events with `expires_at <= now` are dropped as `EXPIRED` |
| `event_id` | `str` | `evt-<hex12>` | Unique identifier primary key in `event_log` |
| `timestamp` | `datetime` | `datetime.now(UTC)` | Event emission timestamp (UTC) |

Factory helper: `build_event(event_type, source_agent, *, instrument="*", priority=EventPriority.NORMAL, dedup_key="", ttl_seconds=None, payload=None, now=None) -> EventEnvelope`.

---

## 2. Priority Levels (`EventPriority`)

Smaller integer values dequeue earlier from `asyncio.PriorityQueue`:

| Name | Value | Intended Use |
|---|---|---|
| `CRITICAL` | `1` | Market shock/anomaly detections (`MARKET_ANOMALY_DETECTED`) |
| `HIGH` | `2` | Regime shifts, volatility expansion, breadth washout, correlation breakdown, liquidity thinning, data degradation, closed candles, agent errors |
| `NORMAL` | `5` | Regular snapshots, observation updates, tick arrivals, breadth improvement, vol contraction, sector rotation |
| `LOW` | `8` | Runtime lifecycle telemetry (`RUNTIME_STARTED`, `RUNTIME_STOPPED`), heartbeats |

---

## 3. Event Taxonomy (`EventType`)

### Loop A — Data Acquisition & Feed Health

| Event Type | Default Priority | Dedup Pattern | Typical TTL | Payload Summary |
|---|---|---|---|---|
| `MARKET_TICK_RECEIVED` | `NORMAL` | none | `30s` | `last_price`, `volume`, `tick_timestamp` |
| `MARKET_CANDLE_CLOSED` | `HIGH` | `candle:<token>:<start_iso>` | `300s` | `open`, `high`, `low`, `close`, `volume`, `interval`, `start_time` |
| `MARKET_SNAPSHOT_READY` | `NORMAL` | none | `max(30s, 3*poll)` | `bundle` (in-memory ref), `benchmark`, `fresh_ratio`, `health_status`, `polls` |
| `DATA_SOURCE_DEGRADED` | `HIGH` | `data_degraded:<status>` | `300s` | `provider`, `status`, `fresh_ratio`, `stale_count`, `missing_count`, `error` |
| `DATA_SOURCE_RECOVERED` | `HIGH` | `data_recovered` | `300s` | `provider`, `fresh_ratio` |

### Loop B — Market Understanding & Evolving `MarketState`

| Event Type | Priority | Dedup Key Pattern | TTL | Emission Condition |
|---|---|---|---|---|
| `MARKET_OBSERVATION_UPDATED` | `NORMAL` | `obs:<state_version>` | `300s` | Emitted on every completed `process_bundle()` cycle |
| `MARKET_REGIME_CHANGED` | `HIGH` | `regime:<prev>-><new>` | `900s` | `prev.primary_regime != new.primary_regime` |
| `VOLATILITY_EXPANSION_DETECTED` | `HIGH` | `vol_exp:<regime>` | `600s` | `vol.regime` enters `EXPANDING` or `SHOCK` |
| `VOLATILITY_CONTRACTION_DETECTED` | `NORMAL` | `vol_contract` | `600s` | `vol.regime` enters `CONTRACTING` |
| `BREADTH_DETERIORATION` | `HIGH` | `breadth_det:<state>` | `600s` | `breadth_state` enters `DETERIORATING` or `WASHED_OUT` |
| `BREADTH_IMPROVEMENT` | `NORMAL` | `breadth_thrust` | `600s` | `breadth_state` enters `THRUST` |
| `SECTOR_ROTATION_DETECTED` | `NORMAL` | `sector_rot:<leaders>` | `600s` | Top-ranked sector changes or any sector `abs(rank_change) >= 3` |
| `CORRELATION_BREAKDOWN` | `HIGH` | `corr_breakdown` | `600s` | `corr.regime` enters `BREAKDOWN_SPIKE` |
| `LIQUIDITY_DETERIORATION` | `HIGH` | `liq_deterioration` | `600s` | `liq.state` enters `DETERIORATING` |
| `MARKET_ANOMALY_DETECTED` | `CRITICAL` | `anomaly:<reasons>` | `600s` | Daily move `>= 3.0%`, `WASHED_OUT` breadth, or `SHOCK` volatility |

### Loop C — Opportunity Discovery

| Event Type | Priority | Dedup Key Pattern | TTL | Emission Condition |
|---|---|---|---|---|
| `OPPORTUNITY_CANDIDATE_DISCOVERED` | `NORMAL` | `cand_disc:<sym>:<min>` | `600s` | Candidate passes 11-factor scan & all false-positive/exposure filters |
| `OPPORTUNITY_CANDIDATE_REJECTED` | `LOW` | `cand_rej:<sym>:<reason>` | `300s` | Candidate fails liquidity, noise/$R^2$, anti-chase, exposure, or regime check |
| `OPPORTUNITY_INVALIDATED` | `HIGH` | `cand_inv:<sym>:<id>` | `600s` | Active candidate invalidated by adverse regime, vol shock, outage, or floor breach |

### Stock Research Agent

| Event Type | Priority | Dedup Key Pattern | TTL | Emission Condition |
|---|---|---|---|---|
| `STOCK_RESEARCH_COMPLETED` | `NORMAL` | `res_ok:<cand_id>:init\|ref` | `600s` | Quantitative research dossier passes turnover/shock/sanity validation |
| `STOCK_RESEARCH_FAILED` | `NORMAL` | `res_fail:<cand_id>` | `600s` | Candidate fails deep research validation (`passed_research=False`) |
| `EVIDENCE_REQUESTED` | `HIGH` | `ev_req:<cand_id>:<strat>` | `300s` | Strategy requests confirmation refresh (`StockResearchAgent` fulfills once) |

### Loop D — Strategy Competition, Shadow Decisions & Reassessment

| Event Type | Priority | Dedup Key Pattern | TTL | Emission Condition |
|---|---|---|---|---|
| `STRATEGY_PROPOSAL_GENERATED` | `LOW` | `prop:<sym>:<strat>:<dos>` | `300s` | Emitted for each competing strategy evaluation (`PROPOSE_BUY`/`WAIT`/`REJECT`) |
| `STRATEGY_CHALLENGE_RAISED` | `NORMAL` | `chal:<sym>:<c>-><t>:<dos>` | `600s` | Cross-strategy challenge reduces target `adjusted_score` and confidence |
| `STRATEGY_HYPOTHESIS_WITHDRAWN` | `HIGH`/`NORMAL` | `withdraw:...` | `600s`/`900s` | Challenge collapse (`adjusted_score < 0.22`) or event/price invalidation |
| `TRADE_DECISION_PROPOSED` | `HIGH`/`NORMAL` | `dec:<decision_id>` | `900s` | Unified 25-field shadow `TradeDecisionRecord` (`BUY` or `REJECT`) |
| `REASSESSMENT_TRIGGERED` | `HIGH` | `reassess:<sym>:<reason>` | `600s` | Incoming MarketState / risk shift triggers active hypothesis reassessment |
| `SHADOW_OUTCOME_UPDATED` | `LOW` | `shadow:<id>:<bars>:<st>` | `300s` | Shadow MTM evaluation after Upstox delivery fees + slippage |

### Runtime Supervision & Bus Faults

| Event Type | Priority | Source Agent | Notes |
|---|---|---|---|
| `AGENT_HEARTBEAT` | `LOW` | supervisor / agent | Periodic operational liveness telemetry |
| `AGENT_ERROR` | `HIGH` | `event_bus` or failed loop name | Emitted on subscriber exception/timeout or supervised loop exception (never recurses if failed event is itself `AGENT_ERROR`) |
| `RUNTIME_STARTED` | `LOW` | `intelligence_runtime` | Lists sorted registered worker loop names |
| `RUNTIME_STOPPED` | `LOW` | `intelligence_runtime` | Emitted cleanly before bus drain on `stop()` |

---

## 4. `AsyncEventBus` Operational Semantics

1. **Pre-Publish Expiry Drop:** If `event.expires_at <= now`, `publish()` increments `stats.expired_dropped`, records row as `status="EXPIRED"`, and returns `False`.
2. **Sliding-Window Deduplication:** If `event.dedup_key` is non-empty and `dedup_window_seconds > 0`, checks both in-memory `_dedup_seen` cache and SQLite `has_recent_dedup_key()` (covering cross-restart dedup). Duplicates increment `stats.dedup_dropped` and return `False`.
3. **Write-Ahead Persistence Before Dispatch:** `enqueue_event(event)` writes `status="PENDING"` to SQLite WAL prior to pushing `(priority, seq, event)` onto `asyncio.PriorityQueue`.
4. **Crash / Restart Recovery:** `await bus.start(recover=True)` invokes `recover_pending()`, scanning `event_log WHERE status='PENDING' ORDER BY priority ASC, timestamp ASC`. Still-valid events are re-enqueued (`stats.recovered++`); past-TTL events are marked `EXPIRED`.
5. **Isolated Concurrent Subscriber Execution:** Matches exact `event.event_type` + wildcard `"*"` subscribers, running each via `asyncio.wait_for(..., timeout=handler_timeout_seconds)` inside `asyncio.gather(..., return_exceptions=True)`.
6. **Status Finalization & Dead-Lettering:**
   - All handlers succeed -> `status="DISPATCHED"`, `attempts=1`.
   - Subset fails -> `status="PARTIAL_ERROR"`, emits `AGENT_ERROR`.
   - Every handler fails -> `status="DEAD_LETTER"`, `stats.dead_lettered++`, emits `AGENT_ERROR`.

### SQLite `event_log` Schema (`database/store.py`)

```sql
CREATE TABLE IF NOT EXISTS event_log (
    event_id TEXT PRIMARY KEY,
    timestamp TEXT NOT NULL,
    event_type TEXT NOT NULL,
    source_agent TEXT NOT NULL,
    instrument TEXT NOT NULL,
    priority INTEGER NOT NULL,
    dedup_key TEXT NOT NULL,
    expires_at TEXT,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'DISPATCHED',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_event_status_prio ON event_log (status, priority, timestamp);
CREATE INDEX IF NOT EXISTS idx_event_dedup ON event_log (dedup_key, timestamp DESC);
```

### Phase 3 WAL Tables (`database/store.py`)
- `opportunity_candidates (candidate_id PRIMARY KEY, discovered_at, instrument, sector, status, composite_score, payload_json)`
- `stock_research_dossiers (dossier_id PRIMARY KEY, candidate_id, instrument, researched_at, passed_research, research_score, payload_json)`
- `strategy_competitions (competition_id PRIMARY KEY, timestamp, instrument, market_regime, winner_strategy, final_decision, payload_json)`
- `shadow_outcomes (decision_id PRIMARY KEY, instrument, strategy_selected, final_decision, decision_timestamp, evaluated_at, outcome_status, realized_net_return_pct, payload_json)`
