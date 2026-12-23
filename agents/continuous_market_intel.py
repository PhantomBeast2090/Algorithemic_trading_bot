"""Loop B: Continuous Market Intelligence Agent maintaining evolving MarketState.

Deterministically analyses macro trend, realized volatility & CUSUM change-points,
market breadth, NSE sector strength & rotation, cross-asset correlations, liquidity,
probabilistic regime posteriors, anomalies, and hypotheses as observations arrive.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import uuid4

import numpy as np

from agents._quant_helpers import efficiency_ratio, log_trend_r2
from agents.contracts import EventEnvelope
from agents.market_state import (
    PROBABILITY_REGIMES,
    BenchmarkCondition,
    BreadthCondition,
    CorrelationState,
    DataQualitySummary,
    LiquidityState,
    MarketHypothesis,
    MarketObservationNote,
    MarketState,
    SectorMetrics,
    VolatilityState,
)
from agents.structural_policy import RegimePolicyConfig
from backend.marketdata.hub import MarketObservationBundle
from backend.marketdata.models import Candle
from backend.runtime.bus import AsyncEventBus
from backend.runtime.events import EventPriority, EventType, build_event
from database.store import SQLiteKnowledgeStore
from strategies.portfolio.base import NSE_SYMBOL_TO_SECTOR


def _pct_change(closes: list[float], lookback: int) -> float:
    if len(closes) <= lookback or closes[-(lookback + 1)] <= 0:
        return 0.0
    return (closes[-1] / closes[-(lookback + 1)] - 1.0) * 100.0


def _sma(closes: list[float], period: int) -> float | None:
    if len(closes) < period or period <= 0:
        return None
    return float(sum(closes[-period:]) / period)


def _series_with_live(candles: list[Candle], live_price: float | None) -> list[float]:
    closes = [float(c.close) for c in candles if math.isfinite(c.close) and c.close > 0]
    if (
        live_price is not None
        and math.isfinite(live_price)
        and live_price > 0
        and (not closes or abs(live_price - closes[-1]) / closes[-1] > 1e-6)
    ):
        closes.append(float(live_price))
    return closes


def _softmax(scores: dict[str, float]) -> dict[str, float]:
    max_s = max(scores.values())
    exps = {k: math.exp(max(-40.0, min(40.0, v - max_s))) for k, v in scores.items()}
    tot = sum(exps.values()) or 1.0
    return {k: v / tot for k, v in exps.items()}


class ContinuousMarketIntelligenceAgent:
    """Continuously updates ``MarketState`` from Loop A bundles and emits delta events."""

    name = "loop_b_market_intelligence"

    def __init__(
        self,
        *,
        bus: AsyncEventBus,
        store: SQLiteKnowledgeStore | None = None,
        regime_policy: RegimePolicyConfig | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._bus = bus
        self._store = store or bus.store
        self._regime_policy = regime_policy or RegimePolicyConfig(enabled=False)
        self._now_fn = now_fn or (lambda: datetime.now(UTC))
        self._state: MarketState | None = (
            self._store.load_latest_market_state() if self._store is not None else None
        )
        self._events_processed = 0

    @property
    def current_state(self) -> MarketState | None:
        return self._state

    def register_subscriptions(self) -> None:
        self._bus.subscribe(EventType.MARKET_SNAPSHOT_READY, self.on_event)
        self._bus.subscribe(EventType.DATA_SOURCE_DEGRADED, self.on_event)

    async def on_event(self, event: EventEnvelope) -> None:
        """Handle Loop A snapshot and feed-degradation events."""
        self._events_processed += 1
        if event.event_type == EventType.DATA_SOURCE_DEGRADED.value:
            await self._handle_data_degraded(event)
            return

        bundle = event.payload.get("bundle")
        if not isinstance(bundle, MarketObservationBundle):
            return
        await self.process_bundle(bundle)

    async def _handle_data_degraded(self, event: EventEnvelope) -> None:
        if self._state is None:
            return
        prev = self._state
        fresh_ratio = float(event.payload.get("fresh_ratio", 0.0) or 0.0)
        status = str(event.payload.get("status", "DEGRADED"))
        penalty = max(0.15, 1.0 - fresh_ratio)
        prev.data_quality = DataQualitySummary(
            source=str(event.payload.get("provider", prev.data_quality.source)),
            health_status=status,
            fresh_ratio=fresh_ratio,
            confidence_penalty=min(0.85, penalty),
            stale_symbols=prev.data_quality.stale_symbols,
            missing_symbols=prev.data_quality.missing_symbols,
        )
        prev.regime_confidence = round(max(0.05, prev.regime_confidence * (1.0 - penalty * 0.5)), 4)
        prev.updated_at = self._now_fn()
        prev.recent_observations = (
            prev.recent_observations
            + [
                MarketObservationNote(
                    timestamp=prev.updated_at.isoformat(),
                    category="DATA_QUALITY",
                    summary=f"Feed degraded ({status}, fresh_ratio={fresh_ratio:.1%}).",
                    confidence=0.95,
                    evidence=dict(event.payload),
                )
            ]
        )[-20:]
        if self._store is not None:
            self._store.save_market_state(prev)

    # -- Deterministic Quantitative Estimators -------------------------
    def _analyze_benchmark(self, bundle: MarketObservationBundle) -> BenchmarkCondition:
        closes = _series_with_live(bundle.benchmark_candles, bundle.benchmark_live_price)
        if not closes:
            return BenchmarkCondition(symbol=bundle.benchmark_symbol, trend_state="NEUTRAL")

        last_px = closes[-1]
        r1 = _pct_change(closes, 1)
        r5 = _pct_change(closes, 5)
        r21 = _pct_change(closes, 21)
        r126 = _pct_change(closes, 126)
        s50 = _sma(closes, 50)
        s200 = _sma(closes, 200)
        d50 = ((last_px / s50) - 1.0) * 100.0 if s50 and s50 > 0 else 0.0
        d200 = ((last_px / s200) - 1.0) * 100.0 if s200 and s200 > 0 else 0.0

        if d200 > 2.0 and d50 > 0.5 and r21 > 1.0:
            trend = "STRONG_UP"
        elif d200 >= 0.0 and r21 >= -0.5:
            trend = "UP"
        elif d200 < -3.0 and r21 < -2.0:
            trend = "DOWN"
        elif d50 < -1.0 or r21 < -1.0:
            trend = "WEAK"
        else:
            trend = "NEUTRAL"

        return BenchmarkCondition(
            symbol=bundle.benchmark_symbol,
            last_price=last_px,
            ret_1d_pct=r1,
            ret_5d_pct=r5,
            ret_21d_pct=r21,
            ret_126d_pct=r126,
            dist_sma50_pct=d50,
            dist_sma200_pct=d200,
            trend_state=trend,
        )

    @staticmethod
    def _analyze_volatility(closes: list[float]) -> VolatilityState:
        if len(closes) < 25:
            return VolatilityState()
        arr = np.asarray(closes, dtype=float)
        rets = np.diff(arr) / arr[:-1]
        rets = rets[np.isfinite(rets)]
        if len(rets) < 20:
            return VolatilityState()

        def _ann_vol(n: int) -> float:
            sub = rets[-n:] if len(rets) >= n else rets
            return float(np.std(sub, ddof=1) * math.sqrt(252.0)) if len(sub) >= 2 else 0.0

        v10 = _ann_vol(10)
        v20 = _ann_vol(20)
        v63 = _ann_vol(63)
        base_vol = v63 if v63 > 1e-6 else (v20 if v20 > 1e-6 else 0.15)
        ratio = v10 / base_vol if base_vol > 0 else 1.0

        # Two-sided change-point CUSUM z-score on trailing 10d squared return energy vs 63d norm.
        ref = rets[-min(len(rets), 63) :]
        sq_ref = ref**2
        mean_sq = float(np.mean(sq_ref))
        std_sq = float(np.std(sq_ref, ddof=1)) if len(sq_ref) > 2 else 1e-8
        se_sq = max(1e-8, std_sq / math.sqrt(min(10, len(sq_ref))))
        recent_sq = float(np.mean((rets[-10:]) ** 2))
        cusum_z = (recent_sq - mean_sq) / se_sq

        cp_detected = abs(cusum_z) >= 2.2
        if v20 >= 0.28 or ratio >= 1.75:
            regime = "SHOCK"
        elif ratio >= 1.30 or (cusum_z >= 2.2 and ratio > 1.12):
            regime = "EXPANDING"
        elif ratio <= 0.72 or (cusum_z <= -2.0 and ratio < 0.85):
            regime = "CONTRACTING"
        else:
            regime = "NORMAL"

        return VolatilityState(
            vol_10d=v10,
            vol_20d=v20,
            vol_63d=v63,
            vol_ratio_10_63=ratio,
            regime=regime,
            cusum_score=cusum_z,
            change_point_detected=cp_detected,
        )

    @staticmethod
    def _analyze_breadth(
        bundle: MarketObservationBundle, prev_state: MarketState | None
    ) -> BreadthCondition:
        adv = dec = unch = 0
        above50 = tot50 = above200 = tot200 = pos21 = tot21 = 0
        valid_marks = bundle.quote_batch.valid_marks

        for sym, candles in bundle.universe_candles.items():
            closes = _series_with_live(candles, valid_marks.get(sym))
            if len(closes) < 2:
                continue
            chg = closes[-1] - closes[-2]
            if chg > 1e-6:
                adv += 1
            elif chg < -1e-6:
                dec += 1
            else:
                unch += 1

            s50 = _sma(closes, 50)
            if s50 is not None:
                tot50 += 1
                if closes[-1] > s50:
                    above50 += 1
            s200 = _sma(closes, 200)
            if s200 is not None:
                tot200 += 1
                if closes[-1] > s200:
                    above200 += 1
            if len(closes) > 21 and closes[-22] > 0:
                tot21 += 1
                if closes[-1] > closes[-22]:
                    pos21 += 1

        pct50 = (above50 / tot50 * 100.0) if tot50 > 0 else 50.0
        pct200 = (above200 / tot200 * 100.0) if tot200 > 0 else 50.0
        pct21 = (pos21 / tot21 * 100.0) if tot21 > 0 else 50.0
        tot_ad = adv + dec
        ad_ratio = (adv / dec) if dec > 0 else (float(adv) if adv > 0 else 1.0)
        adv_frac = (adv / tot_ad * 100.0) if tot_ad > 0 else 50.0
        prev_pct50 = prev_state.breadth.pct_above_sma50 if prev_state is not None else pct50
        delta = pct50 - prev_pct50

        if tot_ad > 0 and adv_frac <= 15.0:
            b_state = "WASHED_OUT"
        elif pct50 < 35.0 or (delta <= -8.0 and pct50 < 55.0):
            b_state = "DETERIORATING"
        elif pct50 >= 75.0 and adv_frac >= 65.0:
            b_state = "THRUST"
        elif pct50 >= 55.0:
            b_state = "HEALTHY"
        else:
            b_state = "NARROWING"

        return BreadthCondition(
            advancers=adv,
            decliners=dec,
            unchanged=unch,
            adv_dec_ratio=ad_ratio,
            pct_above_sma50=pct50,
            pct_above_sma200=pct200,
            pct_positive_21d=pct21,
            breadth_state=b_state,
            breadth_delta_pct=delta,
        )

    @staticmethod
    def _analyze_sectors(
        bundle: MarketObservationBundle,
        bench_ret_21d: float,
        prev_state: MarketState | None,
    ) -> tuple[list[SectorMetrics], list[str], list[str], bool, str]:
        valid_marks = bundle.quote_batch.valid_marks
        constituent_by_sector: dict[str, list[tuple[float, float]]] = defaultdict(list)

        for sym, candles in bundle.universe_candles.items():
            sec = NSE_SYMBOL_TO_SECTOR.get(sym)
            if not sec or sec == "GOLD_ETF":
                continue
            closes = _series_with_live(candles, valid_marks.get(sym))
            if len(closes) >= 22:
                constituent_by_sector[sec].append((_pct_change(closes, 5), _pct_change(closes, 21)))

        prev_ranks = (
            {s.sector: s.rank for s in prev_state.sectors} if prev_state is not None else {}
        )

        raw_rows: list[tuple[str, str, float, float, float, float]] = []
        all_sectors = sorted(set(bundle.sector_index_candles) | set(constituent_by_sector))
        for sec in all_sectors:
            idx_bars = bundle.sector_index_candles.get(sec)
            c_stats = constituent_by_sector.get(sec, [])
            breadth_sec = (
                sum(1 for _, r21 in c_stats if r21 > 0) / len(c_stats) * 100.0 if c_stats else 50.0
            )
            if idx_bars and len(idx_bars) >= 22:
                closes = [float(b.close) for b in idx_bars if b.close > 0]
                r5 = _pct_change(closes, 5)
                r21 = _pct_change(closes, 21)
                src_sym = idx_bars[0].instrument_token
            elif c_stats:
                r5 = sum(x[0] for x in c_stats) / len(c_stats)
                r21 = sum(x[1] for x in c_stats) / len(c_stats)
                src_sym = f"{len(c_stats)}_constituents"
            else:
                continue
            raw_rows.append((sec, src_sym, r5, r21, r21 - bench_ret_21d, breadth_sec))

        raw_rows.sort(key=lambda item: (-item[4], item[0]))
        metrics: list[SectorMetrics] = []
        rotations: list[str] = []
        for idx, (sec, src_sym, r5, r21, rs, br) in enumerate(raw_rows, start=1):
            prev_rk = prev_ranks.get(sec)
            rk_chg = (prev_rk - idx) if prev_rk is not None else 0
            if abs(rk_chg) >= 3:
                rotations.append(f"{sec}({prev_rk}->{idx})")
            metrics.append(
                SectorMetrics(
                    sector=sec,
                    source_symbol=src_sym,
                    ret_5d_pct=r5,
                    ret_21d_pct=r21,
                    rs_vs_benchmark_21d_pct=rs,
                    breadth_pct=br,
                    rank=idx,
                    prev_rank=prev_rk,
                    rank_change=rk_chg,
                )
            )

        leaders = [m.sector for m in metrics[:3]]
        laggards = [m.sector for m in metrics[-3:]] if len(metrics) >= 3 else []
        prev_top = (
            prev_state.leading_sectors[0] if (prev_state and prev_state.leading_sectors) else ""
        )
        leader_changed = bool(prev_top and leaders and leaders[0] != prev_top)
        rotation_detected = bool(leader_changed or rotations)
        rot_summary = ""
        if leader_changed:
            rot_summary = f"Leadership shifted {prev_top}->{leaders[0]}"
        elif rotations:
            rot_summary = f"Rank shifts: {', '.join(rotations)}"

        return metrics, leaders, laggards, rotation_detected, rot_summary

    @staticmethod
    def _analyze_correlation(bundle: MarketObservationBundle) -> CorrelationState:
        ret_series: list[np.ndarray] = []
        min_len = 63
        for candles in bundle.universe_candles.values():
            closes = [float(c.close) for c in candles if c.close > 0]
            if len(closes) < min_len + 1:
                continue
            arr = np.asarray(closes[-(min_len + 1) :], dtype=float)
            rets = np.diff(arr) / arr[:-1]
            if np.all(np.isfinite(rets)) and np.std(rets[-20:]) > 0 and np.std(rets) > 0:
                ret_series.append(rets)
            if len(ret_series) >= 20:
                break

        def _mean_offdiag_corr(mat: np.ndarray) -> float:
            if mat.shape[0] < 2:
                return 0.0
            cm = np.corrcoef(mat)
            cm = np.nan_to_num(cm, nan=0.0)
            n = cm.shape[0]
            mask = ~np.eye(n, dtype=bool)
            return float(np.mean(cm[mask]))

        if len(ret_series) < 3:
            return CorrelationState()

        mat63 = np.vstack(ret_series)
        c63 = _mean_offdiag_corr(mat63)
        c20 = _mean_offdiag_corr(mat63[:, -20:])
        delta = c20 - c63

        eq_gold_corr = 0.0
        gold_c = [float(c.close) for c in bundle.safe_haven_candles if c.close > 0]
        bench_c = [float(c.close) for c in bundle.benchmark_candles if c.close > 0]
        if len(gold_c) >= 21 and len(bench_c) >= 21:
            gb = np.diff(np.asarray(bench_c[-21:], dtype=float)) / np.asarray(
                bench_c[-21:-1], dtype=float
            )
            gg = np.diff(np.asarray(gold_c[-21:], dtype=float)) / np.asarray(
                gold_c[-21:-1], dtype=float
            )
            if np.std(gb) > 0 and np.std(gg) > 0:
                eq_gold_corr = float(np.corrcoef(gb, gg)[0, 1])

        if c20 >= 0.65 or delta >= 0.20 or abs(delta) >= 0.25:
            regime = "BREAKDOWN_SPIKE"
        elif c20 >= 0.45:
            regime = "ELEVATED"
        elif c20 <= 0.18:
            regime = "DISPERSED"
        else:
            regime = "NORMAL"

        return CorrelationState(
            avg_pairwise_corr_20d=c20,
            avg_pairwise_corr_63d=c63,
            corr_delta=delta,
            equity_gold_corr_20d=eq_gold_corr,
            regime=regime,
        )

    @staticmethod
    def _analyze_liquidity(bundle: MarketObservationBundle) -> LiquidityState:
        vol_ratios: list[float] = []
        turn_ratios: list[float] = []
        low_liq_count = 0
        evaluated = 0

        for sym, candles in bundle.universe_candles.items():
            if len(candles) < 20:
                continue
            vols = [float(c.volume) for c in candles[-20:]]
            closes = [float(c.close) for c in candles[-20:]]
            v20 = sum(vols) / 20.0
            v5 = sum(vols[-5:]) / 5.0
            t20 = sum(v * p for v, p in zip(vols, closes, strict=True)) / 20.0
            t5 = sum(v * p for v, p in zip(vols[-5:], closes[-5:], strict=True)) / 5.0

            live_vol = bundle.quote_batch.volumes.get(sym)
            latest_v = float(live_vol) if live_vol is not None and live_vol > 0 else vols[-1]
            evaluated += 1
            if v20 <= 0 or latest_v <= 0 or (v5 / max(v20, 1.0)) < 0.45:
                low_liq_count += 1
            if v20 > 0:
                vol_ratios.append(v5 / v20)
            if t20 > 0:
                turn_ratios.append(t5 / t20)

        vr = float(np.median(vol_ratios)) if vol_ratios else 1.0
        tr = float(np.median(turn_ratios)) if turn_ratios else 1.0
        low_frac = (low_liq_count / evaluated) if evaluated > 0 else 0.0

        if vr <= 0.55 or low_frac >= 0.40:
            state = "DETERIORATING"
        elif vr <= 0.78 or low_frac >= 0.25:
            state = "THINNING"
        elif vr >= 1.25:
            state = "EXPANDING"
        else:
            state = "NORMAL"

        return LiquidityState(
            volume_ratio_5_20=vr,
            median_turnover_ratio=tr,
            low_liquidity_fraction=low_frac,
            state=state,
        )

    @staticmethod
    def _classify_market_substate(
        bench: BenchmarkCondition,
        vol: VolatilityState,
        breadth: BreadthCondition,
        corr: CorrelationState,
        *,
        trend_persistence: float,
        sector_dispersion_pct: float,
    ) -> tuple[str, bool]:
        """Distinguish 7 nuanced macro/participation substates without lookahead."""
        if (
            bench.dist_sma200_pct < -1.5
            and (bench.ret_126d_pct < 0.0 or breadth.pct_above_sma50 < 35.0)
        ) or (vol.regime == "SHOCK" and bench.ret_21d_pct < -2.0):
            return "CONFIRMED_BEAR", False

        if (
            (vol.vol_20d >= 0.18 or vol.regime in {"EXPANDING", "SHOCK"})
            and bench.ret_21d_pct > 1.5
            and breadth.breadth_delta_pct >= 3.0
        ):
            return "VOLATILITY_DRIVEN_RECOVERY", breadth.pct_above_sma50 >= 45.0

        if bench.dist_sma200_pct >= 0.0 and (
            bench.dist_sma50_pct <= 0.0
            or bench.ret_21d_pct < -0.5
            or breadth.breadth_delta_pct <= -6.0
            or breadth.pct_above_sma50 < 48.0
        ):
            return "WEAKENING_BULL", False

        if (
            bench.dist_sma200_pct > 0.0
            and bench.ret_21d_pct > 0.5
            and (breadth.pct_above_sma50 < 55.0 or breadth.pct_positive_21d < 48.0)
        ):
            return "NARROW_PARTICIPATION_RALLY", False

        if (
            bench.dist_sma200_pct >= -1.0
            and sector_dispersion_pct >= 3.8
            and corr.avg_pairwise_corr_20d < 0.35
            and 45.0 <= breadth.pct_above_sma50 < 68.0
        ):
            return "ROTATIONAL_MARKET", True

        if (
            bench.dist_sma200_pct > 0.0
            and abs(bench.ret_21d_pct) <= 2.5
            and trend_persistence < 0.35
        ):
            return "CHOPPY_BULL", breadth.pct_above_sma50 >= 55.0

        if (
            bench.dist_sma200_pct > 1.0
            and bench.dist_sma50_pct > 0.5
            and bench.ret_21d_pct > 0.5
            and breadth.pct_above_sma50 >= 60.0
            and vol.regime != "SHOCK"
        ):
            return "HEALTHY_DIRECTIONAL_BULL", True

        return "CHOPPY_BULL" if bench.dist_sma200_pct > 0.0 else "CONFIRMED_BEAR", (
            breadth.pct_above_sma50 >= 55.0
        )

    @staticmethod
    def _compute_regime_probabilities(
        bench: BenchmarkCondition,
        vol: VolatilityState,
        breadth: BreadthCondition,
        corr: CorrelationState,
        liq: LiquidityState,
        dq: DataQualitySummary,
        prev_state: MarketState | None,
        *,
        regime_policy: RegimePolicyConfig | None = None,
        regime_substate: str = "STANDARD",
        trend_persistence: float = 0.5,
        sector_dispersion_pct: float = 0.0,
    ) -> tuple[str, dict[str, float], float, float]:
        # Deterministic structured evidence log-scores per regime.
        scores: dict[str, float] = dict.fromkeys(PROBABILITY_REGIMES, 0.0)
        pol = regime_policy if regime_policy and regime_policy.enabled else None

        if pol is None:
            if bench.dist_sma200_pct > 1.0 and bench.ret_21d_pct > 0.5:
                scores["TRENDING_BULL"] += 2.2
                scores["HIGH_VOL_BULL"] += 0.9
            if breadth.breadth_state in {"HEALTHY", "THRUST"}:
                scores["TRENDING_BULL"] += 1.4
                scores["RECOVERY_TRANSITION"] += 0.5
            if vol.regime in {"NORMAL", "CONTRACTING"} and bench.trend_state in {"STRONG_UP", "UP"}:
                scores["TRENDING_BULL"] += 1.2

            if vol.regime == "EXPANDING":
                scores["HIGH_VOL_BULL"] += 1.8 if bench.dist_sma200_pct > 0 else 0.6
                scores["WEAKENING_TRANSITION"] += 1.2
            if (
                vol.regime == "SHOCK"
                or bench.ret_1d_pct <= -2.8
                or corr.regime == "BREAKDOWN_SPIKE"
            ):
                scores["CONFIRMED_BEAR"] += 2.1
                scores["ABNORMAL"] += 1.2

            if bench.dist_sma200_pct < -2.0 and bench.ret_126d_pct < -2.0:
                scores["CONFIRMED_BEAR"] += 2.6
            if breadth.breadth_state in {"DETERIORATING", "WASHED_OUT"}:
                scores["WEAKENING_TRANSITION"] += 1.7
                scores["CONFIRMED_BEAR"] += 1.3
                if breadth.breadth_state == "WASHED_OUT":
                    scores["ABNORMAL"] += 1.5

            if (
                bench.dist_sma200_pct < 0
                and bench.ret_21d_pct > 2.5
                and breadth.breadth_delta_pct > 3
            ):
                scores["RECOVERY_TRANSITION"] += 2.4

            if abs(bench.ret_21d_pct) <= 2.2 and vol.regime == "NORMAL":
                scores["SIDEWAYS_RANGE"] += 1.9

            if liq.state == "DETERIORATING" or dq.health_status == "OUTAGE":
                scores["ABNORMAL"] += 2.5
        else:
            # Phase 3.6: Separate healthy broad bull from choppy, narrowing, or rotational markets.
            if regime_substate == "HEALTHY_DIRECTIONAL_BULL":
                scores["TRENDING_BULL"] += 3.2
                if trend_persistence >= 0.45:
                    scores["TRENDING_BULL"] += 0.8
            elif regime_substate == "CHOPPY_BULL":
                scores["SIDEWAYS_RANGE"] += 2.5
                scores["TRENDING_BULL"] += 0.7
            elif regime_substate == "ROTATIONAL_MARKET":
                scores["SIDEWAYS_RANGE"] += 2.3
                if sector_dispersion_pct >= 4.0:
                    scores["SIDEWAYS_RANGE"] += 0.6
                scores["TRENDING_BULL"] += 0.8
            elif regime_substate == "NARROW_PARTICIPATION_RALLY":
                scores["WEAKENING_TRANSITION"] += 2.4
                scores["SIDEWAYS_RANGE"] += 1.4
            elif regime_substate == "WEAKENING_BULL":
                scores["WEAKENING_TRANSITION"] += 3.1
                scores["SIDEWAYS_RANGE"] += 1.1
            elif regime_substate == "VOLATILITY_DRIVEN_RECOVERY":
                scores["RECOVERY_TRANSITION"] += 3.2
                if bench.dist_sma200_pct > 0:
                    scores["HIGH_VOL_BULL"] += 1.6
            elif regime_substate == "CONFIRMED_BEAR":
                scores["CONFIRMED_BEAR"] += 3.4

            if vol.regime == "EXPANDING":
                scores["HIGH_VOL_BULL"] += 1.7 if bench.dist_sma200_pct > 0 else 0.4
                scores["WEAKENING_TRANSITION"] += 1.1
            if (
                vol.regime == "SHOCK"
                or bench.ret_1d_pct <= -2.8
                or corr.regime == "BREAKDOWN_SPIKE"
            ):
                scores["CONFIRMED_BEAR"] += 1.9
                scores["ABNORMAL"] += 1.2
            if breadth.breadth_state == "WASHED_OUT":
                scores["ABNORMAL"] += 1.6
            if liq.state == "DETERIORATING" or dq.health_status == "OUTAGE":
                scores["ABNORMAL"] += 2.8

        instant_probs = _softmax(scores)
        prior_w = 0.35
        if pol is not None:
            stress_event = (
                vol.regime == "SHOCK"
                or breadth.breadth_state in {"DETERIORATING", "WASHED_OUT"}
                or corr.regime == "BREAKDOWN_SPIKE"
                or (
                    prev_state is not None
                    and (prev_state.benchmark.dist_sma50_pct > 0) != (bench.dist_sma50_pct > 0)
                )
            )
            prior_w = (
                0.0 if (pol.instant_override_on_stress and stress_event) else pol.ema_prior_weight
            )

        if prev_state is not None and prev_state.regime_probabilities and prior_w > 0.0:
            blended: dict[str, float] = {}
            for r in PROBABILITY_REGIMES:
                blended[r] = (1.0 - prior_w) * instant_probs[
                    r
                ] + prior_w * prev_state.regime_probabilities.get(r, instant_probs[r])
            tot = sum(blended.values()) or 1.0
            probs = {r: blended[r] / tot for r in PROBABILITY_REGIMES}
        else:
            probs = instant_probs

        primary = max(probs, key=lambda k: probs[k])
        max_p = probs[primary]
        entropy = -sum(p * math.log(max(p, 1e-12)) for p in probs.values())
        norm_unc = min(1.0, entropy / math.log(len(probs)))
        confidence = max(0.05, min(0.99, max_p * (1.0 - dq.confidence_penalty)))
        return primary, probs, confidence, norm_unc

    @staticmethod
    def _evolve_hypotheses(
        now: datetime,
        vol: VolatilityState,
        breadth: BreadthCondition,
        corr: CorrelationState,
        liq: LiquidityState,
        rot_detected: bool,
        rot_summary: str,
        prev_state: MarketState | None,
    ) -> list[MarketHypothesis]:
        now_iso = now.isoformat()
        existing = (
            {h.statement: h for h in prev_state.unresolved_hypotheses}
            if prev_state is not None
            else {}
        )
        active: list[MarketHypothesis] = []

        def _upsert(statement: str, evidence: list[str], invalidation: str, conf: float) -> None:
            prior = existing.get(statement)
            active.append(
                MarketHypothesis(
                    hypothesis_id=prior.hypothesis_id if prior else f"hyp-{uuid4().hex[:8]}",
                    created_at=prior.created_at if prior else now_iso,
                    updated_at=now_iso,
                    statement=statement,
                    supporting_evidence=evidence,
                    invalidation_condition=invalidation,
                    confidence=round(conf, 3),
                    status="OPEN",
                )
            )

        if vol.regime in {"EXPANDING", "SHOCK"}:
            _upsert(
                "Elevated short-term realized volatility threatens trend breakouts.",
                [f"vol_ratio={vol.vol_ratio_10_63:.2f}", f"cusum_z={vol.cusum_score:+.2f}"],
                "vol_ratio < 1.05 and cusum_z < 1.0",
                min(0.95, 0.55 + 0.1 * abs(vol.cusum_score)),
            )
        if breadth.breadth_state in {"DETERIORATING", "WASHED_OUT", "NARROWING"}:
            _upsert(
                "Narrowing market breadth increases risk of index pullback or false breakouts.",
                [
                    f"pct_above_sma50={breadth.pct_above_sma50:.1f}%",
                    f"adv_dec={breadth.advancers}/{breadth.decliners}",
                ],
                "pct_above_sma50 >= 60% and adv_dec_ratio >= 1.4",
                0.72 if breadth.breadth_state == "DETERIORATING" else 0.58,
            )
        if rot_detected and rot_summary:
            _upsert(
                f"Active sector leadership shift underway ({rot_summary}).",
                [rot_summary],
                "Top sector ranking stabilizes for 5+ observations",
                0.68,
            )
        if corr.regime == "BREAKDOWN_SPIKE":
            _upsert(
                "Cross-asset correlation spike reduces single-stock diversification benefit.",
                [
                    f"corr_20d={corr.avg_pairwise_corr_20d:.2f}",
                    f"delta={corr.corr_delta:+.2f}",
                ],
                "avg_pairwise_corr_20d < 0.45",
                0.76,
            )
        if liq.state in {"THINNING", "DETERIORATING"}:
            _upsert(
                "Thinning market liquidity increases expected slippage cost.",
                [f"vol_ratio_5_20={liq.volume_ratio_5_20:.2f}"],
                "vol_ratio_5_20 >= 0.90",
                0.65,
            )
        return active[:6]

    # -- Full Processing Cycle -----------------------------------------
    async def process_bundle(self, bundle: MarketObservationBundle) -> MarketState:
        """Evolve ``MarketState`` from ``bundle``, persist snapshot, and emit events."""
        prev = self._state
        now = bundle.timestamp

        bench = self._analyze_benchmark(bundle)
        bench_series = _series_with_live(bundle.benchmark_candles, bundle.benchmark_live_price)
        vol = self._analyze_volatility(bench_series)
        breadth = self._analyze_breadth(bundle, prev)
        sectors, leaders, laggards, rot_detected, rot_summary = self._analyze_sectors(
            bundle, bench.ret_21d_pct, prev
        )
        corr = self._analyze_correlation(bundle)
        liq = self._analyze_liquidity(bundle)

        stale_syms = sorted(
            s for s, r in bundle.quote_batch.rejected.items() if r.startswith("stale_data")
        )
        missing_syms = sorted(
            s for s, r in bundle.quote_batch.rejected.items() if not r.startswith("stale_data")
        )
        dq = DataQualitySummary(
            source=bundle.health.provider,
            health_status=bundle.health.status,
            fresh_ratio=bundle.health.fresh_ratio,
            confidence_penalty=(
                0.0
                if bundle.health.status == "HEALTHY"
                else min(0.80, max(0.20, 1.0 - bundle.health.fresh_ratio))
            ),
            stale_symbols=stale_syms,
            missing_symbols=missing_syms,
        )

        b_r2, _ = log_trend_r2(bench_series, 63)
        b_eff = efficiency_ratio(bench_series, 20)
        trend_pers = round(0.55 * b_r2 + 0.45 * b_eff, 4)
        sec_rs_vals = [s.rs_vs_benchmark_21d_pct for s in sectors]
        sec_disp = float(np.std(sec_rs_vals)) if len(sec_rs_vals) >= 3 else 0.0
        substate, part_ok = self._classify_market_substate(
            bench,
            vol,
            breadth,
            corr,
            trend_persistence=trend_pers,
            sector_dispersion_pct=sec_disp,
        )
        if not self._regime_policy.enabled:
            substate = "STANDARD"

        primary, probs, conf, unc = self._compute_regime_probabilities(
            bench,
            vol,
            breadth,
            corr,
            liq,
            dq,
            prev,
            regime_policy=self._regime_policy,
            regime_substate=substate,
            trend_persistence=trend_pers,
            sector_dispersion_pct=sec_disp,
        )

        anomaly_reasons: list[str] = []
        if abs(bench.ret_1d_pct) >= 3.0:
            anomaly_reasons.append(f"extreme_index_move:{bench.ret_1d_pct:+.2f}%")
        if breadth.breadth_state == "WASHED_OUT":
            anomaly_reasons.append(f"breadth_washout:{breadth.advancers}/{breadth.decliners}")
        if vol.regime == "SHOCK":
            anomaly_reasons.append(f"vol_shock:{vol.vol_20d:.1%}")

        observations = list(prev.recent_observations) if prev is not None else []
        observations.append(
            MarketObservationNote(
                timestamp=now.isoformat(),
                category="REGIME_OBSERVATION",
                summary=(
                    f"{primary} (conf={conf:.0%}), Nifty={bench.ret_21d_pct:+.1f}%/21d, "
                    f"vol20={vol.vol_20d:.1%}, breadth>50={breadth.pct_above_sma50:.0f}%, "
                    f"leaders={','.join(leaders[:2]) or 'n/a'}"
                ),
                confidence=conf,
                evidence={
                    "vol_regime": vol.regime,
                    "breadth_state": breadth.breadth_state,
                    "corr_regime": corr.regime,
                    "liq_state": liq.state,
                },
            )
        )

        hypotheses = self._evolve_hypotheses(
            now, vol, breadth, corr, liq, rot_detected, rot_summary, prev
        )
        next_ver = (prev.state_version + 1) if prev is not None else 1
        new_state = MarketState(
            state_version=next_ver,
            updated_at=now,
            market_open=bundle.market_open,
            primary_regime=primary,
            regime_probabilities=probs,
            regime_confidence=conf,
            regime_uncertainty=unc,
            benchmark=bench,
            volatility=vol,
            breadth=breadth,
            sectors=sectors,
            leading_sectors=leaders,
            lagging_sectors=laggards,
            rotation_detected=rot_detected,
            rotation_summary=rot_summary,
            correlation=corr,
            liquidity=liq,
            recent_observations=observations[-20:],
            unresolved_hypotheses=hypotheses,
            data_quality=dq,
            regime_substate=substate,
            trend_persistence=trend_pers,
            sector_dispersion_pct=sec_disp,
            participation_healthy=part_ok,
        )

        if self._store is not None:
            self._store.save_market_state(new_state)
        self._state = new_state

        # Emit specific delta intelligence events onto AsyncEventBus.
        if prev is not None and prev.primary_regime != new_state.primary_regime:
            await self._bus.publish(
                build_event(
                    EventType.MARKET_REGIME_CHANGED,
                    source_agent=self.name,
                    priority=EventPriority.HIGH,
                    dedup_key=f"regime:{prev.primary_regime}->{new_state.primary_regime}",
                    ttl_seconds=900.0,
                    payload={
                        "from_regime": prev.primary_regime,
                        "to_regime": new_state.primary_regime,
                        "confidence": new_state.regime_confidence,
                        "probabilities": new_state.regime_probabilities,
                    },
                    now=now,
                )
            )

        if vol.regime in {"EXPANDING", "SHOCK"} and (
            prev is None or prev.volatility.regime not in {"EXPANDING", "SHOCK"}
        ):
            await self._bus.publish(
                build_event(
                    EventType.VOLATILITY_EXPANSION_DETECTED,
                    source_agent=self.name,
                    priority=EventPriority.HIGH,
                    dedup_key=f"vol_exp:{vol.regime}",
                    ttl_seconds=600.0,
                    payload=vol.to_dict(),
                    now=now,
                )
            )
        elif vol.regime == "CONTRACTING" and (
            prev is None or prev.volatility.regime != "CONTRACTING"
        ):
            await self._bus.publish(
                build_event(
                    EventType.VOLATILITY_CONTRACTION_DETECTED,
                    source_agent=self.name,
                    priority=EventPriority.NORMAL,
                    dedup_key="vol_contract",
                    ttl_seconds=600.0,
                    payload=vol.to_dict(),
                    now=now,
                )
            )

        if breadth.breadth_state in {"DETERIORATING", "WASHED_OUT"} and (
            prev is None or prev.breadth.breadth_state not in {"DETERIORATING", "WASHED_OUT"}
        ):
            await self._bus.publish(
                build_event(
                    EventType.BREADTH_DETERIORATION,
                    source_agent=self.name,
                    priority=EventPriority.HIGH,
                    dedup_key=f"breadth_det:{breadth.breadth_state}",
                    ttl_seconds=600.0,
                    payload=breadth.to_dict(),
                    now=now,
                )
            )
        elif breadth.breadth_state == "THRUST" and (
            prev is None or prev.breadth.breadth_state != "THRUST"
        ):
            await self._bus.publish(
                build_event(
                    EventType.BREADTH_IMPROVEMENT,
                    source_agent=self.name,
                    priority=EventPriority.NORMAL,
                    dedup_key="breadth_thrust",
                    ttl_seconds=600.0,
                    payload=breadth.to_dict(),
                    now=now,
                )
            )

        if rot_detected:
            await self._bus.publish(
                build_event(
                    EventType.SECTOR_ROTATION_DETECTED,
                    source_agent=self.name,
                    priority=EventPriority.NORMAL,
                    dedup_key=f"sector_rot:{','.join(leaders)}",
                    ttl_seconds=600.0,
                    payload={
                        "leading_sectors": leaders,
                        "lagging_sectors": laggards,
                        "summary": rot_summary,
                    },
                    now=now,
                )
            )

        if corr.regime == "BREAKDOWN_SPIKE" and (
            prev is None or prev.correlation.regime != "BREAKDOWN_SPIKE"
        ):
            await self._bus.publish(
                build_event(
                    EventType.CORRELATION_BREAKDOWN,
                    source_agent=self.name,
                    priority=EventPriority.HIGH,
                    dedup_key="corr_breakdown",
                    ttl_seconds=600.0,
                    payload=corr.to_dict(),
                    now=now,
                )
            )

        if liq.state == "DETERIORATING" and (
            prev is None or prev.liquidity.state != "DETERIORATING"
        ):
            await self._bus.publish(
                build_event(
                    EventType.LIQUIDITY_DETERIORATION,
                    source_agent=self.name,
                    priority=EventPriority.HIGH,
                    dedup_key="liq_deterioration",
                    ttl_seconds=600.0,
                    payload=liq.to_dict(),
                    now=now,
                )
            )

        if anomaly_reasons:
            await self._bus.publish(
                build_event(
                    EventType.MARKET_ANOMALY_DETECTED,
                    source_agent=self.name,
                    priority=EventPriority.CRITICAL,
                    dedup_key=f"anomaly:{'|'.join(anomaly_reasons)}",
                    ttl_seconds=600.0,
                    payload={"reasons": anomaly_reasons, "regime": primary},
                    now=now,
                )
            )

        await self._bus.publish(
            build_event(
                EventType.MARKET_OBSERVATION_UPDATED,
                source_agent=self.name,
                priority=EventPriority.NORMAL,
                ttl_seconds=300.0,
                payload={
                    "state_version": new_state.state_version,
                    "primary_regime": new_state.primary_regime,
                    "regime_confidence": new_state.regime_confidence,
                    "leading_sectors": new_state.leading_sectors,
                },
                now=now,
            )
        )
        return new_state
