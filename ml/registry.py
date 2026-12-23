"""Versioned ML model registry interface (Phase 1 foundation for Phase 4)."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

DEFAULT_MODEL_REGISTRY_PATH = Path(".memory/model_registry.json")


class ModelStatus(StrEnum):
    """Promotion lifecycle state for predictive models."""

    EXPERIMENTAL = "EXPERIMENTAL"
    VALIDATED = "VALIDATED"
    ACTIVE = "ACTIVE"
    DEGRADED = "DEGRADED"
    REJECTED = "REJECTED"


@dataclass(slots=True)
class ModelSpec:
    """Metadata, calibration, and hardware budget record for a registered model."""

    model_id: str
    version: str
    family: str  # e.g. linear_baseline, lightgbm, hmm_regime, tsfm
    target: str  # e.g. fwd_21d_excess_ret, dir_5d_prob, regime_posterior
    status: ModelStatus = ModelStatus.EXPERIMENTAL
    hyperparams: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, float] = field(default_factory=dict)
    estimated_ram_mb: float = 0.0
    notes: str = ""
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def to_dict(self) -> dict[str, Any]:
        raw = asdict(self)
        raw["status"] = self.status.value
        raw["updated_at"] = self.updated_at.isoformat()
        return raw

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ModelSpec:
        return cls(
            model_id=str(raw["model_id"]),
            version=str(raw["version"]),
            family=str(raw["family"]),
            target=str(raw["target"]),
            status=ModelStatus(str(raw.get("status", "EXPERIMENTAL"))),
            hyperparams=dict(raw.get("hyperparams", {})),
            metrics={str(k): float(v) for k, v in dict(raw.get("metrics", {})).items()},
            estimated_ram_mb=float(raw.get("estimated_ram_mb", 0.0)),
            notes=str(raw.get("notes", "")),
            updated_at=datetime.fromisoformat(str(raw["updated_at"])),
        )


class ModelRegistry:
    """Atomic JSON registry tracking candidate, validated, active, and degraded models."""

    def __init__(self, path: Path = DEFAULT_MODEL_REGISTRY_PATH) -> None:
        self._path = path
        self._models: dict[tuple[str, str], ModelSpec] = {}
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        raw = json.loads(self._path.read_text(encoding="utf-8"))
        for item in raw.get("models", []):
            if isinstance(item, dict):
                spec = ModelSpec.from_dict(item)
                self._models[(spec.model_id, spec.version)] = spec

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"models": [m.to_dict() for m in self._models.values()]}
        tmp = self._path.with_name(f".{self._path.name}.tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, self._path)

    def register(self, spec: ModelSpec) -> ModelSpec:
        self._models[(spec.model_id, spec.version)] = spec
        self._save()
        return spec

    def set_status(
        self,
        model_id: str,
        version: str,
        status: ModelStatus,
        *,
        metrics: dict[str, float] | None = None,
        notes: str | None = None,
    ) -> ModelSpec:
        key = (model_id, version)
        spec = self._models[key]
        spec.status = status
        if metrics is not None:
            spec.metrics.update(metrics)
        if notes is not None:
            spec.notes = notes
        spec.updated_at = datetime.now(UTC)
        self._save()
        return spec

    def get_active(self, target: str | None = None) -> list[ModelSpec]:
        return [
            m
            for m in self._models.values()
            if m.status is ModelStatus.ACTIVE and (target is None or m.target == target)
        ]

    def list_all(self) -> list[ModelSpec]:
        return list(self._models.values())
