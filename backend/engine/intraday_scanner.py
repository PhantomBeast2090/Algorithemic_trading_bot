"""Intraday Opportunity Discovery System (Phase I-2).

Strictly intraday-only (zero CNC swing coupling):
- Tiered liquid NSE universe (Tier 1 Nifty 50 / liquid majors + Tier 2 vetted F&O/high-beta)
- Pre-market discovery (gaps, prior movers, relative strength, vol compression, sector leads)
- Continuous live intraday scanner (RVOL, momentum, breakouts/breakdowns, VWAP reclaim/reject,
  opening-range breaks, pullbacks, volatility expansion, reversals, sector alignment)
- Cost-aware ranking by expected net INR opportunity using ``CostModel.upstox_intraday()``
- Two-way (LONG + SHORT MIS) candidate emission gated by explicit ``mis_short_eligible``
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from backend.marketdata.models import Candle
from backtesting.costs import CostModel


class UniverseTier(StrEnum):
    TIER_1 = "TIER_1"
    TIER_2 = "TIER_2"


@dataclass(slots=True, frozen=True)
class IntradayInstrument:
    symbol: str
    instrument_token: str
    sector: str
    tier: UniverseTier
    mis_short_eligible: bool = True
    is_fno: bool = True


# Default liquid NSE intraday universe (verified Upstox NSE_EQ ISIN mappings).
DEFAULT_INTRADAY_UNIVERSE: tuple[IntradayInstrument, ...] = (
    # Tier 1: Core ultra-liquid Nifty 50 leaders
    IntradayInstrument("RELIANCE", "NSE_EQ|INE002A01018", "ENERGY", UniverseTier.TIER_1),
    IntradayInstrument("HDFCBANK", "NSE_EQ|INE040A01034", "BANKING", UniverseTier.TIER_1),
    IntradayInstrument("ICICIBANK", "NSE_EQ|INE090A01021", "BANKING", UniverseTier.TIER_1),
    IntradayInstrument("SBIN", "NSE_EQ|INE062A01020", "BANKING", UniverseTier.TIER_1),
    IntradayInstrument("AXISBANK", "NSE_EQ|INE238A01034", "BANKING", UniverseTier.TIER_1),
    IntradayInstrument("KOTAKBANK", "NSE_EQ|INE237A01036", "BANKING", UniverseTier.TIER_1),
    IntradayInstrument("INFY", "NSE_EQ|INE009A01021", "IT", UniverseTier.TIER_1),
    IntradayInstrument("TCS", "NSE_EQ|INE467B01029", "IT", UniverseTier.TIER_1),
    IntradayInstrument("HCLTECH", "NSE_EQ|INE860A01027", "IT", UniverseTier.TIER_1),
    IntradayInstrument("TECHM", "NSE_EQ|INE669C01036", "IT", UniverseTier.TIER_1),
    IntradayInstrument("WIPRO", "NSE_EQ|INE075A01022", "IT", UniverseTier.TIER_1),
    IntradayInstrument("ITC", "NSE_EQ|INE154A01025", "FMCG", UniverseTier.TIER_1),
    IntradayInstrument("TATASTEEL", "NSE_EQ|INE081A01020", "METALS", UniverseTier.TIER_1),
    IntradayInstrument("HINDALCO", "NSE_EQ|INE038A01020", "METALS", UniverseTier.TIER_1),
    IntradayInstrument("VEDL", "NSE_EQ|INE205A01025", "METALS", UniverseTier.TIER_1),
    IntradayInstrument("ADANIENT", "NSE_EQ|INE423A01024", "INFRA", UniverseTier.TIER_1),
    IntradayInstrument("ADANIPORTS", "NSE_EQ|INE742F01042", "INFRA", UniverseTier.TIER_1),
    # Tier 2: High-beta / liquid movers admitted when liquidity, spread & data pass
    IntradayInstrument("INDIGO", "NSE_EQ|INE646L01027", "AVIATION", UniverseTier.TIER_2),
    IntradayInstrument("ETERNAL", "NSE_EQ|INE758T01015", "CONSUMER_TECH", UniverseTier.TIER_2),
    IntradayInstrument("PAYTM", "NSE_EQ|INE982J01020", "FINTECH", UniverseTier.TIER_2),
    IntradayInstrument("JIOFIN", "NSE_EQ|INE758E01017", "FINANCIAL_SERVICES", UniverseTier.TIER_2),
    IntradayInstrument("DLF", "NSE_EQ|INE271C01023", "REALTY", UniverseTier.TIER_2),
    IntradayInstrument("PNB", "NSE_EQ|INE160A01022", "BANKING", UniverseTier.TIER_2),
    IntradayInstrument("BANKBARODA", "NSE_EQ|INE028A01039", "BANKING", UniverseTier.TIER_2),
    IntradayInstrument("CANBK", "NSE_EQ|INE476A01022", "BANKING", UniverseTier.TIER_2),
    IntradayInstrument("IDFCFIRSTB", "NSE_EQ|INE092T01019", "BANKING", UniverseTier.TIER_2),
    IntradayInstrument("FEDERALBNK", "NSE_EQ|INE171A01029", "BANKING", UniverseTier.TIER_2),
    IntradayInstrument("SAIL", "NSE_EQ|INE114A01011", "METALS", UniverseTier.TIER_2),
    IntradayInstrument(
        "IDEA", "NSE_EQ|INE669E01016", "TELECOM", UniverseTier.TIER_2, mis_short_eligible=False
    ),
)


@dataclass(slots=True, frozen=True)
class PreMarketCandidate:
    instrument_token: str
    symbol: str
    sector: str
    gap_pct: float
    prev_return_pct: float
    rel_strength_pct: float
    atr_pct: float
    volume_ratio: float
    tags: tuple[str, ...]
    score: float


@dataclass(slots=True, frozen=True)
class IntradayOpportunityCandidate:
    timestamp: datetime
    instrument_token: str
    symbol: str
    sector: str
    tier: UniverseTier
    direction: str  # "LONG" or "SHORT"
    price: float
    atr_pct: float
    rvol: float
    spread_bps: float | None
    vwap_dev_pct: float
    session_return_pct: float
    sector_rs_pct: float
    setup_types: tuple[str, ...]
    expected_gross_bps: float
    estimated_cost_bps: float
    expected_net_bps: float
    expected_net_inr: float
    rank_score: float
    selected: bool
    selection_reason: str = ""
    rejection_reason: str = ""
    reference_notional_inr: float = 25_000.0
    stop_distance_pct: float = 0.0
    mis_short_eligible: bool = True


@dataclass(slots=True)
class ScannerConfig:
    min_adv_turnover_inr: float = 250_000_000.0  # Rs 25 Cr
    max_spread_bps: float = 10.0
    min_atr_pct: float = 0.25
    max_atr_pct: float = 6.5
    max_cost_drag_ratio: float = 0.45  # est RT cost / expected gross move
    min_rvol_tier2: float = 1.1
    reference_notional_inr: float = 25_000.0
    default_slippage_bps_per_side: float = 5.0
    opening_candles: int = 3
    allow_short: bool = True
    max_candidates: int = 10


def _compute_vwap(candles: Sequence[Candle]) -> float:
    num = 0.0
    den = 0.0
    for c in candles:
        typ = (c.high + c.low + c.close) / 3.0
        vol = max(0, c.volume)
        num += typ * vol
        den += vol
    if den > 0:
        return num / den
    return candles[-1].close if candles else 0.0


def _compute_atr_pct(candles: Sequence[Candle], period: int = 14) -> float:
    if len(candles) < 2 or candles[-1].close <= 0:
        return 0.0
    trs: list[float] = []
    for prev, cur in zip(candles, candles[1:], strict=False):
        tr = max(
            cur.high - cur.low,
            abs(cur.high - prev.close),
            abs(cur.low - prev.close),
        )
        trs.append(tr)
    window = trs[-period:]
    if not window:
        return 0.0
    return (sum(window) / len(window)) / candles[-1].close * 100.0


def _compute_rvol(candles: Sequence[Candle], lookback: int = 12) -> float:
    if len(candles) < 3:
        return 0.0
    latest_vol = candles[-1].volume
    if latest_vol <= 0:
        return 0.0
    hist = [c.volume for c in candles[-(lookback + 1) : -1] if c.volume > 0]
    if not hist:
        return 0.0
    avg = sum(hist) / len(hist)
    return (latest_vol / avg) if avg > 0 else 0.0


class PreMarketScanner:
    """Computes pre-market gaps, prior movers, RS & compression (graceful on missing data)."""

    def __init__(self, universe: Sequence[IntradayInstrument] = DEFAULT_INTRADAY_UNIVERSE) -> None:
        self._universe = {inst.instrument_token: inst for inst in universe}
        self._last_results: list[PreMarketCandidate] = []

    @property
    def last_results(self) -> list[PreMarketCandidate]:
        return list(self._last_results)

    def scan(
        self,
        *,
        daily_history: Mapping[str, Sequence[Candle]] | None = None,
        indicative_opens: Mapping[str, float] | None = None,
        benchmark_daily: Sequence[Candle] | None = None,
    ) -> list[PreMarketCandidate]:
        if not daily_history:
            self._last_results = []
            return []
        bench_ret = 0.0
        if benchmark_daily and len(benchmark_daily) >= 2 and benchmark_daily[-2].close > 0:
            bench_ret = (benchmark_daily[-1].close / benchmark_daily[-2].close - 1.0) * 100.0

        results: list[PreMarketCandidate] = []
        for token, inst in self._universe.items():
            bars = daily_history.get(token)
            if not bars or len(bars) < 2:
                continue
            prev_close = bars[-1].close
            prev_prev = bars[-2].close
            if prev_close <= 0 or prev_prev <= 0:
                continue
            prev_ret = (prev_close / prev_prev - 1.0) * 100.0
            rs = prev_ret - bench_ret
            open_px = (indicative_opens or {}).get(token, prev_close)
            gap_pct = (open_px / prev_close - 1.0) * 100.0 if open_px > 0 else 0.0
            atr_pct = _compute_atr_pct(bars, 14)
            hist_vols = [b.volume for b in bars[-21:-1] if b.volume > 0]
            vol_ratio = (
                bars[-1].volume / (sum(hist_vols) / len(hist_vols))
                if hist_vols and bars[-1].volume > 0
                else 0.0
            )
            tags: list[str] = []
            if gap_pct >= 0.5:
                tags.append("GAP_UP")
            elif gap_pct <= -0.5:
                tags.append("GAP_DOWN")
            if abs(prev_ret) >= 1.5:
                tags.append("PRIOR_MOVER")
            if rs >= 1.0:
                tags.append("RS_LEADER")
            elif rs <= -1.0:
                tags.append("RS_LAGGARD")
            if vol_ratio >= 1.4:
                tags.append("VOL_EXPANSION")
            if len(bars) >= 8:
                recent_range = bars[-1].high - bars[-1].low
                prior_ranges = [b.high - b.low for b in bars[-8:-1]]
                if prior_ranges and recent_range < min(prior_ranges):
                    tags.append("NR7_COMPRESSION")

            score = (
                abs(gap_pct) * 2.0
                + abs(rs) * 1.5
                + max(0.0, vol_ratio - 1.0)
                + (1.0 if "NR7_COMPRESSION" in tags else 0.0)
            )
            results.append(
                PreMarketCandidate(
                    instrument_token=token,
                    symbol=inst.symbol,
                    sector=inst.sector,
                    gap_pct=round(gap_pct, 2),
                    prev_return_pct=round(prev_ret, 2),
                    rel_strength_pct=round(rs, 2),
                    atr_pct=round(atr_pct, 2),
                    volume_ratio=round(vol_ratio, 2),
                    tags=tuple(tags),
                    score=round(score, 3),
                )
            )
        results.sort(key=lambda r: (-r.score, r.symbol))
        self._last_results = results
        return results


class IntradayOpportunityScanner:
    """Continuously scans Tier-1 & Tier-2 liquid NSE equities for long/short setups."""

    def __init__(
        self,
        *,
        universe: Sequence[IntradayInstrument] = DEFAULT_INTRADAY_UNIVERSE,
        config: ScannerConfig | None = None,
        cost_model: CostModel | None = None,
    ) -> None:
        self._universe: dict[str, IntradayInstrument] = {
            inst.instrument_token: inst for inst in universe
        }
        self._config = config or ScannerConfig()
        self._cost_model = cost_model or CostModel.upstox_intraday()

    @property
    def universe(self) -> dict[str, IntradayInstrument]:
        return dict(self._universe)

    def scan(
        self,
        *,
        candles_by_token: Mapping[str, Sequence[Candle]],
        spreads_bps: Mapping[str, float] | None = None,
        adv_turnover_inr: Mapping[str, float] | None = None,
        existing_positions: Mapping[str, object] | None = None,
        now: datetime | None = None,
    ) -> list[IntradayOpportunityCandidate]:
        ts = now or datetime.now(UTC)
        cfg = self._config
        held = set(existing_positions or {})

        # Compute session returns per token and per sector for relative strength.
        session_rets: dict[str, float] = {}
        sector_buckets: dict[str, list[float]] = {}
        for token, inst in self._universe.items():
            bars = candles_by_token.get(token)
            if not bars:
                continue
            first_open = bars[0].open
            last_close = bars[-1].close
            if first_open > 0 and last_close > 0:
                ret = (last_close / first_open - 1.0) * 100.0
                session_rets[token] = ret
                sector_buckets.setdefault(inst.sector, []).append(ret)
        sector_avg = {sec: sum(vals) / len(vals) for sec, vals in sector_buckets.items() if vals}

        all_candidates: list[IntradayOpportunityCandidate] = []
        for token, inst in self._universe.items():
            bars = candles_by_token.get(token)
            if not bars or len(bars) < max(3, cfg.opening_candles + 1):
                continue
            last = bars[-1]
            if not math.isfinite(last.close) or last.close <= 0:
                continue

            spread = (spreads_bps or {}).get(token)
            adv = (adv_turnover_inr or {}).get(token)
            atr_pct = _compute_atr_pct(bars, 14)
            rvol = _compute_rvol(bars)
            vwap = _compute_vwap(bars)
            vwap_dev_pct = ((last.close - vwap) / vwap * 100.0) if vwap > 0 else 0.0
            sess_ret = session_rets.get(token, 0.0)
            sec_rs = sess_ret - sector_avg.get(inst.sector, 0.0)

            or_bars = bars[: cfg.opening_candles]
            or_high = max(b.high for b in or_bars)
            or_low = min(b.low for b in or_bars)
            prev_bars = bars[:-1]
            prev_high = max(b.high for b in prev_bars[-15:])
            prev_low = min(b.low for b in prev_bars[-15:])

            # Detect directional setups (both LONG and SHORT).
            long_setups: list[str] = []
            short_setups: list[str] = []
            if last.close > or_high:
                long_setups.append("ORB_LONG")
            if last.close < or_low:
                short_setups.append("ORB_SHORT")
            if last.close > prev_high:
                long_setups.append("BREAKOUT_LONG")
            if last.close < prev_low:
                short_setups.append("BREAKOUT_SHORT")
            if rvol >= 1.5 and (last.high - last.low) > 0:
                bar_pos = (last.close - last.low) / (last.high - last.low)
                if bar_pos >= 0.7 and last.close > last.open:
                    long_setups.append("VOL_EXPANSION_LONG")
                elif bar_pos <= 0.3 and last.close < last.open:
                    short_setups.append("VOL_EXPANSION_SHORT")
            if vwap_dev_pct >= 0.15 and sec_rs >= 0.35:
                long_setups.append("RS_LEADER")
            if vwap_dev_pct <= -0.15 and sec_rs <= -0.35:
                short_setups.append("RS_LAGGARD")
            if len(bars) >= 3:
                if bars[-2].close < vwap and last.close > vwap:
                    long_setups.append("VWAP_RECLAIM")
                elif bars[-2].close > vwap and last.close < vwap:
                    short_setups.append("VWAP_REJECT")

            if not long_setups and not short_setups:
                continue

            if len(long_setups) >= len(short_setups):
                direction = "LONG"
                setups = tuple(long_setups)
            else:
                direction = "SHORT"
                setups = tuple(short_setups)

            # Cost & expected gross move estimate (never fabricated confidence!).
            qty = max(1, int(cfg.reference_notional_inr // last.close))
            notional = qty * last.close
            rt_fee = self._cost_model.round_trip_cost(
                entry_price=last.close,
                exit_price=last.close,
                quantity=qty,
                is_short=(direction == "SHORT"),
            )
            fee_bps = (rt_fee / notional * 10_000.0) if notional > 0 else 0.0
            est_slip_bps = (
                spread
                if (spread is not None and spread > 0)
                else 2.0 * cfg.default_slippage_bps_per_side
            )
            total_cost_bps = fee_bps + est_slip_bps
            stop_dist_pct = max(0.25, 2.0 * atr_pct)
            # Conservative expected gross move scaled by ATR & setup multiplicity.
            est_gross_bps = min(
                350.0,
                max(15.0, atr_pct * 100.0 * (1.2 + 0.35 * min(3, len(setups)))),
            )
            est_net_bps = est_gross_bps - total_cost_bps
            est_net_inr = notional * (est_net_bps / 10_000.0)

            rejection = ""
            if token in held:
                rejection = "already_in_position"
            elif direction == "SHORT" and (not cfg.allow_short or not inst.mis_short_eligible):
                rejection = "short_not_eligible"
            elif spread is not None and spread > cfg.max_spread_bps:
                rejection = f"wide_spread:{spread:.1f}bps"
            elif inst.tier is UniverseTier.TIER_2 and (
                (adv is not None and adv < cfg.min_adv_turnover_inr)
                or (rvol > 0 and rvol < cfg.min_rvol_tier2)
            ):
                rejection = "tier2_liquidity_or_rvol"
            elif atr_pct < cfg.min_atr_pct or atr_pct > cfg.max_atr_pct:
                rejection = f"atr_out_of_bounds:{atr_pct:.2f}%"
            elif est_gross_bps > 0 and (total_cost_bps / est_gross_bps) > cfg.max_cost_drag_ratio:
                rejection = f"cost_drag_too_high:{total_cost_bps:.1f}/{est_gross_bps:.1f}bps"
            elif est_net_inr <= 0:
                rejection = "non_positive_expected_net_inr"

            score = (
                est_net_inr
                + (15.0 if inst.tier is UniverseTier.TIER_1 else 0.0)
                + min(30.0, rvol * 10.0)
                + min(20.0, abs(sec_rs) * 15.0)
                + (10.0 * len(setups))
            )
            all_candidates.append(
                IntradayOpportunityCandidate(
                    timestamp=ts,
                    instrument_token=token,
                    symbol=inst.symbol,
                    sector=inst.sector,
                    tier=inst.tier,
                    direction=direction,
                    price=last.close,
                    atr_pct=round(atr_pct, 3),
                    rvol=round(rvol, 2),
                    spread_bps=round(spread, 2) if spread is not None else None,
                    vwap_dev_pct=round(vwap_dev_pct, 3),
                    session_return_pct=round(sess_ret, 3),
                    sector_rs_pct=round(sec_rs, 3),
                    setup_types=setups,
                    expected_gross_bps=round(est_gross_bps, 2),
                    estimated_cost_bps=round(total_cost_bps, 2),
                    expected_net_bps=round(est_net_bps, 2),
                    expected_net_inr=round(est_net_inr, 2),
                    rank_score=round(score, 2),
                    selected=False,
                    selection_reason="" if rejection else f"setups={','.join(setups)}",
                    rejection_reason=rejection,
                    reference_notional_inr=notional,
                    stop_distance_pct=round(stop_dist_pct, 3),
                    mis_short_eligible=inst.mis_short_eligible,
                )
            )

        all_candidates.sort(key=lambda c: (1 if c.rejection_reason else 0, -c.rank_score, c.symbol))
        selected_count = 0
        final: list[IntradayOpportunityCandidate] = []
        for c in all_candidates:
            if not c.rejection_reason and selected_count < cfg.max_candidates:
                selected_count += 1
                final.append(
                    IntradayOpportunityCandidate(
                        timestamp=c.timestamp,
                        instrument_token=c.instrument_token,
                        symbol=c.symbol,
                        sector=c.sector,
                        tier=c.tier,
                        direction=c.direction,
                        price=c.price,
                        atr_pct=c.atr_pct,
                        rvol=c.rvol,
                        spread_bps=c.spread_bps,
                        vwap_dev_pct=c.vwap_dev_pct,
                        session_return_pct=c.session_return_pct,
                        sector_rs_pct=c.sector_rs_pct,
                        setup_types=c.setup_types,
                        expected_gross_bps=c.expected_gross_bps,
                        estimated_cost_bps=c.estimated_cost_bps,
                        expected_net_bps=c.expected_net_bps,
                        expected_net_inr=c.expected_net_inr,
                        rank_score=c.rank_score,
                        selected=True,
                        selection_reason=c.selection_reason,
                        rejection_reason="",
                        reference_notional_inr=c.reference_notional_inr,
                        stop_distance_pct=c.stop_distance_pct,
                        mis_short_eligible=c.mis_short_eligible,
                    )
                )
            else:
                final.append(c)
        return final
