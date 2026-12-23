"""Stock Research Agent: deep quantitative & cost-aware candidate investigation.

Every finding and risk flag in ``StockResearchDossier`` is computed deterministically
from observed OHLCV bars, benchmark/sector/portfolio correlations, MarketState, and
Upstox delivery statutory cost schedules (no fabricated prose, no order submission).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import numpy as np

from agents._quant_helpers import (
    adx_proxy,
    ann_vol_from_closes,
    atr_from_candles,
    efficiency_ratio,
    estimate_delivery_round_trip_cost,
    log_trend_r2,
    pct_change,
    pearson_corr_and_beta,
    series_with_live,
    sma,
)
from agents.contracts import EventEnvelope
from agents.market_state import MarketState
from agents.opportunity_contracts import OpportunityCandidate, StockResearchDossier
from backend.marketdata.hub import MarketObservationBundle
from backend.marketdata.models import Candle
from backend.runtime.bus import AsyncEventBus
from backend.runtime.events import EventPriority, EventType, build_event
from database.store import SQLiteKnowledgeStore


class StockResearchAgent:
    """Investigates discovered candidates across multi-timeframe structure & costs."""

    name = "stock_research_agent"

    def __init__(
        self,
        *,
        bus: AsyncEventBus,
        store: SQLiteKnowledgeStore | None = None,
        reference_notional_inr: float = 15_000.0,
        min_daily_turnover_inr: float = 50_000_000.0,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._bus = bus
        self._store = store or bus.store
        self._ref_notional = max(1_000.0, float(reference_notional_inr))
        self._min_turnover_inr = float(min_daily_turnover_inr)
        self._now_fn = now_fn or (lambda: datetime.now(UTC))

        self._latest_bundle: MarketObservationBundle | None = None
        self._latest_state: MarketState | None = (
            self._store.load_latest_market_state() if self._store is not None else None
        )
        self._research_cache: dict[str, tuple[OpportunityCandidate, dict[str, list[Candle]]]] = {}
        self._refreshed_candidates: set[str] = set()
        self._dossiers_by_candidate: dict[str, StockResearchDossier] = {}
        self._events_processed = 0

    def register_subscriptions(self) -> None:
        self._bus.subscribe(EventType.OPPORTUNITY_CANDIDATE_DISCOVERED, self.on_event)
        self._bus.subscribe(EventType.EVIDENCE_REQUESTED, self.on_event)
        self._bus.subscribe(EventType.MARKET_SNAPSHOT_READY, self.on_event)
        self._bus.subscribe(EventType.MARKET_OBSERVATION_UPDATED, self.on_event)
        self._bus.subscribe(EventType.MARKET_REGIME_CHANGED, self.on_event)

    async def on_event(self, event: EventEnvelope) -> None:
        self._events_processed += 1
        et = event.event_type

        if et == EventType.MARKET_SNAPSHOT_READY.value:
            bundle = event.payload.get("bundle")
            if isinstance(bundle, MarketObservationBundle):
                self._latest_bundle = bundle
            return

        if et in {
            EventType.MARKET_OBSERVATION_UPDATED.value,
            EventType.MARKET_REGIME_CHANGED.value,
        }:
            if self._store is not None:
                loaded = self._store.load_latest_market_state()
                if loaded is not None:
                    self._latest_state = loaded
            return

        if et == EventType.OPPORTUNITY_CANDIDATE_DISCOVERED.value:
            raw_cand = event.payload.get("candidate")
            if isinstance(raw_cand, OpportunityCandidate):
                cand = raw_cand
            elif isinstance(raw_cand, dict):
                cand = OpportunityCandidate.from_dict(raw_cand)
            else:
                return

            sym_candles = list(event.payload.get("symbol_candles") or [])
            bench_candles = list(event.payload.get("benchmark_candles") or [])
            sec_candles = list(event.payload.get("sector_candles") or [])
            port_candles = dict(event.payload.get("portfolio_candles") or {})
            live_px = event.payload.get("live_price")
            ms = event.payload.get("market_state")
            if isinstance(ms, MarketState):
                self._latest_state = ms

            if not sym_candles and self._latest_bundle is not None:
                sym_candles = self._latest_bundle.universe_candles.get(cand.instrument, [])
                bench_candles = self._latest_bundle.benchmark_candles
                sec_candles = self._latest_bundle.sector_index_candles.get(cand.sector, [])
                live_px = self._latest_bundle.quote_batch.valid_marks.get(cand.instrument)

            context_candles = {
                "__symbol__": sym_candles,
                "__benchmark__": bench_candles,
                "__sector__": sec_candles,
                **{f"port:{k}": v for k, v in port_candles.items()},
            }
            self._research_cache[cand.candidate_id] = (cand, context_candles)
            await self.investigate_and_publish(
                candidate=cand,
                symbol_candles=sym_candles,
                benchmark_candles=bench_candles,
                sector_candles=sec_candles,
                portfolio_candles=port_candles,
                live_price=float(live_px) if live_px is not None else None,
                market_state=self._latest_state,
                evidence_refreshed=False,
                now=cand.discovered_at,
            )
            return

        if et == EventType.EVIDENCE_REQUESTED.value:
            cand_id = str(event.payload.get("candidate_id", ""))
            if not cand_id or cand_id in self._refreshed_candidates:
                return
            cached = self._research_cache.get(cand_id)
            if cached is None:
                return
            self._refreshed_candidates.add(cand_id)
            cand, ctx = cached
            sym_candles = ctx.get("__symbol__", [])
            bench_candles = ctx.get("__benchmark__", [])
            sec_candles = ctx.get("__sector__", [])
            port_candles = {
                k.removeprefix("port:"): v for k, v in ctx.items() if k.startswith("port:")
            }
            if self._latest_bundle is not None:
                sym_candles = self._latest_bundle.universe_candles.get(cand.instrument, sym_candles)
                bench_candles = self._latest_bundle.benchmark_candles or bench_candles
                sec_candles = self._latest_bundle.sector_index_candles.get(cand.sector, sec_candles)
            await self.investigate_and_publish(
                candidate=cand,
                symbol_candles=sym_candles,
                benchmark_candles=bench_candles,
                sector_candles=sec_candles,
                portfolio_candles=port_candles,
                live_price=None,
                market_state=self._latest_state,
                evidence_refreshed=True,
                now=event.timestamp,
            )

    def investigate(
        self,
        *,
        candidate: OpportunityCandidate,
        symbol_candles: list[Candle],
        benchmark_candles: list[Candle],
        sector_candles: list[Candle] | None = None,
        portfolio_candles: dict[str, list[Candle]] | None = None,
        live_price: float | None = None,
        market_state: MarketState | None = None,
        evidence_refreshed: bool = False,
        now: datetime | None = None,
    ) -> StockResearchDossier:
        """Build a 100% traceable ``StockResearchDossier`` from actual OHLCV & cost data."""
        ts = now or self._now_fn()
        closes = series_with_live(symbol_candles, live_price, live_ts=ts)
        bench_closes = [float(b.close) for b in benchmark_candles if b.close > 0]
        sec_closes = [float(b.close) for b in (sector_candles or []) if b.close > 0]
        last_px = closes[-1] if closes else candidate.last_price
        regime = (
            market_state.primary_regime if market_state is not None else candidate.market_regime
        )

        if len(symbol_candles) < 60 or len(closes) < 60 or last_px <= 0:
            return StockResearchDossier(
                candidate_id=candidate.candidate_id,
                instrument=candidate.instrument,
                sector=candidate.sector,
                last_price=last_px,
                market_regime=regime,
                ret_5d_pct=0.0,
                ret_20d_pct=0.0,
                ret_63d_pct=0.0,
                ret_126d_pct=0.0,
                dist_sma20_pct=0.0,
                dist_sma50_pct=0.0,
                dist_sma200_pct=0.0,
                timeframe_alignment_score=0.0,
                trend_r2_63d=0.0,
                efficiency_ratio_20d=0.0,
                adx_proxy_14=0.0,
                support_level=0.0,
                resistance_level=0.0,
                dist_to_support_pct=0.0,
                dist_to_resistance_pct=0.0,
                atr_14=0.0,
                atr_14_pct=0.0,
                volume_ratio_5_20=0.0,
                up_down_volume_ratio_20d=1.0,
                volume_confirmed=False,
                vol_20d=0.0,
                vol_63d=0.0,
                vol_ratio_20_63=1.0,
                volatility_profile="UNKNOWN",
                rs_vs_nifty_21d_pct=0.0,
                rs_vs_sector_21d_pct=0.0,
                sector_rank=None,
                corr_to_nifty_63d=0.0,
                beta_to_nifty_63d=1.0,
                avg_corr_to_portfolio_63d=0.0,
                avg_daily_turnover_inr=0.0,
                estimated_slippage_bps=0.0,
                estimated_round_trip_cost_pct=0.0,
                estimated_round_trip_cost_inr=0.0,
                max_1d_abs_return_10d_pct=0.0,
                gap_zscore=0.0,
                passed_research=False,
                research_score=0.0,
                confidence=0.05,
                uncertainty=0.95,
                key_findings=[],
                risk_flags=[f"insufficient_candles:{len(symbol_candles)}<60"],
                evidence_refreshed=evidence_refreshed,
                researched_at=ts,
            )

        # 1. Multi-timeframe structure & trend quality
        r5 = pct_change(closes, 5)
        r20 = pct_change(closes, 20)
        r63 = pct_change(closes, 63) if len(closes) > 63 else r20
        r126 = pct_change(closes, 126) if len(closes) > 126 else r63

        s20 = sma(closes, 20) or last_px
        s50 = sma(closes, 50) or last_px
        s200 = sma(closes, 200) or s50
        d20 = (last_px / s20 - 1.0) * 100.0
        d50 = (last_px / s50 - 1.0) * 100.0
        d200 = (last_px / s200 - 1.0) * 100.0

        align_checks = [r5 > 0, r20 > 0, r63 > 0, d50 > 0, d200 > 0]
        alignment_score = sum(1.0 for x in align_checks if x) / len(align_checks)
        r2_63, _ = log_trend_r2(closes, 63)
        eff_20 = efficiency_ratio(closes, 20)
        adx_14 = adx_proxy(symbol_candles, 14)

        # 2. Causal support & resistance + ATR
        prior_20 = symbol_candles[-21:-1]
        prior_50 = symbol_candles[-51:-1]
        lows_20 = [float(b.low) for b in prior_20 if b.low > 0]
        highs_20 = [float(b.high) for b in prior_20 if b.high > 0]
        lows_50 = [float(b.low) for b in prior_50 if b.low > 0]
        highs_50 = [float(b.high) for b in prior_50 if b.high > 0]

        support = min(lows_20) if lows_20 else (min(lows_50) if lows_50 else last_px * 0.95)
        resistance = max(highs_50) if highs_50 else (max(highs_20) if highs_20 else last_px * 1.05)
        dist_sup_pct = (last_px / support - 1.0) * 100.0 if support > 0 else 0.0
        dist_res_pct = (resistance / last_px - 1.0) * 100.0 if last_px > 0 else 0.0
        atr14 = atr_from_candles(symbol_candles, 14)
        atr14_pct = (atr14 / last_px * 100.0) if last_px > 0 else 0.0

        # Causal entry-timing geometry (pullback, ATR extension, 5d range, breakout retest)
        h20_bars = [float(b.high) for b in symbol_candles[-20:] if b.high > 0]
        h20 = max(h20_bars) if h20_bars else last_px
        pb_20d_high = (last_px / h20 - 1.0) * 100.0 if h20 > 0 else 0.0
        ext_atr_20 = d20 / max(atr14_pct, 0.25)
        ext_atr_50 = d50 / max(atr14_pct, 0.25)
        h5_bars = [float(b.high) for b in symbol_candles[-5:] if b.high > 0]
        l5_bars = [float(b.low) for b in symbol_candles[-5:] if b.low > 0]
        rng5_atr = (
            (max(h5_bars) - min(l5_bars)) / max(atr14, 1e-6)
            if (h5_bars and l5_bars and atr14 > 0)
            else 0.0
        )
        prior_21_50 = [float(b.high) for b in symbol_candles[-51:-21] if b.high > 0]
        prior_30h = max(prior_21_50) if prior_21_50 else 0.0
        recent_retest_high = max(h20_bars[-10:], default=0.0)
        recent_retest_low = min(
            (float(b.low) for b in symbol_candles[-6:] if b.low > 0), default=last_px
        )
        breakout_retest = bool(
            prior_30h > 0
            and recent_retest_high > prior_30h
            and recent_retest_low <= prior_30h * 1.015
            and last_px >= prior_30h * 0.985
        )

        # 3. Volume confirmation
        vols20 = [float(b.volume) for b in symbol_candles[-20:] if b.volume >= 0]
        vols5 = vols20[-5:] if len(vols20) >= 5 else vols20
        avg_v20 = float(sum(vols20) / len(vols20)) if vols20 else 0.0
        vol_ratio_5_20 = (float(sum(vols5) / len(vols5)) / avg_v20) if avg_v20 > 0 else 1.0

        up_vol = 0.0
        down_vol = 0.0
        for b in symbol_candles[-20:]:
            if b.close >= b.open:
                up_vol += float(b.volume)
            else:
                down_vol += float(b.volume)
        up_down_vol = (up_vol / down_vol) if down_vol > 0 else (2.0 if up_vol > 0 else 1.0)
        volume_confirmed = vol_ratio_5_20 >= 0.95 and up_down_vol >= 0.90

        # 4. Volatility & relative strength
        vol20 = ann_vol_from_closes(closes, 20)
        vol63 = ann_vol_from_closes(closes, 63)
        vol_ratio = (vol20 / vol63) if vol63 > 1e-6 else 1.0
        if vol20 >= 0.45 or vol_ratio >= 1.75:
            vol_prof = "SHOCK"
        elif vol_ratio >= 1.30:
            vol_prof = "EXPANDING"
        elif vol20 >= 0.28:
            vol_prof = "ELEVATED"
        elif vol20 <= 0.16:
            vol_prof = "CALM"
        else:
            vol_prof = "NORMAL"

        bench_r21 = pct_change(bench_closes, 21)
        sec_r21 = pct_change(sec_closes, 21) if len(sec_closes) >= 22 else bench_r21
        r21 = pct_change(closes, 21)
        rs_nifty = r21 - bench_r21
        rs_sector = r21 - sec_r21

        sec_rank: int | None = None
        if market_state is not None:
            for sm in market_state.sectors:
                if sm.sector == candidate.sector:
                    sec_rank = sm.rank
                    break

        # 5. Correlation & Beta
        corr_nifty, beta_nifty = pearson_corr_and_beta(closes, bench_closes, 63)
        port_corrs: list[float] = []
        for p_sym, p_bars in (portfolio_candles or {}).items():
            if p_sym == candidate.instrument or len(p_bars) < 25:
                continue
            p_closes = [float(b.close) for b in p_bars if b.close > 0]
            c_val, _ = pearson_corr_and_beta(closes, p_closes, 63)
            port_corrs.append(c_val)
        avg_port_corr = float(sum(port_corrs) / len(port_corrs)) if port_corrs else 0.0

        # 6. Liquidity & realistic Upstox CNC transaction cost
        turnovers = [float(b.close) * float(b.volume) for b in symbol_candles[-20:] if b.close > 0]
        avg_turnover_inr = float(sum(turnovers) / len(turnovers)) if turnovers else 0.0
        # Dynamic slippage bps: 5 bps base + liquidity/volatility adjustments
        illiq_add = (
            5.0
            if avg_turnover_inr < 100_000_000.0
            else (2.0 if avg_turnover_inr < 250_000_000.0 else 0.0)
        )
        vol_add = max(0.0, (vol20 - 0.22) * 20.0)
        est_slip_bps = 5.0 + illiq_add + vol_add
        rt_cost_inr, rt_cost_pct, _ = estimate_delivery_round_trip_cost(
            entry_price=last_px,
            exit_price=last_px,
            notional_inr=self._ref_notional,
            slippage_bps_per_side=est_slip_bps,
        )

        # 7. Recent behavior & anomalous movements
        arr = np.asarray(closes[-11:], dtype=float)
        rets_10 = np.abs(np.diff(arr) / arr[:-1]) * 100.0 if len(arr) >= 2 else np.array([0.0])
        max_1d_abs = float(np.max(rets_10))

        gaps: list[float] = []
        recent_bars = symbol_candles[-21:]
        for i in range(1, len(recent_bars)):
            prev_c = recent_bars[i - 1].close
            if prev_c > 0:
                gaps.append((recent_bars[i].open / prev_c - 1.0) * 100.0)
        if len(gaps) >= 5:
            gap_sd = float(np.std(np.asarray(gaps[:-1], dtype=float), ddof=1))
            gap_mean = float(np.mean(np.asarray(gaps[:-1], dtype=float)))
            gap_z = (gaps[-1] - gap_mean) / gap_sd if gap_sd > 1e-6 else 0.0
        else:
            gap_z = 0.0

        anomalies: list[str] = []
        if max_1d_abs >= 7.0:
            anomalies.append(f"large_1d_swing_10d:{max_1d_abs:.2f}%")
        if abs(gap_z) >= 2.8:
            anomalies.append(f"abnormal_opening_gap:z={gap_z:+.2f}")
        if vol_prof == "SHOCK":
            anomalies.append(f"volatility_shock:vol20={vol20:.1%}")

        # 8. Traceable findings, risk flags & validation score
        findings = [
            f"Multi-TF alignment={alignment_score:.0%} (5d={r5:+.2f}%, 20d={r20:+.2f}%, "
            f"63d={r63:+.2f}%, distSMA50={d50:+.2f}%, distSMA200={d200:+.2f}%).",
            f"Trend quality: 63d R2={r2_63:.2f}, 20d EffRatio={eff_20:.2f}, ADX14={adx_14:.1f}.",
            f"Levels: support={support:.2f} (-{dist_sup_pct:.2f}%), "
            f"resistance={resistance:.2f} (+{dist_res_pct:.2f}%), "
            f"ATR14={atr14:.2f} ({atr14_pct:.2f}%).",
            f"Volume & RS: vol5/20={vol_ratio_5_20:.2f}x, up/down={up_down_vol:.2f}x, "
            f"RS_Nifty={rs_nifty:+.2f}%, RS_Sector={rs_sector:+.2f}%.",
            f"Costs (Upstox CNC Rs {self._ref_notional:,.0f}): round-trip={rt_cost_pct:.2f}% "
            f"(Rs {rt_cost_inr:.2f}, slip={est_slip_bps:.1f}bps/side).",
        ]

        risk_flags: list[str] = list(anomalies)
        if avg_turnover_inr < self._min_turnover_inr:
            risk_flags.append(
                f"low_turnover:{avg_turnover_inr / 1e7:.2f}Cr<{self._min_turnover_inr / 1e7:.2f}Cr"
            )
        if dist_res_pct < 0.75 and d50 > 8.0:
            risk_flags.append(
                f"overhead_resistance_close:headroom={dist_res_pct:.2f}%,distSMA50={d50:+.1f}%"
            )
        if avg_port_corr >= 0.72:
            risk_flags.append(f"high_portfolio_corr:{avg_port_corr:.2f}")
        if rt_cost_pct >= 1.25:
            risk_flags.append(f"elevated_cost_drag:{rt_cost_pct:.2f}%")
        if vol_prof in {"EXPANDING", "SHOCK"}:
            risk_flags.append(f"vol_profile_{vol_prof}:ratio={vol_ratio:.2f}")

        # Research score & hard pass gate
        r_score = (
            0.25 * alignment_score
            + 0.25 * min(1.0, r2_63)
            + 0.15 * min(1.0, adx_14 / 35.0)
            + 0.15 * (1.0 if volume_confirmed else 0.35)
            + 0.20 * max(0.0, min(1.0, (rs_nifty + 5.0) / 15.0))
        )
        r_score -= 0.08 * len(anomalies)
        if avg_port_corr >= 0.72:
            r_score -= 0.08

        hard_fail = (
            avg_turnover_inr < self._min_turnover_inr
            or vol_prof == "SHOCK"
            or (abs(gap_z) >= 4.0 and not volume_confirmed)
        )
        passed = (not hard_fail) and r_score >= 0.38

        dq_pen = market_state.data_quality.confidence_penalty if market_state is not None else 0.0
        confidence = max(0.08, min(0.95, r_score * (1.0 - dq_pen)))
        uncertainty = max(0.05, min(0.95, 1.0 - confidence + (0.08 if anomalies else 0.0)))

        invalidation = [
            f"Close below support {support:.2f} or 2xATR {max(0.0, last_px - 2.0 * atr14):.2f}",
            f"20d realized vol expands above {max(0.35, vol20 * 1.45):.0%}",
            "MarketState enters CONFIRMED_BEAR or ABNORMAL",
        ]

        return StockResearchDossier(
            candidate_id=candidate.candidate_id,
            instrument=candidate.instrument,
            sector=candidate.sector,
            last_price=last_px,
            market_regime=regime,
            ret_5d_pct=r5,
            ret_20d_pct=r20,
            ret_63d_pct=r63,
            ret_126d_pct=r126,
            dist_sma20_pct=d20,
            dist_sma50_pct=d50,
            dist_sma200_pct=d200,
            timeframe_alignment_score=alignment_score,
            trend_r2_63d=r2_63,
            efficiency_ratio_20d=eff_20,
            adx_proxy_14=adx_14,
            support_level=support,
            resistance_level=resistance,
            dist_to_support_pct=dist_sup_pct,
            dist_to_resistance_pct=dist_res_pct,
            atr_14=atr14,
            atr_14_pct=atr14_pct,
            volume_ratio_5_20=vol_ratio_5_20,
            up_down_volume_ratio_20d=up_down_vol,
            volume_confirmed=volume_confirmed,
            vol_20d=vol20,
            vol_63d=vol63,
            vol_ratio_20_63=vol_ratio,
            volatility_profile=vol_prof,
            rs_vs_nifty_21d_pct=rs_nifty,
            rs_vs_sector_21d_pct=rs_sector,
            sector_rank=sec_rank,
            corr_to_nifty_63d=corr_nifty,
            beta_to_nifty_63d=beta_nifty,
            avg_corr_to_portfolio_63d=avg_port_corr,
            avg_daily_turnover_inr=avg_turnover_inr,
            estimated_slippage_bps=est_slip_bps,
            estimated_round_trip_cost_pct=rt_cost_pct,
            estimated_round_trip_cost_inr=rt_cost_inr,
            max_1d_abs_return_10d_pct=max_1d_abs,
            gap_zscore=gap_z,
            anomalous_activity_flags=anomalies,
            passed_research=passed,
            research_score=r_score,
            confidence=confidence,
            uncertainty=uncertainty,
            invalidation_conditions=invalidation,
            key_findings=findings,
            risk_flags=risk_flags,
            evidence_refreshed=evidence_refreshed,
            researched_at=ts,
            pullback_from_20d_high_pct=pb_20d_high,
            extension_atr_sma20=ext_atr_20,
            extension_atr_sma50=ext_atr_50,
            consolidation_range_5d_atr=rng5_atr,
            breakout_retest_detected=breakout_retest,
        )

    async def investigate_and_publish(
        self,
        *,
        candidate: OpportunityCandidate,
        symbol_candles: list[Candle],
        benchmark_candles: list[Candle],
        sector_candles: list[Candle] | None = None,
        portfolio_candles: dict[str, list[Candle]] | None = None,
        live_price: float | None = None,
        market_state: MarketState | None = None,
        evidence_refreshed: bool = False,
        now: datetime | None = None,
    ) -> StockResearchDossier:
        dossier = self.investigate(
            candidate=candidate,
            symbol_candles=symbol_candles,
            benchmark_candles=benchmark_candles,
            sector_candles=sector_candles,
            portfolio_candles=portfolio_candles,
            live_price=live_price,
            market_state=market_state,
            evidence_refreshed=evidence_refreshed,
            now=now,
        )
        self._dossiers_by_candidate[candidate.candidate_id] = dossier

        if self._store is not None:
            cand_copy = OpportunityCandidate.from_dict(candidate.to_dict())
            cand_copy.status = (
                candidate.status.__class__.RESEARCHED
                if dossier.passed_research
                else candidate.status.__class__.REJECTED
            )
            if not dossier.passed_research:
                cand_copy.rejection_reasons.extend(dossier.risk_flags or ["failed_research_gate"])
            self._store.save_opportunity_candidate(cand_copy)
            self._store.save_research_dossier(dossier)

        ts = dossier.researched_at
        if dossier.passed_research:
            await self._bus.publish(
                build_event(
                    EventType.STOCK_RESEARCH_COMPLETED,
                    source_agent=self.name,
                    instrument=dossier.instrument,
                    priority=EventPriority.NORMAL,
                    dedup_key=(
                        f"res_ok:{dossier.candidate_id}:{'ref' if evidence_refreshed else 'init'}"
                    ),
                    ttl_seconds=600.0,
                    payload={
                        "dossier": dossier,
                        "candidate": candidate,
                        "market_state": market_state,
                    },
                    now=ts,
                )
            )
        else:
            await self._bus.publish(
                build_event(
                    EventType.STOCK_RESEARCH_FAILED,
                    source_agent=self.name,
                    instrument=dossier.instrument,
                    priority=EventPriority.NORMAL,
                    dedup_key=f"res_fail:{dossier.candidate_id}",
                    ttl_seconds=600.0,
                    payload={
                        "dossier": dossier.to_dict(),
                        "risk_flags": dossier.risk_flags,
                    },
                    now=ts,
                )
            )
        return dossier
