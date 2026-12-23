# Opportunity Discovery (Loop C) & Stock Research Specification

**Modules:** [`agents/opportunity_discovery.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/opportunity_discovery.py), [`agents/stock_research.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/stock_research.py), [`agents/_quant_helpers.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/_quant_helpers.py)

---

## 1. Loop C: `OpportunityDiscoveryAgent` (`loop_c_opportunity_discovery`)

### Event Subscriptions
`MARKET_SNAPSHOT_READY`, `MARKET_OBSERVATION_UPDATED`, `MARKET_REGIME_CHANGED`, `SECTOR_ROTATION_DETECTED`, `VOLATILITY_EXPANSION_DETECTED`, `LIQUIDITY_DETERIORATION`, `MARKET_ANOMALY_DETECTED`.

### 11 Quantitative Screening Dimensions
1. **Relative Strength vs Nifty & Sector:** `rs_nifty_21d_pct`, `rs_nifty_63d_pct`, `rs_sector_21d_pct`.
2. **Price & Volume Behaviour:** 5d/21d/63d/126d returns, `volume_ratio_5_20`.
3. **Volatility-Adjusted Momentum:** `vol_adj_momentum = (ret_63d_pct / 100) / max(0.05, vol_63d)`.
4. **Breakout Potential:** causal `dist_50d_high_pct` excluding current bar's intraday high (`candles[-51:-1]`).
5. **Mean-Reversion Potential:** 14d Wilder RSI (`rsi_14`) and 20d z-score (`zscore_20d`) paired with `dist_sma200_pct`.
6. **Trend Quality:** 63d log-price regression $R^2$ (`trend_r2_63d`), annualized log slope, and 20d Kaufman `efficiency_ratio_20d`.
7. **Liquidity:** 20d mean rupee turnover `avg_daily_turnover_inr` (default floor ₹5 Cr/day).
8. **Unusual Activity:** `vol_zscore` (latest bar volume vs trailing 20d mean/std) + `last_1d_ret_pct`.
9. **Sector & Market Context:** `sector_rank` & `sector_rs_21d_pct` resolved dynamically from `MarketState.sectors`.
10. **Market Regime Compatibility:** Scales score by `regime_compat` (`1.05` `TRENDING_BULL`, `0.95` MR/RS in `SIDEWAYS_RANGE`, `0.80` transition/high-vol bull, `0.45` only MR in `CONFIRMED_BEAR`).
11. **Existing Portfolio Exposure:** Queries `portfolio_exposure_provider` for current symbol & sector weights.

### Explicit False-Positive Rejection Gates
- `insufficient_history`: `< 65` daily bars or `last_price <= 0`.
- `illiquid_turnover`: `avg_daily_turnover_inr < min_daily_turnover_inr`.
- `position_cap_reached` / `sector_concentration_cap`: weight `>= max_position_weight` (15%) or `>= max_sector_weight` (30%).
- `data_source_outage` / `market_regime_abnormal` / `market_vol_shock`.
- `overextended_chase`: `dist_sma50 > 22.0%` and `rsi_14 > 78.0`.
- `erratic_spike_low_r2`: `abs(last_1d_ret) >= 9.0%` and `trend_r2_63d < 0.25`.
- `noisy_price_path_low_trend_r2`: non-MR candidates with `(r2_63 < 0.20 and not BREAKOUT)` OR `vol_20d > 0.65` OR `(eff_20 < 0.12 and r2_63 < 0.85)`.
- `regime_incompatible`: non-MR setups rejected in `CONFIRMED_BEAR`.

### Invalidation on Incoming Shifts
Re-checks active candidates on regime/vol/liquidity/anomaly or price drop below `stop_floor_price` (`last_px - 2 * ATR14`), updating SQLite to `INVALIDATED` and emitting `OPPORTUNITY_INVALIDATED`.

---

## 2. Stock Research Agent (`stock_research_agent`)

### Traceable `StockResearchDossier` Analytics
- **Multi-Timeframe Alignment:** `ret_5d_pct`, `ret_20d_pct`, `ret_63d_pct`, `ret_126d_pct`, `dist_sma20/50/200_pct`, fraction aligned positive (`timeframe_alignment_score`), `trend_r2_63d`, `efficiency_ratio_20d`, 14d Wilder `adx_proxy_14`.
- **Levels & ATR:** causal prior 20d low (`support_level`), prior 50d high (`resistance_level`), percentage headroom (`dist_to_support_pct`, `dist_to_resistance_pct`), `atr_14` & `atr_14_pct`.
- **Volume Confirmation:** `volume_ratio_5_20 >= 0.95` AND 20d up-bar vs down-bar volume ratio `up_down_volume_ratio_20d >= 0.90`.
- **Cross-Asset & Portfolio Correlation:** 63d `corr_to_nifty_63d`, `beta_to_nifty_63d`, and `avg_corr_to_portfolio_63d`.
- **Upstox CNC Cost & Dynamic Slippage Model:** Uses `CostModel.upstox_delivery()` (0.1% STT buy & sell, ₹20 capped brokerage, NSE txn, SEBI, IPFT, stamp duty, ₹20 sell DP + 18% GST) + `slippage_bps = 5.0 + illiquidity_surcharge + vol_surcharge` across `reference_notional_inr`.
- **Anomaly Detection:** `max_1d_abs_return_10d_pct >= 7.0%`, overnight `abs(gap_zscore) >= 2.8`, or `vol_profile == "SHOCK"`.
- **Targeted Re-Verification Loop:** Subscribes to `EVIDENCE_REQUESTED` and performs up to **1 refresh per candidate** (`evidence_refreshed=True`) against latest cached candles before re-emitting `STOCK_RESEARCH_COMPLETED`.
