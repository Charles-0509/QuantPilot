"""Which orders a circuit breaker, a pause or an emergency action may touch.

Three actions are kept separate (checklist 01):

1. ``halt_new_risk``: stop creating new risk.  Automatic circuit breakers and
   the user's ordinary pause use this scope.  Only QuantPilot *entry* orders
   that have not filled are cancelled; exits, every protective leg (stop loss,
   take profit, trailing stop) and the user's manual orders stay untouched.
2. Strategy scope: the same, restricted to one strategy's entries.
3. ``account``: an explicit user emergency.  Every open order is cancelled,
   manual orders and protective legs included.

The backtester uses ``cancel_on_halt`` for its pending actions so that both
sides keep the same protections after a breaker trips.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from .instruments import is_option_symbol

ROLE_MANUAL = "manual"
ROLE_ENTRY = "entry"
ROLE_EXIT = "exit"
ROLE_PROTECTIVE = "protective"
ROLE_CASH_ENTRY = "cash_entry"
ROLE_CASH_EXIT = "cash_exit"

ROLE_LABELS = {
    ROLE_MANUAL: "手工/外部订单",
    ROLE_ENTRY: "策略入场单",
    ROLE_EXIT: "策略离场单",
    ROLE_PROTECTIVE: "保护单（止损/止盈/移动止损）",
    ROLE_CASH_ENTRY: "现金管理买单",
    ROLE_CASH_EXIT: "现金管理卖单",
}

# Roles cancelled when new risk is halted: unfilled entries only.
HALT_CANCEL_ROLES = frozenset({ROLE_ENTRY, ROLE_CASH_ENTRY})
TERMINAL = {"filled", "canceled", "cancelled", "expired", "rejected", "replaced"}
STOP_TYPES = {"stop", "stop_limit", "trailing_stop"}


def cancel_on_halt(role: str) -> bool:
    return role in HALT_CANCEL_ROLES


def _text(value: Any) -> str:
    if hasattr(value, "value"):
        value = value.value
    text = str(value or "").lower()
    return text.split(".")[-1]


def order_status(order: dict[str, Any]) -> str:
    return _text(order.get("status"))


def is_open(order: dict[str, Any]) -> bool:
    return order_status(order) not in TERMINAL


def order_role(order: dict[str, Any], known_roles: dict[str, str] | None = None) -> str:
    """Classify one (flattened) broker order.

    ``known_roles`` maps broker order ids recorded by QuantPilot to a role;
    it covers legs whose broker client ids carry no QuantPilot prefix.
    """
    known_roles = known_roles or {}
    order_id = str(order.get("id") or "")
    parent_id = str(order.get("parent_order_id") or "")
    client_id = str(order.get("client_order_id") or "")
    if order_id in known_roles:
        return known_roles[order_id]
    if parent_id and (parent_id in known_roles or client_id.startswith("qp-")):
        return ROLE_PROTECTIVE
    if client_id.startswith(("qp-t-", "qp-p-")):
        return ROLE_PROTECTIVE
    if client_id.startswith(("qp-b-", "qp-x-")):
        return ROLE_ENTRY
    if client_id.startswith(("qp-s-", "qp-c-")):
        return ROLE_EXIT
    if client_id.startswith("qp-sweep-buy"):
        return ROLE_CASH_ENTRY
    if client_id.startswith("qp-sweep-sell"):
        return ROLE_CASH_EXIT
    return ROLE_MANUAL


def remaining_qty(order: dict[str, Any]) -> float:
    try:
        qty = float(order.get("qty") or 0)
        filled = float(order.get("filled_qty") or 0)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, qty - filled)


def summarize(order: dict[str, Any], role: str) -> dict[str, Any]:
    return {
        "order_id": str(order.get("id") or ""),
        "client_order_id": str(order.get("client_order_id") or ""),
        "symbol": str(order.get("symbol") or "").upper(),
        "side": _text(order.get("side")),
        "type": _text(order.get("type") or order.get("order_type")),
        "status": order_status(order),
        "qty": order.get("qty"),
        "filled_qty": order.get("filled_qty"),
        "remaining_qty": remaining_qty(order),
        "role": role,
        "role_label": ROLE_LABELS[role],
        **(
            {"parent_order_id": str(order["parent_order_id"])}
            if order.get("parent_order_id")
            else {}
        ),
    }


def halt_plan(
    orders: list[dict[str, Any]],
    known_roles: dict[str, str] | None = None,
    *,
    scope: str = "entries",
    strategy_orders: set[str] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Split open orders into ``cancel`` and ``keep``.

    ``scope`` is ``entries`` (halt new risk), ``strategy`` (entries whose id is
    in ``strategy_orders``) or ``account`` (everything).
    """
    cancel: list[dict[str, Any]] = []
    keep: list[dict[str, Any]] = []
    for order in orders:
        if not is_open(order):
            continue
        order_id = str(order.get("id") or "")
        role = order_role(order, known_roles)
        # A user can supply arbitrary client_order_id strings. A prefix alone
        # is useful for display, never authority to cancel someone else's order.
        if cancel_on_halt(role) and order_id not in (known_roles or {}):
            role = ROLE_MANUAL
        if scope == "account":
            # Cancelling a bracket parent cancels its legs; list legs separately only
            # when their parent is not open anymore.
            target = True
        elif scope == "strategy":
            target = cancel_on_halt(role) and str(order.get("id") or "") in (
                strategy_orders or set()
            )
        else:
            target = cancel_on_halt(role)
        (cancel if target else keep).append(summarize(order, role))
    return {"cancel": cancel, "keep": keep}


