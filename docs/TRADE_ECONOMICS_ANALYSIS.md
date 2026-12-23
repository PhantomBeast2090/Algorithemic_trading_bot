# Phase 3.6 Trade Economics, Sizing & Exit Geometry Analysis

**Source Data:** [`.reports/phase3_6_validation.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_6_validation.json) (`trade_economics_study`, `E_economics_only`)  
**Cost Model:** `CostModel.upstox_delivery()` ([`backtesting/costs.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backtesting/costs.py)) + `>= 5 bps/side` dynamic slippage; live CNC & intraday engines untouched.

---

## 1. Upstox CNC Delivery Cost Curve vs. Lot Notional

Under Upstox Equity Delivery (`0.1%` buy+sell STT, `₹20 + 18% GST = ₹23.60` fixed sell DP fee, capped `₹20`/order brokerage, `0.015%` buy stamp duty, NSE/SEBI/IPFT fees, `18%` GST, and `5 bps/side` base slippage), small ticket sizes suffer severe fixed-fee drag:

| Lot Notional (₹) | Total Round-Trip INR | Total Round-Trip % | Fixed DP Fee % | Statutory STT % | Two-Way Slippage % |
|---:|---:|---:|---:|---:|---:|
| `₹10,000` | `₹103.05` | **`1.030%`** | `0.236%` | `0.200%` | `0.100%` |
| **`₹15,000` (Phase 3.5 Ref)** | `₹119.17` | **`0.794%`** *(~`0.90%` w/ vol slip)* | `0.157%` | `0.200%` | `0.100%` |
| `₹20,000` | `₹135.30` | `0.676%` | `0.118%` | `0.200%` | `0.100%` |
| **`₹25,000` (Phase 3.6 Ref)** | `₹151.42` | **`0.606%`** | **`0.094%`** | `0.200%` | `0.100%` |
| `₹33,000` | `₹177.22` | `0.537%` | `0.072%` | `0.200%` | `0.100%` |
| `₹50,000` | `₹232.04` | `0.464%` | `0.047%` | `0.200%` | `0.100%` |

Moving from `₹15,000` reference lots (with inverse-vol shrinkage often yielding `₹10k–₹13k` fills) to a **`₹25,000` reference slot** with a **`₹20,000` minimum viable notional gate** and **`0.80%` max cost ceiling** cuts average percentage drag from `~0.90%` (`₹29,003 / 255 = ₹113.74/trade`) to **`~0.63%`** (`₹25,033 / 170 = ₹147.25/trade` on much larger `~₹23k` notionals) — turning Baseline A's `+0.498%` gross move into a `~30 bps` structural cost tailwind.

---

## 2. Stop Geometry, Holding Period & Trailing Stop Comparison

Tested under identical Upstox CNC fees across Baseline `15k / 20d / 1.8x ATR` vs. Phase 3.6 `25k / 30d / 2.5x ATR` fixed target vs. `25k / 30d / 2.5x ATR` causal trailing stop (`simulate_shadow_record_bars()` in [`agents/shadow_evaluator.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/shadow_evaluator.py)):

| Configuration | Split | Trades (`N`) | Win Rate | Mean Gross | Mean Net | PF | Max DD | Net P&L (INR) | Avg Hold |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`15k / 20d / 1.8x ATR` (`A`)** | FULL | `255` | `40.0%` | `+0.498%` | `-0.401%` | `0.844` | `24.45%` | `-₹11,871.02` | `12.2d` |
| **`25k / 30d / 2.5x ATR` Fixed (`E`)** | **FULL** | `170` | **`45.3%`** | **`+0.906%`** | **`+0.274%`** | **`1.139`** | `23.45%` | **`+₹12,468.07`** | `19.5d` |
| **`25k / 30d / 2.5x ATR` Trail** | FULL | `191` | `38.7%` | — | `-0.523%` | `0.763` | `38.56%` | `-₹22,867.71` | `14.3d` |
| `25k / 30d / 2.5x ATR` Fixed (`E`) | TRAIN | `92` | `55.4%` | `+2.462%` | **`+1.828%`** | `2.162` | `6.86%` | `+₹41,250.96` | `20.4d` |
| `25k / 30d / 2.5x ATR` Fixed (`E`) | VALIDATION | `41` | `29.3%` | `-1.556%` | **`-2.184%`** | `0.349` | `22.40%` | `-₹21,300.18` | `16.7d` |
| `25k / 30d / 2.5x ATR` Fixed (`E`) | HOLDOUT | `37` | `37.8%` | `-0.236%` | **`-0.867%`** | `0.651` | `11.20%` | `-₹7,482.71` | `20.4d` |

---

## 3. Capital Utilization, Opportunity Cost & Key Lessons

- **Deploying Larger Slots Exposes Capital-Constraint Risk:** While `E` increased average deployed capital from `28.2% -> 48.4%` (`max 10` concurrent positions), on an unleveraged `₹100,000` cash ledger `95` signals across 4.19 years would have queued/exceeded free cash (`cash_blocked_buys = 95` vs `15` in Baseline `A`) unless maximum concurrent slots are capped at `4–5`.
- **Why Trailing Stops Underperformed Fixed Targets:** Tight `2.5x ATR` trailing stops after `1.5x ATR` activation got stopped out during normal NSE pullbacks (`14.3d` avg hold vs `19.5d`, dropping Win Rate `45.3% -> 38.7%` and ballooning Max DD to `38.56%`). Fixed `1.25x` targets with wider `2.5x ATR` stops + `30d` time-stops allowed winners to mature cleanly in trending periods (`E` full PF `1.139`, `+₹12,468.07`), yet **still lost money in Validation (`-2.184%`) and Holdout (`-0.867%`)** because wider stops magnified losses when breakouts failed in flat/bear markets.
