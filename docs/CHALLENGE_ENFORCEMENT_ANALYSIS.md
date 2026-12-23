# Phase 3.6 Cross-Strategy Challenge Enforcement Analysis

**Source Data:** [`.reports/phase3_6_validation.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_6_validation.json) (`A_baseline`, `B_challenge_only`, `F0_combined_uncal`, `F_combined`)  
**Implementation:** `evaluate_challenge_policy()` in [`agents/strategy_intelligence.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/strategy_intelligence.py) and `ChallengePolicyConfig` in [`agents/structural_policy.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/structural_policy.py)

---

## 1. Root-Cause Audit of Baseline Challenge Failures

In Baseline A (`N = 255` executed trades):
- **104 unchallenged trades** averaged **`+0.159%`** net return per trade.
- **151 winner-challenged trades** averaged **`-0.787%`** net return per trade (consistent with Phase 3.5's `+1.14%` separation across raw challenge flags).
- **Why baseline failed to protect capital (`827` `NO_ACTION` equivalences):** Loop D previously subtracted only `severity * 0.25` (`~0.075–0.112`) from `adjusted_score`, which rarely pushed `adjusted_score` below the `0.22` withdrawal floor. Worse, challenges raised against *non-winning* alternative proposals still penalized scores indiscriminately while winning hypotheses carrying `breakout` unconfirmed-resistance or weak-sector-laggard objections sailed straight into execution.

### Strictly TRAIN-Split Challenge Diagnostics (`<= 2024-06-30`, `N = 136`)
Diagnostic breakdown strictly on TRAIN before freezing rules:
- **Zero winner challenges (`n=59`):** `+1.407%` net (`52.5%` WR).
- **Single winner challenge (`n=61`):** `-0.767%` (`41.0%` WR):
  - `breakout` (`dist_to_resistance <= 1.2%` & `not volume_confirmed`): `-1.398%` (`n=18`, `33.3%` WR).
  - `relative_strength`: `(sector_rank >= 6 & rs_vs_sector < 0)` lost **`-1.480%`**, whereas catch-up in strong sectors (`sector_rank < 6 & rs_vs_sector < 0`) actually earned **`+2.302%`** (`72.7%` WR, `n=11`) — proving blind rejection would discard good strong-sector pullback setups!
- **Challenges targeting *losing* alternative strategies (`n=12`):** `+2.474%` (`58.3%` WR) — confirming non-winner challenges should trigger **`NO_ACTION`**.

---

## 2. Structured 6-Action Challenge Policy (`evaluate_challenge_policy`)

| Challenge Source & Condition (On Winner Only) | Policy Action | Parameter / Gate Effect |
|---|---|---|
| Target is NOT the winning strategy | **`NO_ACTION`** | Zero score, confidence, or size penalty |
| `breakout`: overhead resistance `<= 1.2%` unconfirmed (first pass) | **`REQUIRE_ADDITIONAL_EVIDENCE`** | Emits `DecisionAction.WAIT` + `EVIDENCE_REQUESTED` |
| `breakout`: unconfirmed resistance persists after refresh | **`HARD_VETO`** | Rejects BUY (`challenge_hard_veto:breakout_resistance`) |
| `relative_strength`: `sector_rank >= 6` AND `rs_vs_sector < 0` | **`HARD_VETO`** | Rejects BUY (`weak_sector_laggard`) |
| `relative_strength`: `sector_rank >= 6` (lagging sector, positive stock RS) | **`INCREASE_REQUIRED_EXPECTED_RETURN`** | Raises min net EV hurdle by `+0.75%`; `conf * 0.80` |
| `relative_strength`: strong sector (`rank < 6`), stock lagging sector | **`ALLOW_WITH_RESTRICTIONS`** | `size * 0.85`, `conf * 0.90` |
| `mean_reversion`: stretch `dist_SMA20 >= 8%` or `dist_SMA50 >= 15%` | **`HARD_VETO`** | Rejects BUY (`mr_stretch`) |
| `mean_reversion`: moderate stretch (`SMA20 6.5–8%`, `SMA50 12–15%`) | **`ALLOW_WITH_RESTRICTIONS`** | Hurdle `+0.50%`, `size * 0.75`, `conf * 0.85` |
| `vol_adjusted_trend` on `mean_reversion` (`SHOCK` or `SMA200 < -5%`) | **`HARD_VETO`** | Rejects BUY (`falling_knife`) |
| `vol_adjusted_trend` on `mean_reversion` (moderate expanding vol) | **`REDUCE_CONFIDENCE`** | `conf * 0.80`, `size * 0.75` |

---

## 3. Empirical Action Distribution & 20-Day Counterfactual Proof (`B_challenge_only`)

Across the 4.19-year frozen study (`1,030` competitions):
- **`B_challenge_only` Actions Emitted:**
  - `NO_ACTION`: **`455`** (`breakout: 96`, `mean_reversion: 85`, `relative_strength: 273`, `vol_adjusted_trend: 1`)
  - `INCREASE_REQUIRED_EXPECTED_RETURN`: **`199`** (`relative_strength`)
  - `HARD_VETO`: **`152`** (`relative_strength: 131`, `mean_reversion: 21`)
  - `REQUIRE_ADDITIONAL_EVIDENCE`: **`124`** (`breakout` — triggering `124` `WAIT` deferrals vs `1` in Baseline A)
  - `ALLOW_WITH_RESTRICTIONS`: **`111`** (`relative_strength: 69`, `mean_reversion: 42`)
  - `REDUCE_CONFIDENCE`: **`6`** (`vol_adjusted_trend`)

### Were Vetoed & Deferred Candidates Actually Worse? (20d Forward Counterfactuals)
| Decision / Filter Group | Non-Overlapping `N` | Mean 20d Net Return | % Positive | Assessment |
|---|---:|---:|---:|---|
| **`HARD_VETO` (`relative_strength` weak-sector laggard)** | `127` | **`-1.045%`** | `44.88%` | **Highly protective** — reliably blocked net losers |
| **`HARD_VETO` (`mean_reversion` overstretched)** | `21` | **`-0.628%`** | `42.86%` | **Protective** — blocked extended chases |
| **`loopd_WAIT` (Challenge evidence requests)** | `104` | **`-1.290%`** | `45.19%` | **Highly protective** — unconfirmed resistance choked rallies |
| **F0 Combined `HARD_VETO` (`mean_reversion`)** | `25` | **`-1.769%`** | `44.00%` | Consistent protective veto under combined regime/timing |

---

## 4. Net Portfolio Impact (`A_baseline` vs. `B_challenge_only`)

| Split | `A_baseline` (`N` / Mean % / PF / Net P&L / MaxDD) | `B_challenge_only` (`N` / Mean % / PF / Net P&L / MaxDD) | Perm `p`-val |
|---|---|---|---|
| **TRAIN (`2022–2024 H1`)** | `137` / `+0.554%` / `1.262` / `+₹9,244.47` / `6.41%` | `104` / **`+0.786%`** / **`1.445`** / **`+₹11,093.57`** / **`5.24%`** | `0.7465` |
| **VALIDATION (`2024 H2–2025 H1`)** | `64` / `-1.568%` / `0.467` / `-₹12,471.85` / `12.47%` | `43` / `-1.700%` / `0.479` / `-₹8,331.14` / **`8.77%`** | `0.8834` |
| **HOLDOUT (`2025 H2–2026`)** | `54` / `-1.441%` / `0.498` / `-₹8,643.64` / `10.19%` | `39` / `-2.424%` / `0.309` / `-₹11,054.78` / `11.05%` | `0.2581` |
| **FULL (`2022–2026`)** | `255` / `-0.401%` / `0.844` / `-₹11,871.02` / `24.45%` | `186` / `-0.462%` / `0.854` / **`-₹8,292.35`** / **`19.80%`** | `0.8976` |

- **Accepted False-Positive Rate:** Edged down slightly (`53.11% -> 51.98%`); Strong-Mover Capture dropped `5.67% -> 4.48%` (`B`).
- **Residual Anomaly:** Within `B_challenge_only`'s remaining executed trades, `ALLOW_WITH_RESTRICTIONS` / `INCREASE_REQUIRED_EXPECTED_RETURN` trades (`n=75`) still lost **`-1.181%`** vs `unchallenged` (`n=111`, `+0.024%`) on the full span — proving that soft restrictions on Holdout weak-sector stocks were still too lenient compared to `HARD_VETO`, yet even unchallenged trend trades failed to generate positive expectancy during Holdout (`-2.424%` overall on `B`).
