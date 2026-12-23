"""Portfolio manager: tracks cash, open positions, and realized/unrealized PnL.

Broker-agnostic and serializable so the live engine can persist and restore it
for crash recovery. Enforces strict cash/cost accounting, duplicate-position
protection, weighted-average scale-ins, partial exits, and equity reconciliation.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class OpenPosition:
    instrument_token: str
    quantity: int
    entry_price: float
    stop_price: float
    entry_cost: float = 0.0
    side: str = "LONG"  # "LONG" or "SHORT"

    @property
    def is_short(self) -> bool:
        return self.side.upper() == "SHORT"


@dataclass(slots=True)
class ReconciliationReport:
    expected_equity: float
    actual_equity: float
    discrepancy: float
    is_reconciled: bool


def _validate_positive(value: float, name: str) -> None:
    if value <= 0:
        raise ValueError(f"{name} must be > 0, got {value}")


def _validate_non_negative(value: float, name: str) -> None:
    if value < 0:
        raise ValueError(f"{name} must be >= 0, got {value}")


@dataclass(slots=True)
class Portfolio:
    starting_cash: float
    cash: float
    realized_pnl: float = 0.0
    positions: dict[str, OpenPosition] = field(default_factory=dict)

    @classmethod
    def new(cls, starting_cash: float) -> Portfolio:
        _validate_positive(starting_cash, "starting_cash")
        return cls(starting_cash=starting_cash, cash=starting_cash)

    def has_position(self, token: str) -> bool:
        return token in self.positions

    def open(self, position: OpenPosition, cost: float = 0.0) -> None:
        if position.instrument_token in self.positions:
            raise ValueError(f"Position already open for {position.instrument_token}")
        _validate_positive(position.quantity, "quantity")
        _validate_positive(position.entry_price, "entry_price")
        _validate_non_negative(position.stop_price, "stop_price")
        _validate_non_negative(position.entry_cost, "position.entry_cost")
        _validate_non_negative(cost, "cost")
        side = position.side.upper()
        if side not in {"LONG", "SHORT"}:
            raise ValueError(f"side must be LONG or SHORT, got {position.side}")

        total_entry_cost = position.entry_cost + cost
        # For both LONG purchase and collateralized SHORT margin, lock notional + fee.
        self.cash -= position.entry_price * position.quantity + cost
        self.positions[position.instrument_token] = OpenPosition(
            instrument_token=position.instrument_token,
            quantity=position.quantity,
            entry_price=position.entry_price,
            stop_price=position.stop_price,
            entry_cost=total_entry_cost,
            side=side,
        )

    def add_to_position(
        self,
        token: str,
        quantity: int,
        price: float,
        cost: float = 0.0,
        *,
        stop_price: float | None = None,
        side: str = "LONG",
    ) -> OpenPosition:
        """Open a new position or scale into an existing one with weighted average entry."""
        _validate_positive(quantity, "quantity")
        _validate_positive(price, "price")
        _validate_non_negative(cost, "cost")
        if stop_price is not None:
            _validate_non_negative(stop_price, "stop_price")
        norm_side = side.upper()
        if norm_side not in {"LONG", "SHORT"}:
            raise ValueError(f"side must be LONG or SHORT, got {side}")

        pos = self.positions.get(token)
        if pos is None:
            new_pos = OpenPosition(
                instrument_token=token,
                quantity=quantity,
                entry_price=price,
                stop_price=stop_price or 0.0,
                side=norm_side,
            )
            self.open(new_pos, cost=cost)
            return self.positions[token]
        if pos.side.upper() != norm_side:
            raise ValueError(
                f"Cannot scale {norm_side} into existing {pos.side} position for {token}"
            )

        new_qty = pos.quantity + quantity
        weighted_entry = (pos.entry_price * pos.quantity + price * quantity) / new_qty
        self.cash -= price * quantity + cost
        pos.quantity = new_qty
        pos.entry_price = weighted_entry
        pos.entry_cost += cost
        if stop_price is not None:
            pos.stop_price = stop_price
        return pos

    def close_partial(
        self, token: str, quantity: int, exit_price: float, cost: float = 0.0
    ) -> float:
        """Close ``quantity`` shares of ``token`` and return realized net PnL."""
        pos = self.positions[token]
        _validate_positive(quantity, "quantity")
        if quantity > pos.quantity:
            raise ValueError(f"Cannot close {quantity} shares of {token}; only {pos.quantity} open")
        _validate_positive(exit_price, "exit_price")
        _validate_non_negative(cost, "cost")

        allocated_entry_cost = pos.entry_cost * (quantity / pos.quantity)
        if pos.is_short:
            # Collateral locked was entry_price * qty; return collateral + (entry - exit) * qty.
            proceeds = (2.0 * pos.entry_price - exit_price) * quantity - cost
            gross_pnl = (pos.entry_price - exit_price) * quantity
        else:
            proceeds = exit_price * quantity - cost
            gross_pnl = (exit_price - pos.entry_price) * quantity
        self.cash += proceeds
        pnl = gross_pnl - allocated_entry_cost - cost
        self.realized_pnl += pnl

        if quantity == pos.quantity:
            del self.positions[token]
        else:
            pos.quantity -= quantity
            pos.entry_cost -= allocated_entry_cost
        return pnl

    def close(self, token: str, exit_price: float, cost: float = 0.0) -> float:
        """Close an entire open position at ``exit_price`` and return net realized PnL."""
        pos = self.positions[token]
        return self.close_partial(token, pos.quantity, exit_price, cost=cost)

    def gross_unrealized_pnl(self, marks: dict[str, float]) -> float:
        """Unrealized PnL before subtracting open entry transaction costs."""
        total = 0.0
        for t, p in self.positions.items():
            mark = marks.get(t, p.entry_price)
            if p.is_short:
                total += (p.entry_price - mark) * p.quantity
            else:
                total += (mark - p.entry_price) * p.quantity
        return total

    def unrealized_pnl(self, marks: dict[str, float]) -> float:
        """Net unrealized PnL after accounting for open entry transaction costs."""
        total = 0.0
        for t, p in self.positions.items():
            mark = marks.get(t, p.entry_price)
            gross = (
                (p.entry_price - mark) * p.quantity
                if p.is_short
                else (mark - p.entry_price) * p.quantity
            )
            total += gross - p.entry_cost
        return total

    def equity(self, marks: dict[str, float]) -> float:
        """Total equity = cash + marked collateralized value of open LONG/SHORT positions."""
        holdings = 0.0
        for t, p in self.positions.items():
            mark = marks.get(t, p.entry_price)
            if p.is_short:
                holdings += (2.0 * p.entry_price - mark) * p.quantity
            else:
                holdings += mark * p.quantity
        return self.cash + holdings

    def reconcile(
        self, marks: dict[str, float] | None = None, *, tol: float = 1e-6
    ) -> ReconciliationReport:
        """Verify ``equity == starting_cash + realized_pnl + net_unrealized_pnl``."""
        mark_map = marks or {}
        actual = self.equity(mark_map)
        expected = self.starting_cash + self.realized_pnl + self.unrealized_pnl(mark_map)
        discrepancy = actual - expected
        return ReconciliationReport(
            expected_equity=expected,
            actual_equity=actual,
            discrepancy=discrepancy,
            is_reconciled=abs(discrepancy) <= tol,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "starting_cash": self.starting_cash,
            "cash": self.cash,
            "realized_pnl": self.realized_pnl,
            "positions": {
                t: {
                    "instrument_token": p.instrument_token,
                    "quantity": p.quantity,
                    "entry_price": p.entry_price,
                    "stop_price": p.stop_price,
                    "entry_cost": p.entry_cost,
                    "side": p.side,
                }
                for t, p in self.positions.items()
            },
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> Portfolio:
        raw_positions = data.get("positions", {})
        positions: dict[str, OpenPosition] = {}
        if isinstance(raw_positions, dict):
            for token, p in raw_positions.items():
                positions[token] = OpenPosition(
                    instrument_token=str(p["instrument_token"]),
                    quantity=int(_num(p["quantity"])),
                    entry_price=_num(p["entry_price"]),
                    stop_price=_num(p["stop_price"]),
                    entry_cost=_num(p.get("entry_cost", 0.0)),
                    side=str(p.get("side", "LONG")).upper(),
                )
        return cls(
            starting_cash=_num(data["starting_cash"]),
            cash=_num(data["cash"]),
            realized_pnl=_num(data.get("realized_pnl", 0.0)),
            positions=positions,
        )


def _num(value: object) -> float:
    """Coerce a JSON-loaded value into a float."""
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        return float(value)
    raise TypeError(f"expected a number, got {type(value).__name__}")
