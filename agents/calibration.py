"""Pure-NumPy lightweight probability & expected-return calibration for Phase 3.6.

Strictly separates calibration from Phase 4 ML model training:
- Platt scaling (1D L2 logistic calibration via deterministic Newton-Raphson IRLS)
- Multi-feature L2 logistic regression on causal decision features
- Exact Pool Adjacent Violators Algorithm (PAVA) isotonic regression
- Empirical-Bayes Beta-Binomial shrinkage by (strategy, regime)
All calibrators must be fitted strictly on chronological TRAIN trades and frozen
before evaluating on VALIDATION and UNTOUCHED HOLDOUT datasets.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from agents.market_state import MarketState
from agents.opportunity_contracts import StockResearchDossier, StrategyHypothesisProposal


def _sigmoid(z: float) -> float:
    z_c = max(-30.0, min(30.0, float(z)))
    return 1.0 / (1.0 + math.exp(-z_c))


def _logit(p: float) -> float:
    pc = max(0.02, min(0.98, float(p)))
    return math.log(pc / (1.0 - pc))


def _clip_prob(p: float, lo: float = 0.05, hi: float = 0.95) -> float:
    if not math.isfinite(p):
        return 0.50
    return max(lo, min(hi, float(p)))


@dataclass(slots=True, frozen=True)
class CalibrationSample:
    """One closed non-overlapping trade snapshot used strictly for calibration."""

    strategy: str
    regime: str
    raw_win_prob: float
    trend_r2_63d: float
    rs_vs_nifty_21d_pct: float
    ext_atr_sma20: float
    regime_is_healthy: float
    has_winner_challenge: float
    realized_win: int  # 1 if net_pnl > 0 else 0
    realized_gross_ret_pct: float
    realized_net_ret_pct: float
    estimated_cost_pct: float


def sample_features(sample: CalibrationSample) -> list[float]:
    """Fixed causal 6-feature vector derived purely at decision timestamp."""
    return [
        _logit(sample.raw_win_prob),
        max(0.0, min(1.0, sample.trend_r2_63d)),
        max(-15.0, min(25.0, sample.rs_vs_nifty_21d_pct)) / 10.0,
        max(-4.0, min(6.0, sample.ext_atr_sma20)),
        1.0 if sample.regime_is_healthy > 0.5 else 0.0,
        1.0 if sample.has_winner_challenge > 0.5 else 0.0,
    ]


class PlattCalibrator:
    """Deterministic L2-regularized 1D Platt scaling over logit(raw_win_prob)."""

    name = "platt_scaling"

    def __init__(self, l2_reg: float = 1.5) -> None:
        self.l2_reg = max(0.05, float(l2_reg))
        self.intercept: float = 0.0
        self.slope: float = 1.0
        self.base_rate: float = 0.5

    def fit(self, scores: list[float], outcomes: list[int]) -> PlattCalibrator:
        if len(scores) < 8:
            p0 = sum(outcomes) / len(outcomes) if outcomes else 0.5
            self.base_rate = _clip_prob(p0)
            self.intercept = _logit(self.base_rate)
            self.slope = 0.0
            return self

        x = np.asarray([_logit(s) for s in scores], dtype=float)
        y = np.asarray(outcomes, dtype=float)
        self.base_rate = _clip_prob(float(np.mean(y)))

        w0 = _logit(self.base_rate)
        w1 = 0.5
        for _ in range(50):
            z = np.clip(w0 + w1 * x, -25.0, 25.0)
            p = 1.0 / (1.0 + np.exp(-z))
            w = np.maximum(p * (1.0 - p), 1e-6)
            g0 = float(np.sum(p - y))
            g1 = float(np.sum((p - y) * x)) + self.l2_reg * w1
            h00 = float(np.sum(w)) + 1e-6
            h01 = float(np.sum(w * x))
            h11 = float(np.sum(w * x * x)) + self.l2_reg
            det = h00 * h11 - h01 * h01
            if abs(det) < 1e-12:
                break
            d0 = (h11 * g0 - h01 * g1) / det
            d1 = (-h01 * g0 + h00 * g1) / det
            w0 -= d0
            w1 -= d1
            if abs(d0) + abs(d1) < 1e-7:
                break

        self.intercept = float(w0)
        # Enforce non-negative monotone slope fallback to base_rate if inverted on tiny sample
        self.slope = max(0.0, float(w1))
        if self.slope == 0.0:
            self.intercept = _logit(self.base_rate)
        return self

    def predict(self, raw_prob: float) -> float:
        return _clip_prob(_sigmoid(self.intercept + self.slope * _logit(raw_prob)))


class LogisticProbabilityCalibrator:
    """Deterministic L2-regularized multi-feature logistic regression (pure NumPy)."""

    name = "logistic_regression"

    def __init__(self, l2_reg: float = 4.0) -> None:
        self.l2_reg = max(0.1, float(l2_reg))
        self.means: list[float] = []
        self.stds: list[float] = []
        self.intercept: float = 0.0
        self.weights: list[float] = []
        self.base_rate: float = 0.5

    def fit(self, samples: list[CalibrationSample]) -> LogisticProbabilityCalibrator:
        if len(samples) < 12:
            p0 = sum(s.realized_win for s in samples) / len(samples) if samples else 0.5
            self.base_rate = _clip_prob(p0)
            self.intercept = _logit(self.base_rate)
            self.weights = [0.0] * 6
            self.means = [0.0] * 6
            self.stds = [1.0] * 6
            return self

        x_raw = np.asarray([sample_features(s) for s in samples], dtype=float)
        y = np.asarray([float(s.realized_win) for s in samples], dtype=float)
        self.base_rate = _clip_prob(float(np.mean(y)))

        means = np.mean(x_raw, axis=0)
        stds = np.std(x_raw, axis=0, ddof=1)
        stds = np.where(stds < 1e-6, 1.0, stds)
        x_std = (x_raw - means) / stds

        n, d = x_std.shape
        x_aug = np.hstack([np.ones((n, 1), dtype=float), x_std])
        w = np.zeros(d + 1, dtype=float)
        w[0] = _logit(self.base_rate)

        reg_mat = np.diag([0.0] + [self.l2_reg] * d)
        for _ in range(50):
            z = np.clip(x_aug @ w, -25.0, 25.0)
            p = 1.0 / (1.0 + np.exp(-z))
            wt = np.maximum(p * (1.0 - p), 1e-6)
            grad = x_aug.T @ (p - y) + reg_mat @ w
            hess = (x_aug.T * wt) @ x_aug + reg_mat + np.eye(d + 1) * 1e-6
            step = np.linalg.solve(hess, grad)
            w -= step
            if float(np.sum(np.abs(step))) < 1e-7:
                break

        self.means = [float(v) for v in means]
        self.stds = [float(v) for v in stds]
        self.intercept = float(w[0])
        self.weights = [float(v) for v in w[1:]]
        return self

    def predict_sample(self, feats: list[float]) -> float:
        if not self.weights:
            return self.base_rate
        z = self.intercept
        for f_val, mu, sd, wt in zip(feats, self.means, self.stds, self.weights, strict=True):
            z += ((float(f_val) - mu) / max(sd, 1e-6)) * wt
        return _clip_prob(_sigmoid(z))


class IsotonicCalibrator:
    """Exact Pool Adjacent Violators Algorithm (PAVA) monotonic calibration."""

    name = "isotonic_pava"

    def __init__(self) -> None:
        self.knots_x: list[float] = [0.0, 1.0]
        self.knots_y: list[float] = [0.5, 0.5]

    def fit(self, scores: list[float], outcomes: list[int]) -> IsotonicCalibrator:
        if len(scores) < 8:
            p0 = _clip_prob(sum(outcomes) / len(outcomes) if outcomes else 0.5)
            self.knots_x = [0.0, 1.0]
            self.knots_y = [p0, p0]
            return self

        pairs = sorted(zip(scores, outcomes, strict=True), key=lambda kv: kv[0])
        # Group ties cleanly before PAVA
        blocks: list[list[float]] = []  # [sum_y, weight, min_x, max_x]
        for x_val, y_val in pairs:
            if blocks and abs(x_val - blocks[-1][3]) < 1e-9:
                blocks[-1][0] += float(y_val)
                blocks[-1][1] += 1.0
                blocks[-1][3] = float(x_val)
            else:
                blocks.append([float(y_val), 1.0, float(x_val), float(x_val)])
            while len(blocks) >= 2:
                prev_avg = blocks[-2][0] / blocks[-2][1]
                cur_avg = blocks[-1][0] / blocks[-1][1]
                if prev_avg <= cur_avg:
                    break
                cur = blocks.pop()
                blocks[-1][0] += cur[0]
                blocks[-1][1] += cur[1]
                blocks[-1][3] = cur[3]

        self.knots_x = [0.5 * (b[2] + b[3]) for b in blocks]
        self.knots_y = [_clip_prob(b[0] / b[1]) for b in blocks]
        return self

    def predict(self, raw_prob: float) -> float:
        if not self.knots_x:
            return 0.5
        val = float(np.interp(float(raw_prob), self.knots_x, self.knots_y))
        return _clip_prob(val)


class StratRegimeShrinkageCalibrator:
    """Empirical-Bayes Beta-Binomial shrinkage across (strategy, regime) buckets."""

    name = "strat_regime_shrinkage"

    def __init__(self, prior_strength: float = 15.0) -> None:
        self.prior_strength = max(1.0, float(prior_strength))
        self.global_rate: float = 0.5
        self.by_strategy: dict[str, float] = {}
        self.by_strat_regime: dict[tuple[str, str], float] = {}
        self.bucket_counts: dict[str, int] = {}

    def fit(self, samples: list[CalibrationSample]) -> StratRegimeShrinkageCalibrator:
        if not samples:
            return self
        self.global_rate = _clip_prob(sum(s.realized_win for s in samples) / len(samples))

        strat_agg: dict[str, list[int]] = {}
        sr_agg: dict[tuple[str, str], list[int]] = {}
        for s in samples:
            strat_agg.setdefault(s.strategy, []).append(s.realized_win)
            sr_agg.setdefault((s.strategy, s.regime), []).append(s.realized_win)

        k = self.prior_strength
        for strat, ys in strat_agg.items():
            self.by_strategy[strat] = _clip_prob((sum(ys) + k * self.global_rate) / (len(ys) + k))
            self.bucket_counts[strat] = len(ys)

        for (strat, reg), ys in sr_agg.items():
            parent_p = self.by_strategy.get(strat, self.global_rate)
            self.by_strat_regime[(strat, reg)] = _clip_prob(
                (sum(ys) + k * parent_p) / (len(ys) + k)
            )
            self.bucket_counts[f"{strat}|{reg}"] = len(ys)
        return self

    def predict(self, strategy: str, regime: str) -> float:
        p = self.by_strat_regime.get((strategy, regime))
        if p is not None:
            return p
        return self.by_strategy.get(strategy, self.global_rate)


@dataclass(slots=True)
class FrozenProbabilityCalibrator:
    """Immutable TRAIN-fitted calibrator powering Loop D calibrated EV & confidence."""

    method_name: str
    prob_model: Any
    global_win_gross_pct: float = 4.5
    global_loss_gross_pct: float = 3.5
    win_gross_by_strat: dict[str, float] = field(default_factory=dict)
    loss_gross_by_strat: dict[str, float] = field(default_factory=dict)
    train_n: int = 0
    train_base_rate: float = 0.5

    @classmethod
    def fit_from_samples(
        cls,
        samples: list[CalibrationSample],
        *,
        method: str = "strat_regime_shrinkage",
    ) -> FrozenProbabilityCalibrator:
        if not samples:
            shrink = StratRegimeShrinkageCalibrator()
            return cls(method_name=method, prob_model=shrink)

        scores = [s.raw_win_prob for s in samples]
        outcomes = [s.realized_win for s in samples]
        base_rate = float(sum(outcomes) / len(outcomes))

        model: Any
        if method == "platt_scaling":
            model = PlattCalibrator().fit(scores, outcomes)
        elif method == "logistic_regression":
            model = LogisticProbabilityCalibrator().fit(samples)
        elif method == "isotonic_pava":
            model = IsotonicCalibrator().fit(scores, outcomes)
        else:
            method = "strat_regime_shrinkage"
            model = StratRegimeShrinkageCalibrator().fit(samples)

        wins_all = [s.realized_gross_ret_pct for s in samples if s.realized_win == 1]
        losses_all = [abs(s.realized_gross_ret_pct) for s in samples if s.realized_win == 0]
        g_win = float(sum(wins_all) / len(wins_all)) if wins_all else 4.5
        g_loss = float(sum(losses_all) / len(losses_all)) if losses_all else 3.5

        w_by_s: dict[str, float] = {}
        l_by_s: dict[str, float] = {}
        strats = sorted({s.strategy for s in samples})
        for st in strats:
            sw = [
                s.realized_gross_ret_pct
                for s in samples
                if s.strategy == st and s.realized_win == 1
            ]
            sl = [
                abs(s.realized_gross_ret_pct)
                for s in samples
                if s.strategy == st and s.realized_win == 0
            ]
            k = 10.0
            w_by_s[st] = (sum(sw) + k * g_win) / (len(sw) + k)
            l_by_s[st] = (sum(sl) + k * g_loss) / (len(sl) + k)

        return cls(
            method_name=method,
            prob_model=model,
            global_win_gross_pct=g_win,
            global_loss_gross_pct=g_loss,
            win_gross_by_strat=w_by_s,
            loss_gross_by_strat=l_by_s,
            train_n=len(samples),
            train_base_rate=_clip_prob(base_rate),
        )

    def predict_from_sample(self, sample: CalibrationSample) -> tuple[float, float]:
        """Return ``(calibrated_win_prob, calibrated_gross_ev_pct)``."""
        if isinstance(self.prob_model, PlattCalibrator | IsotonicCalibrator):
            p = self.prob_model.predict(sample.raw_win_prob)
        elif isinstance(self.prob_model, LogisticProbabilityCalibrator):
            p = self.prob_model.predict_sample(sample_features(sample))
        elif isinstance(self.prob_model, StratRegimeShrinkageCalibrator):
            p = self.prob_model.predict(sample.strategy, sample.regime)
        else:
            p = _clip_prob(sample.raw_win_prob)

        ew = self.win_gross_by_strat.get(sample.strategy, self.global_win_gross_pct)
        el = self.loss_gross_by_strat.get(sample.strategy, self.global_loss_gross_pct)
        gross_ev = p * ew - (1.0 - p) * el
        return p, gross_ev

    def predict_proposal(
        self,
        *,
        proposal: StrategyHypothesisProposal,
        dossier: StockResearchDossier,
        market_state: MarketState | None,
        has_winner_challenge: bool,
    ) -> tuple[float, float, float]:
        """Predict ``(p_cal, bracket_gross_ev_pct, empirical_payoff_ev_pct)``."""
        regime = market_state.primary_regime if market_state else dossier.market_regime
        sub = market_state.regime_substate if market_state else "STANDARD"
        healthy = 1.0 if sub == "HEALTHY_DIRECTIONAL_BULL" or regime == "TRENDING_BULL" else 0.0
        samp = CalibrationSample(
            strategy=proposal.strategy_name,
            regime=regime,
            raw_win_prob=proposal.win_probability,
            trend_r2_63d=dossier.trend_r2_63d,
            rs_vs_nifty_21d_pct=dossier.rs_vs_nifty_21d_pct,
            ext_atr_sma20=dossier.extension_atr_sma20,
            regime_is_healthy=healthy,
            has_winner_challenge=1.0 if has_winner_challenge else 0.0,
            realized_win=0,
            realized_gross_ret_pct=0.0,
            realized_net_ret_pct=0.0,
            estimated_cost_pct=dossier.estimated_round_trip_cost_pct,
        )
        p_cal, emp_gross_ev = self.predict_from_sample(samp)
        tgt = (
            proposal.target_return_pct
            if proposal.target_return_pct > 0
            else proposal.expected_gross_return_pct
        )
        bracket_gross_ev = p_cal * tgt - (1.0 - p_cal) * proposal.expected_risk_pct
        return p_cal, bracket_gross_ev, emp_gross_ev


def compute_probability_calibration_metrics(
    probs: list[float],
    outcomes: list[int],
    *,
    n_bins: int = 5,
) -> dict[str, Any]:
    """Compute Brier score, Log Loss, ECE, Brier Skill Score & 5-bin reliability curve."""
    if not probs or len(probs) != len(outcomes):
        return {
            "n": 0,
            "base_rate": None,
            "mean_pred_prob": None,
            "brier_score": None,
            "naive_50_brier": 0.25,
            "climatology_brier": None,
            "brier_skill_score": None,
            "log_loss": None,
            "climatology_log_loss": None,
            "ece": None,
            "reliability_bins": [],
        }

    n = len(probs)
    ps = [max(1e-4, min(1.0 - 1e-4, float(p))) for p in probs]
    ys = [int(y) for y in outcomes]
    base_rate = sum(ys) / n
    brier = sum((p - y) ** 2 for p, y in zip(ps, ys, strict=True)) / n
    clim_brier = base_rate * (1.0 - base_rate)
    bss = (1.0 - brier / clim_brier) if clim_brier > 1e-9 else 0.0

    log_loss = (
        -sum(y * math.log(p) + (1 - y) * math.log(1.0 - p) for p, y in zip(ps, ys, strict=True)) / n
    )
    br_clip = max(1e-4, min(1.0 - 1e-4, base_rate))
    clim_ll = -(base_rate * math.log(br_clip) + (1.0 - base_rate) * math.log(1.0 - br_clip))

    # Quantile/sorted bins when sufficient samples so bins aren't empty
    indexed = sorted(zip(ps, ys, strict=True), key=lambda kv: kv[0])
    bins_out: list[dict[str, Any]] = []
    ece = 0.0
    eff_bins = min(max(1, n_bins), n)
    chunk_base = n // eff_bins
    rem = n % eff_bins
    pos = 0
    for b_idx in range(eff_bins):
        size = chunk_base + (1 if b_idx < rem else 0)
        grp = indexed[pos : pos + size]
        pos += size
        if not grp:
            continue
        mp = sum(x[0] for x in grp) / len(grp)
        emp = sum(x[1] for x in grp) / len(grp)
        gap = emp - mp
        ece += (len(grp) / n) * abs(gap)
        bins_out.append(
            {
                "bin": f"Q{b_idx + 1}",
                "n": len(grp),
                "mean_pred": round(mp, 4),
                "empirical_rate": round(emp, 4),
                "gap": round(gap, 4),
            }
        )

    return {
        "n": n,
        "base_rate": round(base_rate, 4),
        "mean_pred_prob": round(sum(ps) / n, 4),
        "brier_score": round(brier, 4),
        "naive_50_brier": 0.25,
        "climatology_brier": round(clim_brier, 4),
        "brier_skill_score": round(bss, 4),
        "log_loss": round(log_loss, 4),
        "climatology_log_loss": round(clim_ll, 4),
        "ece": round(ece, 4),
        "reliability_bins": bins_out,
    }


def evaluate_calibration_methods(
    train_samples: list[CalibrationSample],
    eval_samples: list[CalibrationSample],
) -> dict[str, Any]:
    """Fit all lightweight calibrators strictly on TRAIN and score on TRAIN & EVAL."""
    methods = [
        "uncalibrated",
        "platt_scaling",
        "logistic_regression",
        "isotonic_pava",
        "strat_regime_shrinkage",
    ]
    results: dict[str, Any] = {}
    for m_name in methods:
        if m_name == "uncalibrated":
            tr_probs = [s.raw_win_prob for s in train_samples]
            ev_probs = [s.raw_win_prob for s in eval_samples]
            ew_global = (
                (
                    sum(s.realized_gross_ret_pct for s in train_samples if s.realized_win == 1)
                    / max(1, sum(s.realized_win for s in train_samples))
                )
                if train_samples
                else 4.5
            )
            el_global = (
                (
                    sum(abs(s.realized_gross_ret_pct) for s in train_samples if s.realized_win == 0)
                    / max(1, sum(1 - s.realized_win for s in train_samples))
                )
                if train_samples
                else 3.5
            )
            ev_net_preds = [
                (s.raw_win_prob * ew_global - (1.0 - s.raw_win_prob) * el_global)
                - s.estimated_cost_pct
                for s in eval_samples
            ]
        else:
            cal = FrozenProbabilityCalibrator.fit_from_samples(train_samples, method=m_name)
            tr_probs = [cal.predict_from_sample(s)[0] for s in train_samples]
            ev_pair = [cal.predict_from_sample(s) for s in eval_samples]
            ev_probs = [p for p, _ in ev_pair]
            ev_net_preds = [
                g_ev - s.estimated_cost_pct
                for (_, g_ev), s in zip(ev_pair, eval_samples, strict=True)
            ]

        tr_metrics = compute_probability_calibration_metrics(
            tr_probs, [s.realized_win for s in train_samples]
        )
        ev_metrics = compute_probability_calibration_metrics(
            ev_probs, [s.realized_win for s in eval_samples]
        )
        if eval_samples:
            ev_real = [s.realized_net_ret_pct for s in eval_samples]
            mae = sum(abs(r - p) for p, r in zip(ev_net_preds, ev_real, strict=True)) / len(
                eval_samples
            )
            bias = sum(r - p for p, r in zip(ev_net_preds, ev_real, strict=True)) / len(
                eval_samples
            )
        else:
            mae = 0.0
            bias = 0.0

        results[m_name] = {
            "train": tr_metrics,
            "eval": {
                **ev_metrics,
                "net_ev_mae_pct": round(mae, 3),
                "net_ev_bias_pct": round(bias, 3),
            },
        }
    return results
