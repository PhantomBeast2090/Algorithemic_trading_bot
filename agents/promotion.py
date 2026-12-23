"""Persistent Strategy Promotion Registry with lifecycle gates & rollback (Section 4.3).

Enforces strict state transitions:
  EXPERIMENTAL -> BACKTESTING -> VALIDATION -> PAPER_TRADING -> APPROVED
  (any non-approved pre-production stage may transition to REJECTED;
   APPROVED / PAPER_TRADING versions transition to DEPRECATED on replacement/rollback.)

Candidate versions can never overwrite deployed versions or skip straight to
``APPROVED`` without OOS validation, paper-trading evidence, and explicit approval.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agents.schemas import (
    build_portfolio_strategy,
    build_strategy_from_parameters,
    validate_candidate_parameters,
    validate_portfolio_parameters,
)
from strategies.portfolio.base import PortfolioStrategySpec
from strategies.portfolio.registry import (
    get_portfolio_strategy_spec,
    is_portfolio_strategy,
    list_portfolio_strategy_specs,
    register_portfolio_strategy_version,
)
from strategies.registry import (
    StrategySpec,
    StrategyStatus,
    get_strategy_spec,
    list_strategy_specs,
    register_strategy_version,
)

DEFAULT_PROMOTION_PATH = Path(".memory/promotion_registry.json")


class PromotionError(ValueError):
    """Raised on illegal lifecycle transitions, missing evidence, or invalid rollbacks."""


_ALLOWED_TRANSITIONS: dict[StrategyStatus, frozenset[StrategyStatus]] = {
    StrategyStatus.EXPERIMENTAL: frozenset(
        {StrategyStatus.BACKTESTING, StrategyStatus.REJECTED}
    ),
    StrategyStatus.BACKTESTING: frozenset(
        {StrategyStatus.VALIDATION, StrategyStatus.REJECTED}
    ),
    StrategyStatus.VALIDATION: frozenset(
        {StrategyStatus.PAPER_TRADING, StrategyStatus.REJECTED}
    ),
    StrategyStatus.PAPER_TRADING: frozenset(
        {StrategyStatus.APPROVED, StrategyStatus.REJECTED, StrategyStatus.DEPRECATED}
    ),
    StrategyStatus.APPROVED: frozenset({StrategyStatus.DEPRECATED}),
    StrategyStatus.REJECTED: frozenset(),
    StrategyStatus.DEPRECATED: frozenset(),
}


@dataclass(slots=True, frozen=True)
class PromotionEvent:
    timestamp: str
    from_status: str
    to_status: str
    actor: str
    reason: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "from_status": self.from_status,
            "to_status": self.to_status,
            "actor": self.actor,
            "reason": self.reason,
            "evidence": self.evidence,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PromotionEvent:
        return cls(
            timestamp=str(raw["timestamp"]),
            from_status=str(raw["from_status"]),
            to_status=str(raw["to_status"]),
            actor=str(raw["actor"]),
            reason=str(raw.get("reason", "")),
            evidence=dict(raw.get("evidence", {})),
        )


@dataclass(slots=True)
class VersionRecord:
    strategy_name: str
    version: str
    base_version: str
    status: StrategyStatus
    parameters: dict[str, Any]
    hypothesis: str
    created_at: str
    updated_at: str
    experiment_id: str | None = None
    paper_trading_evidence: dict[str, Any] = field(default_factory=dict)
    history: list[PromotionEvent] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy_name": self.strategy_name,
            "version": self.version,
            "base_version": self.base_version,
            "status": self.status.value,
            "parameters": self.parameters,
            "hypothesis": self.hypothesis,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "experiment_id": self.experiment_id,
            "paper_trading_evidence": self.paper_trading_evidence,
            "history": [h.to_dict() for h in self.history],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> VersionRecord:
        return cls(
            strategy_name=str(raw["strategy_name"]),
            version=str(raw["version"]),
            base_version=str(raw.get("base_version", raw["version"])),
            status=StrategyStatus(str(raw["status"])),
            parameters=dict(raw.get("parameters", {})),
            hypothesis=str(raw.get("hypothesis", "")),
            created_at=str(raw["created_at"]),
            updated_at=str(raw["updated_at"]),
            experiment_id=(
                str(raw["experiment_id"]) if raw.get("experiment_id") else None
            ),
            paper_trading_evidence=dict(raw.get("paper_trading_evidence", {})),
            history=[
                PromotionEvent.from_dict(item)
                for item in raw.get("history", [])
                if isinstance(item, dict)
            ],
        )


class PromotionRegistry:
    """Versioned strategy governance registry with atomic persistence and rollback."""

    def __init__(self, path: Path = DEFAULT_PROMOTION_PATH) -> None:
        self._path = path
        self._records: dict[str, dict[str, VersionRecord]] = {}
        self._load_and_seed()

    def _load_and_seed(self) -> None:
        if self._path.exists():
            raw = json.loads(self._path.read_text())
            for item in raw.get("versions", []):
                if not isinstance(item, dict):
                    continue
                rec = VersionRecord.from_dict(item)
                self._records.setdefault(rec.strategy_name, {})[rec.version] = rec

        now_iso = datetime.now(UTC).isoformat()
        added = False
        for spec in [*list_strategy_specs(), *list_portfolio_strategy_specs()]:
            if not isinstance(spec, (StrategySpec, PortfolioStrategySpec)):
                continue
            by_ver = self._records.setdefault(spec.name, {})
            if spec.version not in by_ver:
                by_ver[spec.version] = VersionRecord(
                    strategy_name=spec.name,
                    version=spec.version,
                    base_version=spec.version,
                    status=spec.status,
                    parameters=dict(spec.parameters_by_profile["balanced"]),
                    hypothesis=spec.hypothesis,
                    created_at=now_iso,
                    updated_at=now_iso,
                    history=[
                        PromotionEvent(
                            timestamp=now_iso,
                            from_status="SEED",
                            to_status=spec.status.value,
                            actor="system",
                            reason="Seeded built-in strategy baseline",
                        )
                    ],
                )
                added = True

        # Ensure dynamically persisted versions are callable via strategies.registry
        for by_ver in self._records.values():
            for rec in by_ver.values():
                self._sync_strategy_registry(rec, set_default=False)

        if added or not self._path.exists():
            self._save()

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        versions = [
            rec.to_dict()
            for sname in sorted(self._records)
            for ver in sorted(self._records[sname])
            for rec in [self._records[sname][ver]]
        ]
        tmp_path = self._path.with_name(f".{self._path.name}.tmp")
        tmp_path.write_text(json.dumps({"versions": versions}, indent=2, default=str))
        os.replace(tmp_path, self._path)

    def _sync_strategy_registry(
        self, rec: VersionRecord, *, set_default: bool = False
    ) -> None:
        if is_portfolio_strategy(rec.strategy_name):
            base_port = get_portfolio_strategy_spec(rec.strategy_name)
            if rec.version == "1.0.0":
                updated_port = PortfolioStrategySpec(
                    name=base_port.name,
                    version=base_port.version,
                    family=base_port.family,
                    preferred_regimes=base_port.preferred_regimes,
                    blocked_regimes=base_port.blocked_regimes,
                    hypothesis=base_port.hypothesis,
                    status=rec.status,
                    profiles=base_port.profiles,
                    parameters_by_profile=base_port.parameters_by_profile,
                )
                register_portfolio_strategy_version(updated_port, set_default=set_default)
                return

            params_copy = dict(rec.parameters)

            def _make_port() -> Any:
                return build_portfolio_strategy(rec.strategy_name, params_copy)

            new_port = PortfolioStrategySpec(
                name=rec.strategy_name,
                version=rec.version,
                family=base_port.family,
                preferred_regimes=base_port.preferred_regimes,
                blocked_regimes=base_port.blocked_regimes,
                hypothesis=rec.hypothesis,
                status=rec.status,
                profiles={
                    "conservative": _make_port,
                    "balanced": _make_port,
                    "aggressive": _make_port,
                },
                parameters_by_profile={
                    "conservative": params_copy,
                    "balanced": params_copy,
                    "aggressive": params_copy,
                },
            )
            register_portfolio_strategy_version(new_port, set_default=set_default)
            return

        base_spec = get_strategy_spec(rec.strategy_name)
        if rec.version == "1.0.0":
            # Built-in 1.0.0 already owns multi-profile lambdas (conservative/balanced/
            # aggressive); preserve those factories while reflecting status/default updates.
            updated = StrategySpec(
                name=base_spec.name,
                version=base_spec.version,
                family=base_spec.family,
                preferred_regimes=base_spec.preferred_regimes,
                blocked_regimes=base_spec.blocked_regimes,
                recommended_intervals=base_spec.recommended_intervals,
                hypothesis=base_spec.hypothesis,
                status=rec.status,
                profiles=base_spec.profiles,
                parameters_by_profile=base_spec.parameters_by_profile,
                requires_volume=base_spec.requires_volume,
                supports_short=base_spec.supports_short,
                quarantined=base_spec.quarantined,
                quarantine_reason=base_spec.quarantine_reason,
                min_liquidity_turnover_inr=base_spec.min_liquidity_turnover_inr,
                expected_holding_minutes=base_spec.expected_holding_minutes,
            )
            register_strategy_version(updated, set_default=set_default)
            return

        params_copy = dict(rec.parameters)

        def _make_strat() -> Any:
            return build_strategy_from_parameters(rec.strategy_name, params_copy)

        new_spec = StrategySpec(
            name=rec.strategy_name,
            version=rec.version,
            family=base_spec.family,
            preferred_regimes=base_spec.preferred_regimes,
            blocked_regimes=base_spec.blocked_regimes,
            recommended_intervals=base_spec.recommended_intervals,
            hypothesis=rec.hypothesis,
            status=rec.status,
            profiles={
                "conservative": _make_strat,
                "balanced": _make_strat,
                "aggressive": _make_strat,
            },
            parameters_by_profile={
                "conservative": params_copy,
                "balanced": params_copy,
                "aggressive": params_copy,
            },
            requires_volume=base_spec.requires_volume,
            supports_short=base_spec.supports_short,
            quarantined=base_spec.quarantined,
            quarantine_reason=base_spec.quarantine_reason,
            min_liquidity_turnover_inr=base_spec.min_liquidity_turnover_inr,
            expected_holding_minutes=base_spec.expected_holding_minutes,
        )
        register_strategy_version(new_spec, set_default=set_default)

    def next_experimental_version(
        self, strategy_name: str, base_version: str = "1.0.0"
    ) -> str:
        """Allocate the next unused minor/patch experimental version string."""
        parts = base_version.split(".")
        major = int(parts[0]) if parts and parts[0].isdigit() else 1
        minor = int(parts[1]) + 1 if len(parts) > 1 and parts[1].isdigit() else 1
        existing = self._records.get(strategy_name, {})
        patch = 0
        while f"{major}.{minor}.{patch}-exp" in existing:
            patch += 1
        return f"{major}.{minor}.{patch}-exp"

    def register_experimental(
        self,
        *,
        strategy_name: str,
        version: str,
        parameters: dict[str, Any],
        base_version: str,
        hypothesis: str,
        actor: str = "repair_agent",
    ) -> VersionRecord:
        cleaned = (
            validate_portfolio_parameters(strategy_name, parameters)
            if is_portfolio_strategy(strategy_name)
            else validate_candidate_parameters(strategy_name, parameters)
        )
        by_ver = self._records.setdefault(strategy_name, {})
        if version in by_ver:
            raise PromotionError(
                f"Version '{version}' already exists for '{strategy_name}'; "
                "deployed or existing versions cannot be overwritten."
            )
        now_iso = datetime.now(UTC).isoformat()
        rec = VersionRecord(
            strategy_name=strategy_name,
            version=version,
            base_version=base_version,
            status=StrategyStatus.EXPERIMENTAL,
            parameters=cleaned,
            hypothesis=hypothesis,
            created_at=now_iso,
            updated_at=now_iso,
            history=[
                PromotionEvent(
                    timestamp=now_iso,
                    from_status="NEW",
                    to_status=StrategyStatus.EXPERIMENTAL.value,
                    actor=actor,
                    reason=hypothesis,
                )
            ],
        )
        by_ver[version] = rec
        self._sync_strategy_registry(rec, set_default=False)
        self._save()
        return rec

    def transition(
        self,
        strategy_name: str,
        version: str,
        target_status: StrategyStatus,
        *,
        actor: str,
        reason: str,
        evidence: dict[str, Any] | None = None,
        experiment_id: str | None = None,
        human_approved: bool = False,
    ) -> VersionRecord:
        rec = self.get_version(strategy_name, version)
        if rec is None:
            raise PromotionError(
                f"Unknown version '{version}' for strategy '{strategy_name}'"
            )
        allowed = _ALLOWED_TRANSITIONS.get(rec.status, frozenset())
        if target_status not in allowed:
            raise PromotionError(
                f"Illegal transition for {strategy_name} v{version}: "
                f"{rec.status.value} -> {target_status.value}"
            )

        ev = dict(evidence or {})
        if target_status is StrategyStatus.PAPER_TRADING:
            gate_status = str(ev.get("gate_status", ""))
            trial_ok = bool(ev.get("paper_trial_eligible", False))
            if gate_status != "PASSED" and not trial_ok:
                raise PromotionError(
                    "Cannot promote to PAPER_TRADING without PASSED research gates "
                    "or explicit OOS paper_trial_eligible evidence."
                )

        if target_status is StrategyStatus.APPROVED:
            paper_trades = int(
                ev.get("paper_trades", rec.paper_trading_evidence.get("paper_trades", 0))
            )
            if not human_approved or paper_trades < 1:
                raise PromotionError(
                    "Promotion to APPROVED requires explicit human_approved=True "
                    "and >= 1 paper-trading trade in evidence."
                )
            rec.paper_trading_evidence.update(ev)
            self._deprecate_currently_approved(
                strategy_name, except_version=version, actor=actor
            )

        now_iso = datetime.now(UTC).isoformat()
        old_status = rec.status
        rec.status = target_status
        rec.updated_at = now_iso
        if experiment_id is not None:
            rec.experiment_id = experiment_id
        rec.history.append(
            PromotionEvent(
                timestamp=now_iso,
                from_status=old_status.value,
                to_status=target_status.value,
                actor=actor,
                reason=reason,
                evidence=ev,
            )
        )
        self._sync_strategy_registry(
            rec, set_default=(target_status is StrategyStatus.APPROVED)
        )
        self._save()
        return rec

    def _deprecate_currently_approved(
        self, strategy_name: str, *, except_version: str, actor: str
    ) -> None:
        now_iso = datetime.now(UTC).isoformat()
        for ver, rec in self._records.get(strategy_name, {}).items():
            if ver != except_version and rec.status is StrategyStatus.APPROVED:
                rec.status = StrategyStatus.DEPRECATED
                rec.updated_at = now_iso
                rec.history.append(
                    PromotionEvent(
                        timestamp=now_iso,
                        from_status=StrategyStatus.APPROVED.value,
                        to_status=StrategyStatus.DEPRECATED.value,
                        actor=actor,
                        reason=f"Replaced by v{except_version}",
                    )
                )
                self._sync_strategy_registry(rec, set_default=False)

    def rollback(
        self,
        strategy_name: str,
        target_version: str,
        *,
        actor: str,
        reason: str,
    ) -> VersionRecord:
        """Demote active APPROVED/PAPER_TRADING version and restore ``target_version``."""
        target = self.get_version(strategy_name, target_version)
        if target is None:
            raise PromotionError(
                f"Cannot rollback: target {strategy_name} v{target_version} not found"
            )

        # Determine safe restored status from target's own audit history (never
        # silently elevate a baseline that never earned APPROVED).
        prior_statuses = {
            h.from_status for h in target.history
        } | {h.to_status for h in target.history}
        if StrategyStatus.APPROVED.value in prior_statuses:
            restored_status = StrategyStatus.APPROVED
        elif StrategyStatus.PAPER_TRADING.value in prior_statuses:
            restored_status = StrategyStatus.PAPER_TRADING
        elif target_version == "1.0.0":
            restored_status = StrategyStatus.VALIDATION
        else:
            raise PromotionError(
                f"Target {strategy_name} v{target_version} has no prior validated state"
            )

        now_iso = datetime.now(UTC).isoformat()
        for ver, rec in self._records.get(strategy_name, {}).items():
            if ver != target_version and rec.status in {
                StrategyStatus.APPROVED,
                StrategyStatus.PAPER_TRADING,
            }:
                old = rec.status
                rec.status = StrategyStatus.DEPRECATED
                rec.updated_at = now_iso
                rec.history.append(
                    PromotionEvent(
                        timestamp=now_iso,
                        from_status=old.value,
                        to_status=StrategyStatus.DEPRECATED.value,
                        actor=actor,
                        reason=f"Rolled back to v{target_version}: {reason}",
                    )
                )
                self._sync_strategy_registry(rec, set_default=False)

        old_target = target.status
        target.status = restored_status
        target.updated_at = now_iso
        target.history.append(
            PromotionEvent(
                timestamp=now_iso,
                from_status=old_target.value,
                to_status=restored_status.value,
                actor=actor,
                reason=f"Rollback restored: {reason}",
            )
        )
        self._sync_strategy_registry(target, set_default=True)
        self._save()
        return target

    def get_version(self, strategy_name: str, version: str) -> VersionRecord | None:
        return self._records.get(strategy_name, {}).get(version)

    def get_active_version(self, strategy_name: str) -> VersionRecord | None:
        by_ver = self._records.get(strategy_name, {})
        for preferred in (
            StrategyStatus.APPROVED,
            StrategyStatus.PAPER_TRADING,
            StrategyStatus.VALIDATION,
        ):
            for rec in sorted(by_ver.values(), key=lambda r: r.updated_at, reverse=True):
                if rec.status is preferred:
                    return rec
        return by_ver.get("1.0.0")

    def list_versions(self, strategy_name: str | None = None) -> list[VersionRecord]:
        if strategy_name is not None:
            return [
                self._records[strategy_name][v]
                for v in sorted(self._records.get(strategy_name, {}))
            ]
        return [
            self._records[s][v]
            for s in sorted(self._records)
            for v in sorted(self._records[s])
        ]