def protection_coverage(
    ledger: dict[tuple[str, str], float],
    orders: list[dict[str, Any]],
    known_roles: dict[str, str],
    order_strategy: dict[str, str],
    configured: dict[str, bool],
    *,
    positions: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """Compare each strategy position with its broker-side protective stop quantity.

    ``order_strategy`` maps order ids (parents and legs) to strategy ids;
    ``configured`` tells whether the strategy defines a stop or trailing stop.
    Options are managed by the engine itself and are reported as such.
    """
    protected: dict[tuple[str, str], float] = defaultdict(float)
    uncertain = set()
    by_id = {str(order.get("id")): order for order in orders if order.get("id")}
    seen_stops = set()
    for order in orders:
        if not is_open(order):
            continue
        if order_role(order, known_roles) != ROLE_PROTECTIVE:
            continue
        order_id = str(order.get("id") or "")
        strategy_id = order_strategy.get(order_id) or order_strategy.get(
            str(order.get("parent_order_id") or "")
        )
        if not strategy_id:
            continue
        key = (strategy_id, str(order.get("symbol") or "").upper())
        parent = by_id.get(str(order.get("parent_order_id") or ""))
        if order_status(order) == "held" and (
            order.get("_unfilled_parent")
            or (
                parent
                and _text(parent.get("side")) != _text(order.get("side"))
                and order_status(parent) != "filled"
            )
        ):
            continue
        if order.get("_group_unknown") or order_status(order) in {
            "pending_cancel",
            "pending_replace",
            "unknown",
        }:
            uncertain.add(key)
            continue
        if _text(order.get("type") or order.get("order_type")) not in STOP_TYPES:
            continue
        if _text(order.get("side")) != ("buy" if ledger.get(key, 0) < 0 else "sell"):
            uncertain.add(key)
            continue
        if not order_id or order_id in seen_stops:
            continue
        seen_stops.add(order_id)
        protected[key] += remaining_qty(order)
    rows = []
    for (strategy_id, symbol), qty in sorted(ledger.items()):
        if abs(qty) < 1e-9:
            continue
        size = abs(qty)
        cover = protected.get((strategy_id, symbol), 0.0)
        option = is_option_symbol(symbol)
        if (strategy_id, symbol) in uncertain:
            status = "unknown"
        elif option:
            status = "engine_managed"
        elif not configured.get(strategy_id, False):
            status = "not_configured"
        elif abs(cover - size) <= 1e-6:
            status = "protected"
        elif cover < size:
            status = "unprotected"
        else:
            status = "over_protected"
        rows.append(
            {
                "strategy_id": strategy_id,
                "symbol": symbol,
                "owned_qty": qty,
                "protected_qty": round(cover, 6),
                "status": status,
                **({"broker_qty": positions.get(symbol)} if positions is not None else {}),
            }
        )
    return rows


COVERAGE_PROBLEMS = {"unprotected", "over_protected", "unknown"}
