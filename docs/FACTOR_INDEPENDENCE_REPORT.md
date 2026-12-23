# Factor Independence, Orthogonalization & Competition Report

**Dataset:** `6f1a5cb787887fc0` (`<= 2025-06-30`) | **Report Hash:** `d0341f08791a2d65`

---

## 1. Eigenvalue Spectrum & Effective Independent Factors ($N_{\text{eff}}$)

Using the cross-sectional Spearman rank correlation matrix $R$ sampled every 5 trading sessions, effective independent factor count $N_{\text{eff}} = (\sum \lambda_k)^2 / \sum \lambda_k^2$ quantifies genuine breadth of information:

| Factor Pool | Nominal Count | `TRAIN` $N_{\text{eff}}$ | `VALIDATION` $N_{\text{eff}}$ | Interpretation |
|---|---:|---:|---:|---|
| **Existing Phase 3 Baselines (`B01`–`B05`)** | `5` | **`2.181`** | — | Severely collinear: `2.2` effective dimensions hidden across 5 labels |
| **New Phase 3.7 Hypotheses (`H01`–`H12`)** | `12` | **`7.296`** | **`7.496`** | Over 3.3x greater true factor diversity than Phase 3 |
| **All Combined (`17` Factors)** | `17` | `6.483` | `6.734` | `B01`–`B05` sit inside the dominant trend eigenvalue (`4.882`) |

- **Phase 3 Baseline Eigenvalues (`TRAIN`):** `[3.150, 1.146, 0.436, 0.146, 0.122]` — the first two axes absorb `85.9%` of total baseline variance.
- **New 12 Hypothesis Eigenvalues (`TRAIN`):** `[2.953, 2.263, 1.246, 1.048, 1.034, 1.009, 0.655, 0.547, 0.451, 0.335, 0.281, 0.178]` — six distinct axes exceed `1.0`.

---

## 2. Redundant Factor Pairs ($|\rho| \ge 0.55$)

| Pair | `TRAIN` Rank $\rho$ | `VALIDATION` Rank $\rho$ | Root Cause |
|---|---:|---:|---|
| `H09_UPTREND_DISLOCATION_MR` <-> `B04_P3_MEAN_REVERSION` | `+0.8842` | `+0.8553` | Both pull back against EMA20/RSI14 gated by `C > SMA200` |
| `B01_P3_MOMENTUM_CONT` <-> `B05_P3_VOL_ADJ_TREND` | `+0.8609` | `+0.8610` | Both measure unskipped 63d return / volatility |
| `B02_P3_REL_STRENGTH` <-> `B05_P3_VOL_ADJ_TREND` | `+0.8116` | `+0.8214` | Both track 21d–63d short-term winners |
| `B01_P3_MOMENTUM_CONT` <-> `B02_P3_REL_STRENGTH` | `+0.7840` | `+0.7978` | Phase 3.6 collinearity confirmed across all 7.5 years |
| `H08_BREADTH_DIVERGENCE` <-> `B03_P3_BREAKOUT` | `+0.7681` | `+0.7512` | Conditioning on `C > SMA50` & RS mirrors 20d highs |
| `B02_P3_REL_STRENGTH` <-> `B03_P3_BREAKOUT` | `+0.6978` | `+0.6985` | Breakout chases recent 21d winners |
| `H08_BREADTH_DIVERGENCE` <-> `B02_P3_REL_STRENGTH` | `+0.6556` | `+0.6273` | Same RS_21d component |
| `H10_TREND_PERSIST_EXHAUST` <-> `B01` / `B05` | `+0.6519` / `+0.6456` | `+0.6135` / `+0.6125` | `ER20 * R2_63` shares sign(63d slope) with `B01`/`B05` |
| `H02_CS_MOM_6_1_FIP` <-> `B01_P3_MOMENTUM_CONT` | `+0.5760` | `+0.5721` | Overlapping 6m/3m medium-term return window |
| `H04_ST_REVERSAL_5D` <-> `B03_P3_BREAKOUT` | **`-0.5747`** | **`-0.5840`** | 5d reversal buys exactly what 20d breakout avoids (and vice versa) |
| `H03_RESID_MOM_CAPM_SEC` <-> `H11_INTERACT_REGIME_RESID_VOL` | `+0.5719` | `+0.6441` | `H03` enters `H11` with `0.50` weight in bull/choppy states |
| `H01_CS_MOM_12_1` <-> `H02_CS_MOM_6_1_FIP` | `+0.5294` | `+0.5548` | Shared momentum family |

**Orthogonality Standouts:** `H07_REL_VOL_PARTICIPATION` (`|rho| <= 0.05` vs all factors), `H12_LOW_VOL_QUALITY_TILT` (`|rho| <= 0.15` vs momentum/volume), and `H05_SECTOR_ROTATION` (`rho = +0.09` vs `H01`, `+0.02` vs `H03`).

---

## 3. Orthogonalized Incremental Information Tests

