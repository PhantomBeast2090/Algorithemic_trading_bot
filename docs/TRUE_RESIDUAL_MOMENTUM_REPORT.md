# Track 1 Report — True Drift-Preserving Residual Momentum (`R01`, `R02`, `R03`)

**Dataset:** `6f1a5cb787887fc0` (`<= 2025-06-30`) | **Output Hash:** `38babe4150397627`

---

## 1. Mathematical Intercept-Fix Verification (`alignment_audit`)

Phase 3.7 revealed that running 126d rolling OLS with a constant intercept `[1, Mkt, SecLOO]` enforced $\sum_{s=t-125}^t e_s \equiv 0$, turning `H03` into 10-day reversal (`-sum(e[-10:])`). Phase 3.8 tested two clean remedies:
- **`R01_NOINT_RESID_MOM_6M`:** 126d **zero-intercept** OLS `[Mkt, SecLOO]`, cumulative residual over `[t-125..t-10]` (`116` bars).
- **`R02_OOS_BETA_RESID_MOM_6M`:** Intercept regression `[1, Mkt, SecLOO]` fit strictly on `[t-251..t-126]`, then `(b_mkt, b_sec)` applied out-of-sample to `[t-125..t-10]` without subtracting intercept `a_i`.
- **`R03_NOINT_RESID_MOM_12_1`:** 252d **zero-intercept** OLS `[Mkt, SecLOO]`, cumulative residual over `[t-251..t-21]` (`231` bars).

| Factor | vs `ret_126d` | vs `ret_252_21d` | vs `-ret_10d` | vs `H01 (12-1m)` | Behavioral Identity Confirmed |
|---|---:|---:|---:|---:|---|
| `H03` (P3.7 Intercept OLS) | `+0.0040` | `+0.1306` | **`+0.8118`** | `+0.1309` | Short-term 10d residual reversal |
| `R01_NOINT_RESID_MOM_6M` | **`+0.7991`** | `+0.5135` | `+0.0105` | `+0.5176` | True 6-0.5m idiosyncratic drift |
| `R02_OOS_BETA_RESID_MOM_6M` | **`+0.8018`** | `+0.5178` | `+0.0092` | `+0.5146` | True 6-0.5m idiosyncratic drift (OOS beta) |
| `R03_NOINT_RESID_MOM_12_1` | `+0.5276` | **`+0.8395`** | `-0.0157` | **`+0.8542`** | True 12-1m idiosyncratic drift |

---

## 2. Empirical Predictive Performance Across Horizons (`5d / 10d / 20d / 30d`)

| Factor | Split | `5d` IC (`nw_t`) | `10d` IC (`nw_t`) | `20d` IC (`nw_t`) | `30d` IC (`nw_t`) | `BH_q` (Prim H) |
|---|---|---:|---:|---:|---:|---:|
| **`R01_NOINT_RESID_MOM_6M`** | `TRAIN` / `VAL` | `-0.0007` / `+0.0087` | `-0.0014` / `+0.0052` | `+0.0009` / `+0.0012` | `+0.0083` / `-0.0019` | `0.957` (`20d` VAL) |
| **`R02_OOS_BETA_RESID_MOM_6M`** | `TRAIN` / `VAL` | `-0.0001` / `+0.0082` | `-0.0022` / `+0.0047` | `-0.0030` / `+0.0018` | `+0.0030` / `-0.0010` | `0.957` (`20d` VAL) |
| **`R03_NOINT_RESID_MOM_12_1`** | `TRAIN` | `+0.0116` (`+1.18`) | `+0.0133` (`+0.90`) | **`+0.0263` (`+1.24`)** | **`+0.0362` (`+1.45`)** | `0.263` (`30d`) |
| **`R03_NOINT_RESID_MOM_12_1`** | `VAL` (`7.5Y`) | `+0.0197` (`+0.0148`) | `+0.0236` (`+0.0174`) | `+0.0235` (`+0.0252`) | **`+0.0248` (`+0.0317`)** | `0.767` (`30d`) |
| `H01_CS_MOM_12_1` (Control) | `TRAIN` / `VAL` | `+0.0127` / `+0.0189` | `+0.0141` / `+0.0217` | `+0.0239` / `+0.0182` | `+0.0332` / `+0.0185` | `0.767` (`20d`) |

### Key Conclusions (`R01`/`R02` `REJECTED`; `R03` `INCONCLUSIVE`)
1. **Why 6-month (`R01`, `R02`) Failed:** Six-month unskipped idiosyncratic returns sit right on India's mean-reversion crossover (`IC ≈ 0.001`, `VAL_LATE = -0.0275 / -0.0417`). Removing market/sector beta does not rescue a horizon that carries little net NSE trend persistence.
2. **Why 12-1m (`R03`) Improved Over `H01` Yet Stays `INCONCLUSIVE`:** Residualizing market + LOO sector returns over a 252d window (`21d` skip) outperformed unresidualized `H01_CS_MOM_12_1` in `TRAIN` (`+0.0362` vs `+0.0332`), `VAL_EARLY` (`+0.0669` vs `+0.0637`), `VAL_LATE` (`-0.0701` vs `-0.1183`), and `ALL_RESEARCH 7.5Y` (`+0.0317 t=+1.56` vs `+0.0274 t=+1.09`). Nevertheless, wide `VAL_LATE` reversal keeps `BH q = 0.767` and `nw_t = +0.72` on Validation — preventing promotion past `INCONCLUSIVE`.
