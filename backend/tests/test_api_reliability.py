from app.api import (
    engine_connection_state,
    operational_engine_status,
)


def test_operational_engine_status_never_accepts_orders_while_degraded() -> None:
    assert operational_engine_status("paused", {"state": "connected"})[:2] == (
        "paused",
        False,
    )
    assert operational_engine_status("running", {"state": "connected"})[:2] == (
        "active",
        True,
    )
    assert operational_engine_status("running", {"state": "degraded"})[:2] == (
        "degraded",
        False,
    )
    assert operational_engine_status("running", {"state": "circuit_open"})[:2] == (
        "circuit_open",
        False,
    )


def test_engine_gate_ignores_research_failures_but_blocks_execution_dependencies() -> None:
    auxiliary = {
        "state": "degraded",
        "health": {
            "failed_operations": [
                {"channel": "data", "operation": "historical_research"}
            ]
        },
    }

    assert engine_connection_state(auxiliary) == "connected"
    assert operational_engine_status("running", auxiliary)[:2] == ("active", True)
    for channel, operation in [
        ("trading", "orders:open"),
        ("trading", "asset"),
        ("data", "latest_quotes"),
    ]:
        critical = {
            "state": "degraded",
            "health": {
                "failed_operations": [
                    {"channel": channel, "operation": operation}
                ]
            },
        }
        assert engine_connection_state(critical) == "degraded"
        assert operational_engine_status("running", critical)[:2] == (
            "degraded",
            False,
        )
