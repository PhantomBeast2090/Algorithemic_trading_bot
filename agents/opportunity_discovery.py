"""Loop C: Autonomous Multi-Factor Opportunity Discovery Agent.

Continuously scans the liquid universe on incoming Loop A ``MARKET_SNAPSHOT_READY``
and Loop B regime/sector/volatility/liquidity/anomaly updates. Ranks genuine
multi-factor opportunities while explicitly rejecting illiquid names, noisy spikes,
overextended chasing, saturated portfolio exposures, and hazardous market regimes.
Never places broker orders or bypasses downstream research/strategy/risk checks.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import numpy as np

from agents._quant_helpers import (
    ann_vol_from_closes,
    atr_from_candles,
    efficiency_ratio,
    log_trend_r2,
    pct_change,
    rsi_wilder,
    series_with_live,
    sma,
)
from agents.contracts import EventEnvelope
from agents.market_state import MarketState
from agents.opportunity_contracts import (
    CandidateStatus,
    OpportunityCandidate,
    OpportunitySetupType,
)
from agents.structural_policy import StructuralPolicyConfig
from backend.marketdata.hub import MarketObservationBundle
from backend.marketdata.models import Candle
from backend.runtime.bus import AsyncEventBus
from backend.runtime.events import EventPriority, EventType, build_event
from database.store import SQLiteKnowledgeStore
from strategies.portfolio.base import resolve_sector

PortfolioExposureProvider = Callable[[], tuple[dict[str, float], dict[str, float]]]


class OpportunityDiscoveryAgent:
    """Loop C: Discovers & invalidates multi-factor candidates with explicit rejections."""

    name = "loop_c_opportunity_discovery"

    def __init__(
        self,
        *,
        bus: AsyncEventBus,
        store: SQLiteKnowledgeStore | None = None,
        portfolio_exposure_provider: PortfolioExposureProvider | None = None,
        min_daily_turnover_inr: float = 50_000_000.0,  # Rs 5 Cr/day minimum liquidity
        max_candidates_per_cycle: int = 6,
        max_position_weight: float = 0.15,
        max_sector_weight: float = 0.30,
        min_composite_score: float = 0.25,
        policy: StructuralPolicyConfig | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._bus = bus
        self._store = store or bus.store
        self._exposure_provider = portfolio_exposure_provider
        self._min_turnover_inr = float(min_daily_turnover_inr)
        self._max_candidates = max(1, int(max_candidates_per_cycle))
        self._max_pos_weight = float(max_position_weight)
        self._max_sec_weight = float(max_sector_weight)
        self._min_score = float(min_composite_score)
        self._policy = policy or StructuralPolicyConfig.phase3_5_baseline()
        self._now_fn = now_fn or (lambda: datetime.now(UTC))

        self._latest_bundle: MarketObservationBundle | None = None
        self._latest_state: MarketState | None = (
            self._store.load_latest_market_state() if self._store is not None else None
        )
        self._active_candidates: dict[str, OpportunityCandidate] = {}
        self._events_processed = 0

    @property
    def active_candidates(self) -> dict[str, OpportunityCandidate]:
        return dict(self._active_candidates)

    def register_subscriptions(self) -> None:
        self._bus.subscribe(EventType.MARKET_SNAPSHOT_READY, self.on_event)
        self._bus.subscribe(EventType.MARKET_OBSERVATION_UPDATED, self.on_event)
        self._bus.subscribe(EventType.MARKET_REGIME_CHANGED, self.on_event)
        self._bus.subscribe(EventType.SECTOR_ROTATION_DETECTED, self.on_event)
        self._bus.subscribe(EventType.VOLATILITY_EXPANSION_DETECTED, self.on_event)
        self._bus.subscribe(EventType.LIQUIDITY_DETERIORATION, self.on_event)
        self._bus.subscribe(EventType.MARKET_ANOMALY_DETECTED, self.on_event)

    async def on_event(self, event: EventEnvelope) -> None:
        self._events_processed += 1
        et = event.event_type

        if et == EventType.MARKET_SNAPSHOT_READY.value:
            bundle = event.payload.get("bundle")
            if isinstance(bundle, MarketObservationBundle):
                self._latest_bundle = bundle
                if self._store is not None and self._latest_state is None:
                    self._latest_state = self._store.load_latest_market_state()
                # Also validate active candidates against new prices right away.
                await self._check_invalidation_on_market_shift(
                    reason=f"snapshot_price_check:{bundle.timestamp.isoformat()}",
                    now=bundle.timestamp,
                )
            return

        if et == EventType.MARKET_OBSERVATION_UPDATED.value:
            if self._store is not None:
                loaded = self._store.load_latest_market_state()
                if loaded is not None:
                    self._latest_state = loaded
            if self._latest_bundle is not None:
                await self.scan_universe(self._latest_bundle, self._latest_state)
            return

        if et in {
            EventType.MARKET_REGIME_CHANGED.value,
            EventType.VOLATILITY_EXPANSION_DETECTED.value,
            EventType.LIQUIDITY_DETERIORATION.value,
            EventType.MARKET_ANOMALY_DETECTED.value,
            EventType.SECTOR_ROTATION_DETECTED.value,
        }:
            if self._store is not None:
                loaded = self._store.load_latest_market_state()
                if loaded is not None:
                    self._latest_state = loaded
            await self._check_invalidation_on_market_shift(
                reason=f"{et}:{event.payload}", now=event.timestamp
            )
            if et == EventType.SECTOR_ROTATION_DETECTED.value and self._latest_bundle is not None:
                await self.scan_universe(self._latest_bundle, self._latest_state)

    async def _check_invalidation_on_market_shift(
        self, *, reason: str, now: datetime
    ) -> list[OpportunityCandidate]:
        """Re-check active candidates after regime/vol/anomaly/price shifts."""
        if not self._active_candidates:
            return []
        ms = self._latest_state
        bundle = self._latest_bundle
        invalidated: list[OpportunityCandidate] = []

        for sym, cand in list(self._active_candidates.items()):
            triggers: list[str] = []
            if ms is not None:
                if ms.primary_regime in {"CONFIRMED_BEAR", "ABNORMAL"}:
                    triggers.append(f"market_regime_adverse:{ms.primary_regime}")
                if ms.volatility.regime == "SHOCK":
                    triggers.append(f"volatility_shock:{ms.volatility.vol_20d:.1%}")
                if ms.data_quality.health_status == "OUTAGE":
                    triggers.append("data_outage")

            if bundle is not None:
                live_px = bundle.quote_batch.valid_marks.get(sym)
                bars = bundle.universe_candles.get(sym, [])
                cur_px = (
                    live_px
                    if live_px and live_px > 0
                    else (bars[-1].close if bars else cand.last_price)
                )
                stop_floor = cand.metrics.get("stop_floor_price", 0.0)
                if stop_floor > 0 and cur_px < stop_floor:
                    triggers.append(f"price_below_floor:{cur_px:.2f}<{stop_floor:.2f}")

            if triggers:
                cand.status = CandidateStatus.INVALIDATED
                cand.rejection_reasons.extend(triggers)
                if self._store is not None:
                    self._store.save_opportunity_candidate(cand)
                self._active_candidates.pop(sym, None)
                invalidated.append(cand)
                await self._bus.publish(
                    build_event(
                        EventType.OPPORTUNITY_INVALIDATED,
                        source_agent=self.name,
                        instrument=sym,
                        priority=EventPriority.HIGH,
                        dedup_key=f"cand_inv:{sym}:{cand.candidate_id}",
                        ttl_seconds=600.0,
                        payload={
                            "candidate_id": cand.candidate_id,
                            "instrument": sym,
                            "reasons": triggers,
                            "trigger": reason,
                        },
                        now=now,
                    )
                )
        return invalidated

    def _get_exposures(self) -> tuple[dict[str, float], dict[str, float]]:
        if self._exposure_provider is None:
            return {}, {}
        sym_w, sec_w = self._exposure_provider()
        return dict(sym_w), dict(sec_w)

    def _evaluate_symbol(
        self,
        *,
        sym: str,
        candles: list[Candle],
        live_price: float | None,
        bench_closes: list[float],
        sector_candles: dict[str, list[Candle]],
        market_state: MarketState | None,
        sym_weights: dict[str, float],
        sector_weights: dict[str, float],
        now: datetime,
    ) -> OpportunityCandidate:
        sector = resolve_sector(sym) or "UNKNOWN"
        closes = series_with_live(candles, live_price, live_ts=now)
        last_px = closes[-1] if closes else 0.0
        regime = market_state.primary_regime if market_state is not None else "SIDEWAYS_RANGE"
        sym_w = float(sym_weights.get(sym, 0.0))
        sec_w = float(sector_weights.get(sector, 0.0))

        # 1. Hard sufficiency & price sanity gate
        if len(candles) < 65 or len(closes) < 65 or last_px <= 0:
            return OpportunityCandidate(
                instrument=sym,
                sector=sector,
                last_price=last_px,
                status=CandidateStatus.REJECTED,
                market_regime=regime,
                existing_symbol_weight=sym_w,
                existing_sector_weight=sec_w,
                rejection_reasons=[f"insufficient_history:{len(closes)}_bars<65"],
                discovered_at=now,
            )

        # 2. Core multi-factor measurements
        bench_r21 = pct_change(bench_closes, 21)
        bench_r63 = pct_change(bench_closes, 63)

        sec_bars = sector_candles.get(sector, [])
        sec_closes = [float(b.close) for b in sec_bars if b.close > 0]
        sec_r21 = pct_change(sec_closes, 21) if len(sec_closes) >= 22 else bench_r21

        ret_5d = pct_change(closes, 5)
        ret_21d = pct_change(closes, 21)
        ret_63d = pct_change(closes, 63)
        ret_126d = pct_change(closes, 126) if len(closes) > 126 else ret_63d

        rs_nifty_21d = ret_21d - bench_r21
        rs_nifty_63d = ret_63d - bench_r63
        rs_sector_21d = ret_21d - sec_r21

        s20 = sma(closes, 20) or last_px
        s50 = sma(closes, 50) or last_px
        s200 = sma(closes, 200) or s50
        dist_sma20 = (last_px / s20 - 1.0) * 100.0
        dist_sma50 = (last_px / s50 - 1.0) * 100.0
        dist_sma200 = (last_px / s200 - 1.0) * 100.0

        vol_20d = max(0.05, ann_vol_from_closes(closes, 20))
        vol_63d = max(0.05, ann_vol_from_closes(closes, 63))
        vol_adj_mom = (ret_63d / 100.0) / vol_63d

        r2_63, slope_63 = log_trend_r2(closes, 63)
        eff_20 = efficiency_ratio(closes, 20)
        rsi_14 = rsi_wilder(closes, 14)

        # Breakout proximity vs prior 50-bar high (causal: exclude current bar high)
        prior_highs = [float(b.high) for b in candles[-51:-1] if b.high > 0]
        prior_50d_high = max(prior_highs) if prior_highs else last_px
        dist_50d_high_pct = (last_px / prior_50d_high - 1.0) * 100.0 if prior_50d_high > 0 else 0.0

        # Mean-reversion 20d z-score
        arr20 = np.asarray(closes[-20:], dtype=float)
        sd20 = float(np.std(arr20, ddof=1)) if len(arr20) >= 2 else 0.0
        zscore_20d = (last_px - float(np.mean(arr20))) / sd20 if sd20 > 1e-9 else 0.0

        # Liquidity & volume anomaly
        turnovers = [float(b.close) * float(b.volume) for b in candles[-20:] if b.close > 0]
        avg_turnover_inr = float(sum(turnovers) / len(turnovers)) if turnovers else 0.0
        vols20 = [float(b.volume) for b in candles[-20:] if b.volume >= 0]
        vols5 = vols20[-5:] if len(vols20) >= 5 else vols20
        avg_vol20 = float(sum(vols20) / len(vols20)) if vols20 else 0.0
        vol_ratio_5_20 = (float(sum(vols5) / len(vols5)) / avg_vol20) if avg_vol20 > 0 else 1.0
        vol_sd20 = (
            float(np.std(np.asarray(vols20, dtype=float), ddof=1)) if len(vols20) >= 3 else 0.0
        )
        latest_vol = float(candles[-1].volume)
        vol_zscore = (latest_vol - avg_vol20) / vol_sd20 if vol_sd20 > 1e-6 else 0.0

        # Daily return z-score for unusual spike check
        atr14 = atr_from_candles(candles, 14)
        atr14_pct = (atr14 / last_px * 100.0) if last_px > 0 else 0.0
        last_1d_ret = pct_change(closes, 1)

        # Causal entry-timing context (extension in ATR units, pullback from 20d high, 5d range)
        prior_20h = [float(b.high) for b in candles[-20:] if b.high > 0]
        h20 = max(prior_20h) if prior_20h else last_px
        pb_20d_high = (last_px / h20 - 1.0) * 100.0 if h20 > 0 else 0.0
        ext_atr_20 = dist_sma20 / max(atr14_pct, 0.25)
        ext_atr_50 = dist_sma50 / max(atr14_pct, 0.25)
        h5 = max((float(b.high) for b in candles[-5:] if b.high > 0), default=last_px)
        l5 = min((float(b.low) for b in candles[-5:] if b.low > 0), default=last_px)
        rng5_atr = (h5 - l5) / max(atr14, 1e-6) if atr14 > 0 else 0.0

        sector_rank = 5
        sector_rs_21d = 0.0
        if market_state is not None:
            for sm in market_state.sectors:
                if sm.sector == sector:
                    sector_rank = sm.rank
                    sector_rs_21d = sm.rs_vs_benchmark_21d_pct
                    break

        metrics: dict[str, float] = {
            "ret_5d_pct": ret_5d,
            "ret_21d_pct": ret_21d,
            "ret_63d_pct": ret_63d,
            "ret_126d_pct": ret_126d,
            "rs_nifty_21d_pct": rs_nifty_21d,
            "rs_nifty_63d_pct": rs_nifty_63d,
            "rs_sector_21d_pct": rs_sector_21d,
            "vol_20d": vol_20d,
            "vol_63d": vol_63d,
            "vol_adj_momentum": vol_adj_mom,
            "trend_r2_63d": r2_63,
            "log_slope_ann_pct": slope_63,
            "efficiency_ratio_20d": eff_20,
            "rsi_14": rsi_14,
            "zscore_20d": zscore_20d,
            "dist_sma20_pct": dist_sma20,
            "dist_sma50_pct": dist_sma50,
            "dist_sma200_pct": dist_sma200,
            "dist_50d_high_pct": dist_50d_high_pct,
            "avg_daily_turnover_inr": avg_turnover_inr,
            "volume_ratio_5_20": vol_ratio_5_20,
            "vol_zscore": vol_zscore,
            "atr_14_pct": atr14_pct,
            "last_1d_ret_pct": last_1d_ret,
            "sector_rank": float(sector_rank),
            "sector_rs_21d_pct": sector_rs_21d,
            "stop_floor_price": max(0.0, last_px - 2.0 * atr14),
            "pullback_from_20d_high_pct": pb_20d_high,
            "extension_atr_sma20": ext_atr_20,
            "extension_atr_sma50": ext_atr_50,
            "consolidation_range_5d_atr": rng5_atr,
        }

        is_oversold_mr_setup = (
            dist_sma200 > -2.0 and (rsi_14 <= 38.0 or zscore_20d <= -1.25) and vol_20d <= 0.45
        )
        allow_mr_shock = bool(
            self._policy.regime.enabled
            and self._policy.regime.allow_mr_in_vol_recovery
            and is_oversold_mr_setup
        )

        rejections: list[str] = []
        if avg_turnover_inr < self._min_turnover_inr:
            rejections.append(
                f"illiquid_turnover:{avg_turnover_inr / 1e7:.2f}Cr"
                f"<{self._min_turnover_inr / 1e7:.2f}Cr"
            )
        if sym_w >= self._max_pos_weight:
            rejections.append(f"position_cap_reached:{sym_w:.1%}>={self._max_pos_weight:.1%}")
        if sec_w >= self._max_sec_weight:
            rejections.append(
                f"sector_concentration_cap:{sector}={sec_w:.1%}>={self._max_sec_weight:.1%}"
            )
        if market_state is not None:
            if market_state.data_quality.health_status == "OUTAGE":
                rejections.append("data_source_outage")
            if regime == "ABNORMAL":
                rejections.append("market_regime_abnormal")
            if market_state.volatility.regime == "SHOCK" and not allow_mr_shock:
                rejections.append(f"market_vol_shock:{market_state.volatility.vol_20d:.1%}")

        # Anti-chase & noisy spike filter
        if dist_sma50 > 22.0 and rsi_14 > 78.0:
            rejections.append(f"overextended_chase:dist_sma50={dist_sma50:.1f}%,rsi={rsi_14:.1f}")
        if abs(last_1d_ret) >= 9.0 and r2_63 < 0.25:
            rejections.append(f"erratic_spike_low_r2:1d={last_1d_ret:+.1f}%,r2={r2_63:.2f}")

        # 3. Identify quantitative setup types & compute composite score
        setups: list[OpportunitySetupType] = []
        evidence: list[str] = []

        if (
            vol_adj_mom >= 0.35
            and r2_63 >= 0.35
            and dist_sma50 > 0.0
            and dist_sma200 > 0.0
            and 45.0 <= rsi_14 <= 74.0
        ):
            setups.append(OpportunitySetupType.MOMENTUM_CONTINUATION)
            evidence.append(f"Vol-adj momentum={vol_adj_mom:.2f}, R2={r2_63:.2f}, above SMA50/200")

        if (
            dist_50d_high_pct >= -1.5
            and dist_sma50 > 0.0
            and vol_ratio_5_20 >= 1.10
            and r2_63 >= 0.25
        ):
            setups.append(OpportunitySetupType.BREAKOUT)
            evidence.append(
                f"Near/above 50d high ({dist_50d_high_pct:+.1f}%) "
                f"with vol_ratio={vol_ratio_5_20:.2f}x"
            )

        if dist_sma200 > -2.0 and (rsi_14 <= 38.0 or zscore_20d <= -1.25) and vol_20d <= 0.45:
            setups.append(OpportunitySetupType.MEAN_REVERSION)
            evidence.append(
                f"Pullback in structural trend (RSI={rsi_14:.1f}, "
                f"Z20={zscore_20d:+.2f}, SMA200={dist_sma200:+.1f}%)"
            )

        if rs_nifty_21d >= 2.0 and rs_sector_21d >= 0.5 and sector_rank <= 4:
            setups.append(OpportunitySetupType.RELATIVE_STRENGTH)
            evidence.append(
                f"RS vs Nifty={rs_nifty_21d:+.1f}%/21d, sector {sector} rank #{sector_rank}"
            )

        if r2_63 >= 0.45 and eff_20 >= 0.30 and slope_63 > 10.0 and dist_sma200 > 0:
            setups.append(OpportunitySetupType.VOL_ADJUSTED_TREND)
            evidence.append(
                f"Clean trend structure R2={r2_63:.2f}, eff={eff_20:.2f}, slope={slope_63:+.1f}%/yr"
            )

        if vol_zscore >= 1.6 and ret_5d > 0.5 and r2_63 >= 0.20:
            setups.append(OpportunitySetupType.UNUSUAL_ACTIVITY)
            evidence.append(
                f"Positive volume expansion (vol_z={vol_zscore:+.2f}, 5d={ret_5d:+.1f}%)"
            )

        if not setups:
            rejections.append(
                f"no_validated_setup:r2={r2_63:.2f},rs21={rs_nifty_21d:+.1f}%,rsi={rsi_14:.1f}"
            )

        # Reject noisy high-return losers (erratic whipsaw / chaotic path / extreme vol)
        is_pure_mr = setups == [OpportunitySetupType.MEAN_REVERSION]
        if not is_pure_mr and (
            (r2_63 < 0.20 and OpportunitySetupType.BREAKOUT not in setups)
            or vol_20d > 0.65
            or (eff_20 < 0.12 and r2_63 < 0.85)
        ):
            rejections.append(
                f"noisy_price_path_low_trend_r2:{r2_63:.2f},eff={eff_20:.2f},vol={vol_20d:.1%}"
            )

        # Regime compatibility factor
        regime_compat = 1.0
        if regime == "CONFIRMED_BEAR":
            # In confirmed bear markets, only sharp oversold MR with positive RS gets a chance
            if not is_pure_mr:
                rejections.append("regime_incompatible:trend_or_breakout_in_CONFIRMED_BEAR")
            regime_compat = 0.45
        elif regime == "SIDEWAYS_RANGE":
            regime_compat = (
                0.95
                if (
                    OpportunitySetupType.MEAN_REVERSION in setups
                    or OpportunitySetupType.RELATIVE_STRENGTH in setups
                )
                else 0.72
            )
        elif regime in {"WEAKENING_TRANSITION", "HIGH_VOL_BULL"}:
            regime_compat = 0.80
        elif regime == "TRENDING_BULL":
            regime_compat = 1.05

        # Composite score combining RS, vol-adj momentum/MR, trend quality & volume
        has_mr = OpportunitySetupType.MEAN_REVERSION in setups
        if is_pure_mr or (has_mr and rs_nifty_21d < 0):
            rs_component = max(0.0, min(1.2, max(rs_nifty_63d / 12.0, dist_sma200 / 12.0)))
        else:
            rs_component = max(-1.0, min(1.5, (rs_nifty_21d + 0.5 * rs_sector_21d) / 10.0))
        trend_component = max(0.0, min(1.0, 0.65 * r2_63 + 0.35 * eff_20))
        mr_component = (
            max(0.0, min(1.0, (-zscore_20d) / 2.0 + max(0.0, (45.0 - rsi_14) / 30.0)))
            if OpportunitySetupType.MEAN_REVERSION in setups
            else max(0.0, min(1.0, vol_adj_mom / 2.0))
        )
        vol_confirm_component = max(0.0, min(1.0, (vol_ratio_5_20 - 0.7) / 0.8))
        exposure_penalty = max(0.0, sym_w / max(self._max_pos_weight, 1e-6) * 0.25)

        composite = (
            0.30 * rs_component
            + 0.25 * trend_component
            + 0.25 * mr_component
            + 0.20 * vol_confirm_component
        ) * regime_compat - exposure_penalty

        if composite < self._min_score and not rejections:
            rejections.append(f"low_composite_score:{composite:.3f}<{self._min_score:.2f}")

        # Confidence & uncertainty calibrated deterministically from sample quality + vol + regime
        dq_pen = market_state.data_quality.confidence_penalty if market_state is not None else 0.0
        vol_pen = min(0.35, max(0.0, (vol_20d - 0.22) * 0.8))
        confidence = max(
            0.05,
            min(
                0.95,
                (0.35 + 0.45 * min(1.0, max(0.0, composite))) * (1.0 - dq_pen) * (1.0 - vol_pen),
            ),
        )
        uncertainty = max(0.05, min(0.95, 1.0 - confidence))

        invalidation = [
            f"Close below {max(0.0, last_px - 2.0 * atr14):.2f} (-2x ATR14)",
            "Market regime transitions to CONFIRMED_BEAR or ABNORMAL",
            "20d realized volatility exceeds 45% annualized",
        ]
        horizon = "cnc_mean_reversion_5_10d" if is_pure_mr else "cnc_swing_10_25d"
        status = CandidateStatus.REJECTED if rejections else CandidateStatus.DISCOVERED

        return OpportunityCandidate(
            instrument=sym,
            sector=sector,
            last_price=last_px,
            status=status,
            setup_types=setups,
            horizon=horizon,
            composite_score=composite,
            confidence=confidence,
            uncertainty=uncertainty,
            market_regime=regime,
            metrics=metrics,
            evidence=evidence,
            rejection_reasons=rejections,
            invalidation_conditions=invalidation,
            existing_symbol_weight=sym_w,
            existing_sector_weight=sec_w,
            discovered_at=now,
        )

    async def scan_universe(
        self,
        bundle: MarketObservationBundle,
        market_state: MarketState | None = None,
    ) -> list[OpportunityCandidate]:
        """Scan all universe symbols, persist accepted/rejected evaluations, and emit events."""
        ms = market_state or self._latest_state
        now = bundle.timestamp
        bench_closes = series_with_live(
            bundle.benchmark_candles, bundle.benchmark_live_price, live_ts=now
        )
        sym_weights, sec_weights = self._get_exposures()

        evaluations: list[OpportunityCandidate] = []
        for sym, candles in sorted(bundle.universe_candles.items()):
            cand = self._evaluate_symbol(
                sym=sym,
                candles=candles,
                live_price=bundle.quote_batch.valid_marks.get(sym),
                bench_closes=bench_closes,
                sector_candles=bundle.sector_index_candles,
                market_state=ms,
                sym_weights=sym_weights,
                sector_weights=sec_weights,
                now=now,
            )
            evaluations.append(cand)

        accepted = [c for c in evaluations if c.status == CandidateStatus.DISCOVERED]
        accepted.sort(key=lambda c: (-c.composite_score, c.instrument))
        selected = accepted[: self._max_candidates]
        overflow = accepted[self._max_candidates :]
        for ov in overflow:
            ov.status = CandidateStatus.REJECTED
            ov.rejection_reasons.append(f"ranked_below_top_{self._max_candidates}")

        rejected = [c for c in evaluations if c.status == CandidateStatus.REJECTED]

        for rej in rejected:
            if self._store is not None:
                self._store.save_opportunity_candidate(rej)
            await self._bus.publish(
                build_event(
                    EventType.OPPORTUNITY_CANDIDATE_REJECTED,
                    source_agent=self.name,
                    instrument=rej.instrument,
                    priority=EventPriority.LOW,
                    dedup_key=f"cand_rej:{rej.instrument}:{'|'.join(rej.rejection_reasons[:2])}",
                    ttl_seconds=300.0,
                    payload={
                        "candidate": rej.to_dict(),
                        "reasons": rej.rejection_reasons,
                    },
                    now=now,
                )
            )

        for cand in selected:
            self._active_candidates[cand.instrument] = cand
            if self._store is not None:
                self._store.save_opportunity_candidate(cand)
            sec_bars = bundle.sector_index_candles.get(cand.sector, [])
            await self._bus.publish(
                build_event(
                    EventType.OPPORTUNITY_CANDIDATE_DISCOVERED,
                    source_agent=self.name,
                    instrument=cand.instrument,
                    priority=EventPriority.NORMAL,
                    dedup_key=f"cand_disc:{cand.instrument}:{now.isoformat()[:16]}",
                    ttl_seconds=600.0,
                    payload={
                        "candidate": cand,
                        "symbol_candles": bundle.universe_candles.get(cand.instrument, []),
                        "benchmark_candles": bundle.benchmark_candles,
                        "sector_candles": sec_bars,
                        "portfolio_candles": {
                            k: bundle.universe_candles[k]
                            for k, w in sym_weights.items()
                            if w > 0 and k in bundle.universe_candles
                        },
                        "market_state": ms,
                        "live_price": bundle.quote_batch.valid_marks.get(cand.instrument),
                    },
                    now=now,
                )
            )
        return selected + rejected
