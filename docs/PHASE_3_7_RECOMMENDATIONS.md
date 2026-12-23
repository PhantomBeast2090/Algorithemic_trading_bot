# Phase 3.7 Recommendations & Next Research Gates

**Dataset:** `6f1a5cb787887fc0` (`<= 2025-06-30`, Phase 3.6 Final Holdout still strictly untouched)  
**Report Hash:** `d0341f08791a2d65`  
**Phase 4 Gate:** **DO NOT PROCEED TO PHASE 4 ML OR AUTONOMOUS EXECUTION.** Zero candidate hypotheses passed the `PROMISING` bar with positive out-of-sample net CNC excess over Equal-Weight.

---

## 1. Strategic Evidence Diagnosis

Phase 3.7 answered a fundamental question left open after Phases 3.5 and 3.6: **why did our heuristic trading engine lose money, and where does genuine statistical information actually exist in NSE large/Next-50 equities?**

1. **The existing Phase 3 strategy engine (`B01`–`B05`) must be retired from candidate alpha scoring.** Every unskipped 21d–63d breakout/trend-chasing baseline (`B01`, `B02`, `B03`, `B05`) showed negative out-of-sample rank correlation (`-0.009` to `-0.024` in `VALIDATION`, `-0.020` to `-0.030` across 7.5 years) and collapsed into `HIGH_VOL_STRESS` (`IC ~ -0.11`) and `CHOPPY_SIDEWAYS` (`IC ~ -0.05`). Furthermore, all 5 Phase 3 strategies only represent `2.181` effective independent axes.
2. **Pure CNC Equity Delivery (`0.1%` STT buy + `0.1%` STT sell + `₹23.60` DP) creates a structural frequency mismatch:** Short-term 5-to-10-day reversal (`H04`, `H03`) is the **strongest statistical predictive signal in Indian equities** (`H04` `BH q = 0.0091`, `7.5y SecNeut = +0.0321 t=+7.17`, `100%` of sectors positive), yet `81%` 5-day turnover destroys `+141.05%` gross gains under `25.17%/yr` CNC delivery fees.
3. **True Medium-Term Residual Momentum Was Masked by Intercept Identity:** Including `[1, Mkt, SecLOO]` across `[t-125..t]` forced $\sum e_s \equiv 0$, turning `H03` into 10-day residual reversal (`rho = +0.812` vs `-ret_10d`) instead of medium-term residual momentum. Meanwhile, `H01` (12-1m vol-scaled momentum, `2.09%/yr` cost drag) clearly outperformed `B01`–`B05` yet remains vulnerable to `2024–2025` momentum reversals (`VAL_LATE -0.0798`) and needs regime/reversal pairing.

---

## 2. Concrete Evidence-Backed Next Research Iteration (Pre-Phase 4)

Before ever touching ML (Phase 4) or unfreezing the Phase 3.6 Final Holdout (`2025-07-01 .. 2026-12-16`), run a tight **Phase 3.8 Alpha Refinement & Execution-Venue Separation Study**:

1. **Fix Zero-Intercept / Out-of-Sample Beta Residual Momentum (`H03_TRUE_RESID_MOM`):**
   - Estimate `[beta_mkt, beta_sec]` over `[t-251..t-126]` (or OLS without sample intercept `1`) and compute residual Sharpe over `[t-125..t-10]`. Verify low correlation with `-ret_10d`, low 20–30d turnover (`< 40%`), and stability across `2018–2022` and `2022–2025`.
2. **Test Turnover-Regulated Short-Horizon Reversal / Contrarian Execution (`H04` + Band-Rebalance):**
   - **Track A (CNC Pullback Execution Timing):** Instead of trading `H04` standalone every 5 days, use `H04` (5d oversold rank) strictly as a **buy-timing execution overlay** for slower 30d holdings (`H01` / `H03_TRUE_RESID_MOM`) — buying slow momentum leaders ONLY when 5d residual return dips (`REVERSAL_FILTER`) and capping monthly portfolio turnover below `25%` (`< 2%/yr` CNC fee drag).
   - **Track B (Separate Intraday / MIS Cost Economics Check):** Evaluate whether 1-to-5-day residual reversal (`H04` / `H03`) becomes economically viable under MIS intraday (`0.025%` sell-side-only STT, zero `₹23.60` DP charge) or equity futures/cash margin assumptions before committing live capital.
3. **Promote `MOM_VS_RESIDUAL` and `MOM_VS_BREADTH` as Mandatory Allocation Gates:**
   - Competition counterfactuals proved `MOM_VS_RESIDUAL` separated `VALIDATION` winners from laggards by **`+1.021%` per 20d period**, and `MOM_VS_BREADTH` separated `TRAIN` by **`+1.334%` (`p = 0.049`)**. Keep both explicit in `ResearchCompetitionEngine` when gating momentum capital deployment.
4. **Defensive Tilt Allocation (`H12` as Risk Overlay, Not Alpha Ranker):**
   - Use 63d volatility / downside semideviation (`H12`) as a portfolio **inverse-risk weight** and crash-regime scalar (where it delivered `7.5Y` Long-Only Sharpe `1.02`, Max DD `23.69%`, and Market-Neutral `+1.054%/30d t=+3.28`), NOT as an equal-weight alpha selector against high-beta bulls.
5. **Keep Phase 3.6 Final Holdout Strictly Locked (`> 2025-06-30`):**
   - Only open the untouched 2025–2026 Holdout ONCE after at least one refined CNC portfolio hypothesis achieves `PROMISING` status across `TRAIN` (`2018–2022`), `VAL_EARLY` (`2022–2024`), and `VAL_LATE` (`2024–2025`).

---

## 3. Approval Checklist Before Next Step

- [ ] Review all 9 Phase 3.7 reports in `docs/`.
- [ ] Decide whether to proceed with **Phase 3.8** (True Residual Momentum + Slow-Turnover Contrarian Timing + Venue-Separated MIS Reversal Study) while keeping Phase 3.6 Holdout locked and Phase 4 ML paused.
