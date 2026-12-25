from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from app.database import Base
from app.models import (
    AuthUser,
    AuxiliaryIntent,
    BacktestRun,
    EventLog,
    OrderRecord,
    ResearchStudy,
    Signal,
    Strategy,
)
from app.services.engine import UNRESOLVED_ORDER_STATUSES
from sqlalchemy import create_engine, exists, func, literal_column, or_, select
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, aliased, defer
from sqlalchemy.sql.expression import ClauseElement, Executable

ROOT = Path(__file__).resolve().parents[2]


class _ExplainQueryPlan(Executable, ClauseElement):
    inherit_cache = False

    def __init__(self, statement) -> None:
        self.statement = statement


@compiles(_ExplainQueryPlan, "sqlite")
def _compile_explain_query_plan(element: _ExplainQueryPlan, compiler, **kw) -> str:
    return "EXPLAIN QUERY PLAN " + compiler.process(element.statement, **kw)


def _explain_query_plan(session: Session, statement) -> list[str]:
    rows = session.execute(_ExplainQueryPlan(statement)).fetchall()
    return [row[3] for row in rows]


def _seed_populated_db(engine) -> tuple[int, str, datetime, datetime]:
    now = datetime(2026, 5, 10, 16, 0, tzinfo=UTC)
    day_start = datetime(2026, 5, 10, 4, 0, tzinfo=UTC)
    symbols = ["AAPL", "MSFT", "NVDA", "SPY", "QQQ", "TSLA"]
    scopes = ["alpaca:paper:acct1", "alpaca:paper:acct2", "ibkr:paper:DU1"]
    signal_statuses = [
        "filled",
        "rejected",
        "submitted",
        "pending_reconciliation",
        "pending_submission",
    ]
    order_statuses = ["filled", "rejected", "canceled", "new"]
    intent_statuses = ["completed", "canceled", "pending_reconciliation", "review_required"]
    levels = ["info", "warning", "error", "critical"]

    with Session(engine) as session:
        users = [
            AuthUser(
                id=uid,
                username=f"user{uid}",
                username_normalized=f"user{uid}",
                password_hash="hash",
                role="user",
            )
            for uid in (1, 2, 3)
        ]
        session.add_all(users)
        strategies = [
            Strategy(
                id=f"strat-{uid}-{idx}",
                owner_user_id=uid,
                name=f"Strategy {uid}-{idx}",
                definition={"symbols": symbols},
            )
            for uid in (1, 2, 3)
            for idx in (1, 2)
        ]
        session.add_all(strategies)
        session.flush()

        events = []
        signals = []
        orders = []
        intents = []
        backtests = []
        studies = []

        for i in range(600):
            uid = (i % 3) + 1
            ts = now - timedelta(minutes=i)
            strat_id = f"strat-{uid}-{(i % 2) + 1}"
            sym = symbols[i % len(symbols)]
            scope = scopes[i % len(scopes)]

            events.append(
                EventLog(
                    user_id=uid,
                    level=levels[i % len(levels)],
                    category="engine",
                    message=f"event-{i}",
                    created_at=ts,
                )
            )
            sig_id = f"sig-{i}"
            sig_payload: dict[str, object] = {}
            if i % 50 == 0:
                sig_payload["trailing_stop"] = {"mode": "percent", "value": 5.0}
            if i % 100 == 0:
                sig_payload["trailing_stop_intent"] = {"status": "pending_submission"}
            signals.append(
                Signal(
                    id=sig_id,
                    user_id=uid,
                    unique_key=f"uniq-{i}",
                    strategy_id=strat_id,
                    symbol=sym,
                    bar_timestamp=ts,
                    action="buy",
                    price=100.0,
                    status=signal_statuses[i % len(signal_statuses)],
                    payload=sig_payload,
                    created_at=ts,
                )
            )
            orders.append(
                OrderRecord(
                    id=f"ord-{i:06d}",
                    user_id=uid,
                    client_order_id=f"cid-{i:06d}",
                    strategy_id=strat_id,
                    signal_id=sig_id,
                    account_scope=scope if i % 10 != 0 else None,
                    execution_at=ts if i % 3 != 0 else None,
                    symbol=sym,
                    side="buy",
                    order_type="market",
                    qty=10.0,
                    status=order_statuses[i % len(order_statuses)],
                    filled_qty=10.0 if i % 2 == 0 else 0.0,
                    submitted_at=ts - timedelta(seconds=5),
                )
            )

        for i in range(300):
            uid = (i % 3) + 1
            ts = now - timedelta(minutes=i)
            strat_id = f"strat-{uid}-{(i % 2) + 1}"
            intents.append(
                AuxiliaryIntent(
                    client_order_id=f"aux-{i:06d}",
                    user_id=uid,
                    account_scope=scopes[i % len(scopes)],
                    strategy_id=strat_id,
                    symbol=symbols[i % len(symbols)],
                    purpose="protective",
                    qty=5.0,
                    status=intent_statuses[i % len(intent_statuses)],
                    created_at=ts,
                )
            )
            backtests.append(
                BacktestRun(
                    id=f"bt-{i:06d}",
                    user_id=uid,
                    strategy_id=strat_id,
                    status="completed",
                    created_at=ts,
                )
            )
            studies.append(
                ResearchStudy(
                    id=f"study-{i:06d}",
                    user_id=uid,
                    strategy_id=strat_id,
                    status="completed",
                    train_start=ts - timedelta(days=30),
                    train_end=ts - timedelta(days=10),
                    oos_end=ts,
                    created_at=ts,
                )
            )

        session.add_all(events)
        session.add_all(signals)
        session.add_all(orders)
        session.add_all(intents)
        session.add_all(backtests)
        session.add_all(studies)
        session.commit()

    return 1, "strat-1-1", day_start, now


