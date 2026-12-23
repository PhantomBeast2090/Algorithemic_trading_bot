# Evolving `MarketState` Specification

**Modules:** [`agents/market_state.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/market_state.py), [`database/store.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/database/store.py)

---

## 1. Purpose & Lifecycle

`MarketState` is a persistent, versioned belief state updated incrementally as new `MarketObservationBundle` snapshots and data-quality events arrive from Loop A. Rather than recomputing disconnected flags only when an execution script launches, every Loop B pass increments `state_version` and persists a full JSON snapshot to SQLite WAL (`market_state_snapshots`). On restart, `ContinuousMarketIntelligenceAgent` reloads the latest snapshot via `store.load_latest_market_state()`.

---

## 2. Probabilistic Regime Set (`PROBABILITY_REGIMES`)

`MarketState.regime_probabilities` always sums to `1.0` across 7 mutually exclusive states:

| Regime Identifier | Qualitative Meaning |
|---|---|
| `TRENDING_BULL` | Positive benchmark trend above SMA200/50, healthy/thrust breadth, calm/normal volatility |
| `HIGH_VOL_BULL` | Positive macro trend above SMA200 paired with expanding short-term realized volatility |
| `SIDEWAYS_RANGE` | Range-bound benchmark return (`abs(ret_21d_pct) <= 2.2%`) in normal volatility |
| `WEAKENING_TRANSITION` | Narrowing/deteriorating breadth or volatility expansion undermining uptrend |
| `RECOVERY_TRANSITION` | Benchmark below SMA200 showing sharp 21d rebound (`> 2.5%`) with expanding breadth (`> +3 pp`) |
| `CONFIRMED_BEAR` | Below SMA200 (`< -2%`), negative 6-month return, breadth deterioration, or vol/corr shock |
| `ABNORMAL` | Extreme shock volatility, correlation breakdown, washed-out breadth, deteriorating liquidity, or data outage |

---

## 3. Root `MarketState` Schema

| Field | Type | Default / Constraint | Description |
|---|---|---|---|
| `state_version` | `int` | Monotonic `>= 1` | Auto-incremented primary key assigned by `save_market_state()` |
| `updated_at` | `datetime` | UTC ISO timestamp | Observation timestamp (not mutated to stale defaults on replay) |
| `market_open` | `bool` | `False` | NSE session status from `LiveMarketDataHub.is_market_open()` |
| `primary_regime` | `str` | `"SIDEWAYS_RANGE"` | `argmax(regime_probabilities)` |
| `regime_probabilities` | `dict[str, float]` | Uniform `1/7` initially | Normalized posterior probabilities across `PROBABILITY_REGIMES` |
| `regime_confidence` | `float` | `[0.05, 0.99]` | `max_prob * (1.0 - data_quality.confidence_penalty)` |
| `regime_uncertainty` | `float` | `[0.0, 1.0]` | Normalized Shannon entropy `H(p) / ln(7)` |
| `benchmark` | `BenchmarkCondition` | — | Index price, 1d/5d/21d/126d returns, SMA50/SMA200 distances, trend label |
| `volatility` | `VolatilityState` | — | 10d/20d/63d annualized vol, 10/63 ratio, regime, CUSUM z-score, change-point flag |
| `breadth` | `BreadthCondition` | — | Advancers/decliners, AD ratio, % above SMA50/200, 21d winners %, state & delta |
| `sectors` | `list[SectorMetrics]` | sorted by rank `1..N` | Per-sector 5d/21d returns, 21d RS vs benchmark, constituent breadth, rank change |
| `leading_sectors` | `list[str]` | top 3 sector names | Strongest RS sectors |
| `lagging_sectors` | `list[str]` | bottom 3 sector names | Weakest RS sectors |
| `rotation_detected` | `bool` | `False` | True when top sector changes or any sector shifts `>= 3` ranks |
| `rotation_summary` | `str` | `""` | Human-readable leadership shift description |
| `correlation` | `CorrelationState` | — | 20d/63d mean pairwise equity correlation, delta, equity-gold correlation, regime |
| `liquidity` | `LiquidityState` | — | Universe median 5d/20d volume ratio, turnover ratio, thin-stock fraction, state |
| `recent_observations` | `list[MarketObservationNote]` | capped at last 20 entries | Timestamped structured diagnostic notes with supporting evidence |
| `unresolved_hypotheses` | `list[MarketHypothesis]` | capped at 6 active entries | Stateful `OPEN` market hypotheses carrying explicit invalidation criteria |
| `data_quality` | `DataQualitySummary` | — | Active source, health status, `fresh_ratio`, `confidence_penalty`, rejected lists |

---

## 4. Nested Sub-Schemas

- **`BenchmarkCondition`:** `symbol`, `last_price`, `ret_1d_pct`, `ret_5d_pct`, `ret_21d_pct`, `ret_126d_pct`, `dist_sma50_pct`, `dist_sma200_pct`, `trend_state` (`STRONG_UP | UP | NEUTRAL | WEAK | DOWN`).
- **`VolatilityState`:** `vol_10d`, `vol_20d`, `vol_63d`, `vol_ratio_10_63`, `regime` (`CONTRACTING | NORMAL | EXPANDING | SHOCK`), `cusum_score`, `change_point_detected`.
- **`BreadthCondition`:** `advancers`, `decliners`, `unchanged`, `adv_dec_ratio`, `pct_above_sma50`, `pct_above_sma200`, `pct_positive_21d`, `breadth_state` (`THRUST | HEALTHY | NARROWING | DETERIORATING | WASHED_OUT`), `breadth_delta_pct`.
- **`SectorMetrics`:** `sector`, `source_symbol`, `ret_5d_pct`, `ret_21d_pct`, `rs_vs_benchmark_21d_pct`, `breadth_pct`, `rank`, `prev_rank`, `rank_change`.
- **`CorrelationState`:** `avg_pairwise_corr_20d`, `avg_pairwise_corr_63d`, `corr_delta`, `equity_gold_corr_20d`, `regime` (`DISPERSED | NORMAL | ELEVATED | BREAKDOWN_SPIKE`).
- **`LiquidityState`:** `volume_ratio_5_20`, `median_turnover_ratio`, `low_liquidity_fraction`, `state` (`EXPANDING | NORMAL | THINNING | DETERIORATING`).
- **`MarketObservationNote`:** `timestamp`, `category`, `summary`, `confidence`, `evidence`.
- **`MarketHypothesis`:** `hypothesis_id`, `created_at`, `updated_at`, `statement`, `supporting_evidence`, `invalidation_condition`, `confidence`, `status` (`OPEN | CONFIRMED | INVALIDATED`).
- **`DataQualitySummary`:** `source`, `health_status` (`HEALTHY | DEGRADED | OUTAGE`), `fresh_ratio`, `confidence_penalty`, `stale_symbols`, `missing_symbols`.

---

## 5. Persistence & Serialization Guarantees

- Every numeric `to_dict()` field passes `_finite()` (`math.isfinite`) to prevent `NaN`/`Infinity` corruption, and `to_json()` enforces `json.dumps(..., allow_nan=False)`.
- Stored in SQLite table `market_state_snapshots`:
  `state_version INTEGER PRIMARY KEY AUTOINCREMENT, updated_at TEXT NOT NULL, primary_regime TEXT NOT NULL, confidence REAL NOT NULL, payload_json TEXT NOT NULL`.
- `SQLiteKnowledgeStore.load_latest_market_state()` and `market_state_history(limit=30)` round-trip full typed `MarketState` instances deterministically.