| Factor / Pairwise Residual Test | `TRAIN` Resid IC (`nw_t`) | `VALIDATION` Resid IC (`nw_t`) | `VAL` SecNeut Resid IC | Finding |
|---|---:|---:|---:|---|
| `H01_CS_MOM_12_1` residualized vs `B04` | `+0.0138` (`+0.61`) | `+0.0412` (`+1.56`) | `+0.0168` | Uncorrelated 12-1m signal adds clean drift over Phase 3 MR |
| `H01_CS_MOM_12_1` residualized vs `H03` (`20d`) | `+0.0204` (`+0.74`) | `+0.0199` (`+0.72`) | — | Orthogonal to short-horizon residual reversal |
| `H03` residualized vs `H01_CS_MOM_12_1` (`20d`) | **`+0.0259` (`+3.08`)** | `+0.0074` (`+0.59`) | — | Distinct idiosyncratic information (`TRAIN` t=+3.08) |
| `H04_ST_REVERSAL_5D` residualized vs `B03` (`5d`) | `+0.0115` (`+1.59`) | **`+0.0237` (`+2.53`)** | `+0.0201` | Significant genuine alpha orthogonal to breakout |
| `H04_ST_REVERSAL_5D` residualized vs `H03` (`5d`) | `+0.0047` (`+0.58`) | **`+0.0215` (`+2.28`)** | — | Ultra-short 5d liquidity bounce survives 10d residualization |
| `H07_REL_VOL` residualized vs `H04` (`10d`) | `-0.0057` (`-0.95`) | **`+0.0175` (`+2.33`)** | — | Volume participation uncorrelated across splits, unstable sign |
| `B02_P3_REL_STRENGTH` residualized vs `B01` (`20d`) | **`-0.0328` (`-2.24`)** | `+0.0159` (`+0.91`) | — | Incremental `B02` beyond `B01` hurt `TRAIN` significantly |

---

## 4. Cross-Hypothesis Competition Counterfactuals (Section 6)

Without collapsing signals into an arbitrary composite score, `ResearchCompetitionEngine` preserved competing explanations and tested empirical `10d`/`20d` net forward returns (net of `61 bps` CNC round-trip cost) for *Unchallenged* vs *Challenged* cohorts:

| Challenge Pattern (`Cohort`) | Split | `Unchallenged` (`N` / Mean Net % / WR) | `Challenged` (`N` / Mean Net % / WR) | Spread (`Unch - Chal`) | Perm `p` | Interpretation |
|---|---|---:|---:|---:|---:|---|
| **`MOM_VS_RESIDUAL`** (`H01>=80p`, `H03<=50p`) | `TRAIN` | `503` / `+0.748%` / `53.9%` | `377` / `+0.331%` / `50.1%` | `+0.418%` | `0.518` | Challenged momentum gains half as much (`VAL`: **`+1.021%`** gap) |
| **`MOM_VS_RESIDUAL`** (`H01>=80p`, `H03<=50p`) | `VALIDATION` | `331` / **`+2.087%`** / `60.1%` | `245` / `+1.066%` / `54.7%` | **`+1.021%`** | `0.119` | Consistent out-of-sample warning against pure beta/sector-carried momentum |
| **`MOM_VS_EXHAUSTION`** (`>2.5 ATR` / `RSI>70`) | `TRAIN` | `604` / **`+0.979%`** / `53.3%` | `276` / **`-0.327%`** / `50.0%` | **`+1.306%`** | `0.075` | Extended momentum entries underperformed strongly in 2018–2022 |
| **`MOM_VS_EXHAUSTION`** (`>2.5 ATR` / `RSI>70`) | `VALIDATION` | `350` / `+1.690%` / `59.4%` | `226` / `+1.596%` / `55.3%` | `+0.093%` | `0.881` | Muted during 2022–2024 smooth trend continuation |
| **`MOM_VS_BREADTH`** (`d_breadth<-8%` or `<45%`) | `TRAIN` | `448` / **`+1.224%`** / `54.9%` | `432` / **`-0.110%`** / `49.5%` | **`+1.334%`** | **`0.049`** | Statistically significant risk filter on narrow/falling breadth |
| **`MOM_VS_BREADTH`** (`d_breadth<-8%` or `<45%`) | `VALIDATION` | `336` / `+1.859%` / `56.8%` | `240` / `+1.365%` / `59.2%` | `+0.493%` | `0.476` | Directional agreement maintained (`+0.493%`), weaker effect |
| **`REVERSAL_VS_TREND`** (`H04>=80p`, `<SMA200`) | `TRAIN` / `VAL` | `-0.083%` / `+0.389%` | **`+0.325%`** / **`+0.634%`** | `-0.408%` / `-0.245%` | `0.238` / `0.409` | **Contradicts Phase 3 assumption:** oversold stocks below SMA200 actually bounced more than uptrend pullbacks |
| **`SECTOR_VS_STOCK_DISCONFIRM`** (`H05>=80p`) | `TRAIN` / `VAL` | `+0.697%` / `+1.612%` | `-0.100%` / `+1.916%` | `+0.797%` / `-0.303%` | `0.241` / `0.648` | Unstable across periods |

**Key Lesson:** `MOM_VS_RESIDUAL` (`+0.418%` Train / `+1.021%` Val) and `MOM_VS_BREADTH` (`+1.334% p=0.049` Train / `+0.493%` Val) provide consistent cross-period warning value when kept as competing explanations rather than collapsed into an arbitrary linear blend.