def _build_engine(tmp_path: Path, mode: str):
    db_path = tmp_path / f"plans-{mode}.db"
    if mode == "alembic":
        env = os.environ.copy()
        env["INVESTOR_DB_PATH"] = str(db_path)
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=ROOT,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        engine = create_engine(f"sqlite:///{db_path}")
    else:
        engine = create_engine(f"sqlite:///{db_path}")
        Base.metadata.create_all(bind=engine)
    return engine


@pytest.mark.parametrize("mode", ["init_db", "alembic"])
def test_hot_queries_use_composite_and_expression_indexes(tmp_path: Path, mode: str) -> None:
    engine = _build_engine(tmp_path, mode)
    try:
        user_id, strategy_id, day_start, now = _seed_populated_db(engine)
        scope = "alpaca:paper:acct1"

        with Session(engine) as session:
            # 1. /api/dashboard recent events
            plan = _explain_query_plan(
                session,
                select(EventLog)
                .where(EventLog.user_id == user_id)
                .order_by(EventLog.created_at.desc())
                .limit(12),
            )
            joined = " | ".join(plan)
            assert "USING INDEX ix_event_logs_user_created" in joined, joined
            assert "USE TEMP B-TREE FOR ORDER BY" not in joined, joined

            # 2. /api/events
            plan = _explain_query_plan(
                session,
                select(EventLog)
                .where(EventLog.user_id == user_id)
                .order_by(EventLog.created_at.desc())
                .limit(100),
            )
            joined = " | ".join(plan)
            assert "USING INDEX ix_event_logs_user_created" in joined, joined
            assert "USE TEMP B-TREE FOR ORDER BY" not in joined, joined

            # 3. /api/monitoring/summary problem events
            plan = _explain_query_plan(
                session,
                select(EventLog)
                .where(
                    EventLog.user_id == user_id,
                    EventLog.created_at >= day_start,
                    EventLog.level.in_(["warning", "error", "critical"]),
                )
                .order_by(EventLog.created_at.desc())
                .limit(20),
            )
            joined = " | ".join(plan)
            assert "USING INDEX ix_event_logs_user_created" in joined, joined
            assert "USE TEMP B-TREE FOR ORDER BY" not in joined, joined

            # 4. /api/dashboard recent signals
            plan = _explain_query_plan(
                session,
                select(Signal)
                .where(Signal.user_id == user_id)
                .order_by(Signal.created_at.desc())
                .limit(8),
            )
            joined = " | ".join(plan)
            assert "USING INDEX ix_signals_user_created_status" in joined, joined
            assert "USE TEMP B-TREE FOR ORDER BY" not in joined, joined

            # 5. /api/signals
            plan = _explain_query_plan(
                session,
                select(Signal)
                .where(Signal.user_id == user_id)
                .order_by(Signal.created_at.desc())
                .limit(50),
            )
            joined = " | ".join(plan)
            assert "USING INDEX ix_signals_user_created_status" in joined, joined
            assert "USE TEMP B-TREE FOR ORDER BY" not in joined, joined

            # 6. /api/monitoring/summary monitoring_signals_today (covering index)
            plan = _explain_query_plan(
                session,
                select(Signal.status, func.count())
                .where(Signal.user_id == user_id, Signal.created_at >= day_start)
                .group_by(Signal.status),
            )
            joined = " | ".join(plan)
            assert "USING COVERING INDEX ix_signals_user_created_status" in joined, joined

            # 7. /api/monitoring/summary last_signal (covering index)
            plan = _explain_query_plan(
                session,
                select(func.max(Signal.created_at)).where(Signal.user_id == user_id),
            )
            joined = " | ".join(plan)
            assert "USING COVERING INDEX ix_signals_user_created_status" in joined, joined

            # 8. engine._has_pending_reconciliation (covering index)
            plan = _explain_query_plan(
                session,
                select(Signal.symbol).where(
                    Signal.user_id == user_id,
                    Signal.strategy_id == strategy_id,
                    Signal.status.in_(UNRESOLVED_ORDER_STATUSES),
                ),
            )
            joined = " | ".join(plan)
            assert "USING COVERING INDEX ix_signals_user_strategy_status_symbol" in joined, joined

            # 9. recent_fills (with account filter and without)
            for account in (scope, None):
                stmt = select(OrderRecord).where(
                    OrderRecord.user_id == user_id,
                    OrderRecord.strategy_id.is_not(None),
                    OrderRecord.filled_qty > 0,
                )
                if account is not None:
                    stmt = stmt.where(
                        (OrderRecord.account_scope == account) | OrderRecord.account_scope.is_(None)
                    )
                stmt = stmt.order_by(
                    func.coalesce(OrderRecord.execution_at, OrderRecord.submitted_at).desc(),
                    OrderRecord.id.desc(),
                ).limit(12)
                plan = _explain_query_plan(session, stmt)
                joined = " | ".join(plan)
                assert "USING INDEX ix_orders_user_exec_sort" in joined, joined
                assert "USE TEMP B-TREE FOR ORDER BY" not in joined, joined

            # 10. /api/monitoring/summary monitoring_fills_today
            plan = _explain_query_plan(
                session,
                select(func.count())
                .select_from(OrderRecord)
                .where(
                    OrderRecord.user_id == user_id,
                    OrderRecord.account_scope == scope,
                    OrderRecord.filled_qty > 0,
                    OrderRecord.execution_at >= day_start,
                    OrderRecord.execution_at <= now,
                ),
            )
            joined = " | ".join(plan)
            assert "USING INDEX ix_orders_user_scope_exec" in joined, joined

            # 11. /api/monitoring/summary monitoring_rejected_today (covering index)
            plan = _explain_query_plan(
                session,
                select(func.count())
                .select_from(OrderRecord)
                .where(
                    OrderRecord.user_id == user_id,
                    OrderRecord.account_scope == scope,
                    OrderRecord.submitted_at >= day_start,
                    OrderRecord.submitted_at <= now,
                    OrderRecord.status == "rejected",
                ),
            )
            joined = " | ".join(plan)
            assert "USING COVERING INDEX ix_orders_user_scope_status_sub" in joined, joined

            # 12. engine._parent_record_for_leg
            plan = _explain_query_plan(
                session,
                select(OrderRecord).where(
                    OrderRecord.user_id == user_id,
                    OrderRecord.strategy_id.is_not(None),
                    OrderRecord.symbol == "AAPL",
                ),
            )
            joined = " | ".join(plan)
            assert "USING INDEX ix_orders_user_symbol" in joined, joined

            # 13. /api/engine pending auxiliary_intents
            plan = _explain_query_plan(
                session,
                select(AuxiliaryIntent)
                .where(
                    AuxiliaryIntent.user_id == user_id,
                    AuxiliaryIntent.status.in_(["pending_reconciliation", "review_required"]),
                )
                .order_by(AuxiliaryIntent.created_at.desc()),
            )
            joined = " | ".join(plan)
            assert "USING INDEX ix_auxiliary_intents_user_status_created" in joined, joined

            # 14. /api/backtests
            plan = _explain_query_plan(
                session,
                select(BacktestRun)
                .where(BacktestRun.user_id == user_id)
                .options(
                    defer(BacktestRun.equity_curve),
                    defer(BacktestRun.benchmark_curve),
                    defer(BacktestRun.trades),
                    defer(BacktestRun.decisions),
                )
                .order_by(BacktestRun.created_at.desc())
                .limit(50),
            )
            joined = " | ".join(plan)
            assert "USING INDEX ix_backtest_runs_user_created" in joined, joined
            assert "USE TEMP B-TREE FOR ORDER BY" not in joined, joined

            # 15. /api/research/studies (unfiltered)
            plan = _explain_query_plan(
                session,
                select(ResearchStudy)
                .where(ResearchStudy.user_id == user_id)
                .order_by(ResearchStudy.created_at.desc())
                .limit(30),
            )
            joined = " | ".join(plan)
            assert "USING INDEX ix_research_studies_user_created" in joined, joined
            assert "USE TEMP B-TREE FOR ORDER BY" not in joined, joined

            # 16. /api/research/studies (filtered by strategy_id)
            plan = _explain_query_plan(
                session,
                select(ResearchStudy)
                .where(
                    ResearchStudy.user_id == user_id,
                    ResearchStudy.strategy_id == strategy_id,
                )
                .order_by(ResearchStudy.created_at.desc())
                .limit(30),
            )
            joined = " | ".join(plan)
            assert "USING INDEX ix_research_studies_user_strategy_created" in joined, joined
            assert "USE TEMP B-TREE FOR ORDER BY" not in joined, joined

            # 17. engine._pending_trailing_signal_ids (partial expression index on signals)
            trailing_status_expr = func.json_extract(
                Signal.payload,
                literal_column("'$.trailing_stop_intent.status'"),
            )
            plan = _explain_query_plan(
                session,
                select(Signal).where(
                    Signal.user_id == user_id,
                    trailing_status_expr.in_(UNRESOLVED_ORDER_STATUSES),
                ),
            )
            joined = " | ".join(plan)
            assert "USING INDEX ix_signals_user_trailing_intent_status" in joined, joined
            assert "SCAN" not in joined, joined

            # 18. engine._ensure_trailing_intents_for_filled_entries (NOT EXISTS anti-join on orders)
            trailing_cfg_expr = func.json_extract(
                Signal.payload,
                literal_column("'$.trailing_stop'"),
            )
            trailing_order = aliased(OrderRecord)
            has_trailing = exists(
                select(1).where(
                    trailing_order.user_id == user_id,
                    trailing_order.signal_id == OrderRecord.signal_id,
                    trailing_order.order_type == "trailing_stop",
                )
            )
            plan = _explain_query_plan(
                session,
                select(OrderRecord, Signal)
                .join(Signal, Signal.id == OrderRecord.signal_id)
                .where(
                    OrderRecord.user_id == user_id,
                    OrderRecord.side == "buy",
                    OrderRecord.filled_qty > 0,
                    OrderRecord.strategy_id.is_not(None),
                    OrderRecord.signal_id.is_not(None),
                    Signal.user_id == user_id,
                    trailing_cfg_expr.is_not(None),
                    or_(
                        trailing_status_expr.is_(None),
                        trailing_status_expr.not_in(
                            ("pending_submission", "pending_reconciliation", "submitted")
                        ),
                    ),
                    ~has_trailing,
                ),
            )
            joined = " | ".join(plan)
            assert "USING COVERING INDEX ix_orders_user_signal_type" in joined, joined
            assert "SCAN" not in joined, joined
    finally:
        engine.dispose()
