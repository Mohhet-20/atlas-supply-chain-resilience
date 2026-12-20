"""Inventory & stockout intelligence (``inv-1``): versioned configuration, vocabulary and fixed statements.

Everything here is decision support. Analyses never create orders, change allocations or modify inventory, and a
projection is conditional on its stated inventory, demand and replenishment assumptions.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ALGORITHM_VERSION = "inv-1"
DEMAND_PRIORITY = ("CONSUMPTION", "DEMAND", "SALES")  # one kind per product-facility; never mixed
DEMAND_KINDS = (*DEMAND_PRIORITY, "ADJUSTMENT")
RECEIPT_STATUSES = ("CONFIRMED", "IN_TRANSIT", "PLANNED", "PROPOSED", "DELAYED", "UNKNOWN")
MAX_STORED_SERIES = 366
MAX_ROW_ERRORS_RETURNED = 200

DISCLAIMER = (
    "Decision support only. A projection is conditional on the inventory, demand and replenishment assumptions listed "
    "with it; it is not a forecast, a probability or an instruction. ATLAS places no orders and changes no inventory."
)
CLASSIFICATION_NOTE = (
    "Classifications are deterministic rules over recorded data (see docs/models.md). They are heuristics, not "
    "calibrated probabilities. Unknown and insufficient-data results are never merged with confirmed shortages."
)


MAX_SIM_DAY_STEPS = 1_000_000  # iterations x horizon days per pair: keeps one pair well inside the analysis time budget


class SimulationConfig(BaseModel):
    """Optional probabilistic stockout simulation (``stk-mc-1``) added to each projected finding. Unknown fields are
    rejected. Defaults are stated, not tuned."""

    model_config = ConfigDict(extra="forbid")

    iterations: int = Field(default=1000, ge=100, le=5000)
    seed: int = Field(default=1, ge=0, le=2**31 - 1)
    history_days: int = Field(default=90, ge=28, le=730)  # demand history resampled (periods wholly before as-of)
    min_history_days: int = Field(default=28, ge=14, le=365)  # covered days needed to simulate demand
    block_days: int = Field(default=7, ge=1, le=28)
    recency_half_life_days: int | None = Field(
        default=None, ge=7, le=365
    )  # weight recent demand blocks; off by default
    demand_uncertainty: bool = True
    delivery_uncertainty: bool = True
    delivery_history_days: int = Field(default=365, ge=30, le=1095)
    min_delivery_observations: int = Field(default=8, ge=3, le=200)  # per supplier, then pooled, else no delay
    probability_windows: list[int] = Field(default_factory=lambda: [7, 14, 30], min_length=1, max_length=6)
    percentiles: list[float] = Field(default_factory=lambda: [0.1, 0.25, 0.5, 0.75, 0.9], min_length=1, max_length=9)
    min_stockout_events: int = Field(
        default=20, ge=5, le=1000
    )  # simulated stockouts needed before any timing percentile
    alert_probability: float = Field(default=0.2, gt=0, lt=1)  # recommendations trigger at or above this probability

    @field_validator("probability_windows")
    @classmethod
    def _windows(cls, v: list[int]) -> list[int]:
        if any(w < 1 or w > 365 for w in v):
            raise ValueError("probability windows must be between 1 and 365 days")
        return sorted(set(v))

    @field_validator("percentiles")
    @classmethod
    def _pcts(cls, v: list[float]) -> list[float]:
        if any(not 0 < q < 1 for q in v):
            raise ValueError("percentiles must be strictly between 0 and 1")
        out = sorted(set(v))
        if 0.5 not in out:
            out = sorted([*out, 0.5])  # the median is used in the explanation and the recommendations
        return out


class InventoryConfig(BaseModel):
    """Analyst-selectable settings. Every value is bounded; unknown fields are rejected (no organisation id, no code)."""

    model_config = ConfigDict(extra="forbid")

    as_of: datetime | None = None  # resolved to 'now' at creation and stored so reruns reproduce
    horizon_days: int = Field(default=60, ge=1, le=365)
    demand_window_days: int = Field(default=30, ge=7, le=365)
    demand_basis: Literal["AUTO", "CONSUMPTION", "DEMAND", "SALES"] = "AUTO"
    min_demand_observations: int = Field(default=3, ge=2, le=100)
    min_demand_coverage: float = Field(default=0.5, gt=0, le=1)
    max_inventory_age_days: int = Field(default=7, ge=1, le=365)
    low_coverage_days: float = Field(default=7, ge=1, le=90)
    allocated_overlap: Literal["UNKNOWN", "DISTINCT", "INCLUDED_IN_RESERVED"] = "UNKNOWN"
    policy_basis: Literal["AVAILABLE", "USABLE"] = "AVAILABLE"
    include_planned_receipts: bool = False  # PLANNED receipts are excluded unless the analyst opts in
    scenario_start_offset_days: int = Field(default=0, ge=0, le=365)
    forecast_run_id: int | None = Field(default=None, ge=1, le=2**31 - 1)  # drive the projection with a forecast run
    forecast_conversion_factor: float | None = Field(
        default=None, gt=0, le=1e6
    )  # forecast unit -> inventory unit, if they differ
    receipt_delay_days: float | None = Field(default=None, ge=0, le=180)  # explicit delivery-delay scenario
    delivery_assessment_ids: list[int] | None = Field(
        default=None, max_length=200
    )  # use these assessments' estimated arrivals
    delivery_assessment_basis: Literal["POINT", "UPPER_BOUND"] = "POINT"
    simulation: SimulationConfig | None = None  # probabilistic stockout simulation; off unless requested
    product_ids: list[int] | None = Field(default=None, max_length=200)
    facility_ids: list[int] | None = Field(default=None, max_length=200)

    @field_validator("product_ids", "facility_ids")
    @classmethod
    def _ids(cls, v: list[int] | None) -> list[int] | None:
        if v is not None and any(i < 1 or i > 2**31 - 1 for i in v):
            raise ValueError("ids must be positive integers")
        return sorted(set(v)) if v is not None else None

    @field_validator("delivery_assessment_ids")
    @classmethod
    def _aids(cls, v: list[int] | None) -> list[int] | None:
        if v is not None and any(i < 1 or i > 2**31 - 1 for i in v):
            raise ValueError("ids must be positive integers")
        return sorted(set(v)) if v else None

    @model_validator(mode="after")
    def _one_delay_source(self) -> InventoryConfig:
        if self.receipt_delay_days is not None and self.delivery_assessment_ids:
            raise ValueError("Use either receipt_delay_days or delivery_assessment_ids, not both.")
        if self.simulation is not None and self.simulation.iterations * self.horizon_days > MAX_SIM_DAY_STEPS:
            raise ValueError(
                f"simulation.iterations x horizon_days must not exceed {MAX_SIM_DAY_STEPS:,}; lower one of them."
            )
        return self

    @property
    def eligible_statuses(self) -> tuple[str, ...]:
        return ("CONFIRMED", "IN_TRANSIT", "PLANNED") if self.include_planned_receipts else ("CONFIRMED", "IN_TRANSIT")


def config_hash(conf: InventoryConfig) -> str:
    d = conf.model_dump(mode="json")
    if d.get("simulation") is None:
        d.pop("simulation", None)  # analyses without simulation keep the hash they had before the option existed
    elif d["simulation"].get("recency_half_life_days") is None:
        d["simulation"].pop("recency_half_life_days", None)  # likewise for simulations without recency weighting
    raw = json.dumps(d, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()
