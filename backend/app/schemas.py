from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

Timeframe = Literal["5Min", "15Min", "30Min", "1Hour", "1Day"]
IndicatorName = Literal[
    "SMA",
    "EMA",
    "RSI",
    "MACD",
    "BOLLINGER",
    "ATR",
    "ROC",
    "HIGHEST",
    "LOWEST",
    "VOLUME_SMA",
    "DEVIATION",
]


INDICATOR_ALLOWED_FIELDS: dict[IndicatorName, tuple[str, ...]] = {
    "SMA": ("value",),
    "EMA": ("value",),
    "RSI": ("value",),
    "MACD": ("macd", "signal", "histogram"),
    "BOLLINGER": ("upper", "middle", "lower"),
    "ATR": ("value",),
    "ROC": ("value",),
    "HIGHEST": ("value",),
    "LOWEST": ("value",),
    "VOLUME_SMA": ("value",),
    "DEVIATION": ("value",),
}

INDICATOR_DEFAULT_FIELD: dict[IndicatorName, str] = {
    "SMA": "value",
    "EMA": "value",
    "RSI": "value",
    "MACD": "macd",
    "BOLLINGER": "middle",
    "ATR": "value",
    "ROC": "value",
    "HIGHEST": "value",
    "LOWEST": "value",
    "VOLUME_SMA": "value",
    "DEVIATION": "value",
}


class Operand(BaseModel):
    kind: Literal["price", "indicator", "number"]
    field: str | None = None
    indicator: IndicatorName | None = None
    params: dict[str, float | int | bool] = Field(default_factory=dict)
    value: float | None = None
    offset: int = Field(default=0, ge=0, le=20)

    @model_validator(mode="after")
    def validate_kind(self) -> Operand:
        if self.kind == "number" and self.value is None:
            raise ValueError("常数操作数必须填写数值")
        if self.kind == "price" and self.field not in {"open", "high", "low", "close", "volume"}:
            raise ValueError("价格字段必须是 open/high/low/close/volume")
        if self.kind == "indicator":
            if self.indicator is None:
                raise ValueError("指标操作数必须选择指标")
            allowed = INDICATOR_ALLOWED_FIELDS[self.indicator]
            default_field = INDICATOR_DEFAULT_FIELD[self.indicator]
            if self.field is None or self.field == "" or self.field == "value":
                self.field = default_field
            elif self.field not in allowed:
                raise ValueError(
                    f"指标 {self.indicator} 不支持输出字段 '{self.field}'，"
                    f"仅支持: {'/'.join(allowed)}"
                )
        return self


class Condition(BaseModel):
    type: Literal["condition"] = "condition"
    left: Operand
    operator: Literal[">", ">=", "<", "<=", "==", "crosses_above", "crosses_below"]
    right: Operand
    label: str = ""


class ConditionGroup(BaseModel):
    type: Literal["group"] = "group"
    op: Literal["AND", "OR"] = "AND"
    negate: bool = False
    children: list[ConditionNode] = Field(default_factory=list)


ConditionNode = Annotated[Condition | ConditionGroup, Field(discriminator="type")]
ConditionGroup.model_rebuild()


class ScheduleConfig(BaseModel):
    session: Literal["regular"] = "regular"
    weekdays: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4])

    @field_validator("weekdays")
    @classmethod
    def validate_weekdays(cls, value: list[int]) -> list[int]:
        cleaned = sorted(set(value))
        if any(day < 0 or day > 4 for day in cleaned):
            raise ValueError("仅支持周一至周五")
        return cleaned


class PositionSizing(BaseModel):
    mode: Literal["percent_equity", "fixed_notional", "fixed_qty", "risk_based"] = "percent_equity"
    value: float = Field(default=10.0, gt=0)
    allow_pyramiding: bool = False
    # Total entries per position, including the first one.
    max_additions: int = Field(default=1, ge=1, le=20)
    # How simultaneous entries of one strategy compete for capital:
    # list_order follows the symbol list, score ranks by rate of change over
    # score_lookback bars (ties by symbol), budget_split shares the available
    # buying power equally among the entries triggered on the same bar.
    allocation: Literal["list_order", "score", "budget_split"] = "list_order"
    score_lookback: int = Field(default=20, ge=1, le=500)


class PriceGuard(BaseModel):
    mode: Literal["percent", "atr"] = "percent"
    value: float = Field(gt=0)
    atr_period: int = Field(default=14, ge=2, le=200)


class TrailingStopConfig(BaseModel):
    mode: Literal["percent", "price"] = "percent"
    value: float = Field(gt=0)


class OrderConfig(BaseModel):
    type: Literal["market", "limit"] = "market"
    limit_offset_bps: float = Field(default=10.0, ge=0, le=1000)
    time_in_force: Literal["day", "gtc"] = "day"
    stop_loss: PriceGuard | None = None
    take_profit: PriceGuard | None = None
    trailing_stop: TrailingStopConfig | None = None

    @model_validator(mode="after")
    def validate_exit_orders(self) -> OrderConfig:
        if self.trailing_stop and (self.stop_loss or self.take_profit):
            raise ValueError("移动止损不能与 bracket 止损止盈同时启用")
        if bool(self.stop_loss) != bool(self.take_profit):
            raise ValueError("bracket 订单必须同时配置止损和止盈")
        return self


class StrategyRiskConfig(BaseModel):
    max_symbol_pct: float = Field(default=10.0, gt=0, le=100)
    max_positions: int = Field(default=8, ge=1, le=30)
    cooldown_bars: int = Field(default=1, ge=0, le=1000)


class OptionConfig(BaseModel):
    """Buy-to-open single-leg options chosen from the underlying signal.

    Signals are evaluated on the underlying's bars. Each entry buys one listed
    contract (a call for bullish rules, a put for bearish rules); exits sell the
    same contract. Writing (selling to open) options is not supported.
    """

    right: Literal["call", "put"] = "call"
    min_dte: int = Field(default=14, ge=1, le=365)
    max_dte: int = Field(default=45, ge=1, le=730)
    strike_mode: Literal["atm", "otm_pct", "itm_pct"] = "atm"
    strike_offset_pct: float = Field(default=0.0, ge=0, le=50)
    min_open_interest: int = Field(default=0, ge=0, le=1_000_000)
    max_spread_pct: float = Field(default=25.0, gt=0, le=100)
    stop_loss_pct: float | None = Field(default=50.0, gt=0, le=100)
    take_profit_pct: float | None = Field(default=100.0, gt=0, le=1000)
    close_dte: int = Field(default=1, ge=0, le=60)

    @model_validator(mode="after")
    def validate_window(self) -> OptionConfig:
        if self.max_dte < self.min_dte:
            raise ValueError("期权最长到期天数不能小于最短到期天数")
        if self.close_dte >= self.min_dte:
            raise ValueError("到期前平仓天数必须小于最短到期天数，否则买入后会立即平仓")
        if self.strike_mode == "atm" and self.strike_offset_pct:
            raise ValueError("平值期权不需要行权价偏移")
        return self


class PaperValidationConfig(BaseModel):
    expires_at: AwareDatetime
    max_entries: int = Field(default=2, ge=1, le=4)
    max_quantity: float = Field(default=1, gt=0, le=1)
    max_notional: float = Field(default=1000, gt=0, le=2000)


class RuleDefinition(BaseModel):
    version: Literal[1] = 1
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    symbols: list[str] = Field(min_length=1, max_length=30)
    timeframe: Timeframe = "15Min"
    warmup_bars: int = Field(default=220, ge=30, le=2000)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    entry: ConditionGroup
    exit: ConditionGroup
    position: PositionSizing = Field(default_factory=PositionSizing)
    order: OrderConfig = Field(default_factory=OrderConfig)
    risk: StrategyRiskConfig = Field(default_factory=StrategyRiskConfig)
    paper_validation: PaperValidationConfig | None = None
    # long: buy to open / sell to close (the original behaviour).
    # short: sell to open / buy to cover, stocks only, whole shares.
    direction: Literal["long", "short"] = "long"
    instrument: Literal["stock", "option"] = "stock"
    option: OptionConfig | None = None

    @field_validator("symbols")
    @classmethod
    def normalize_symbols(cls, value: list[str]) -> list[str]:
        symbols = [symbol.strip().upper() for symbol in value if symbol.strip()]
        if not symbols:
            raise ValueError("至少需要一个股票代码")
        if len(set(symbols)) != len(symbols):
            raise ValueError("股票池不能包含重复代码")
        return symbols

    @model_validator(mode="after")
    def validate_instrument(self) -> RuleDefinition:
        if self.instrument == "stock" and self.option is not None:
            raise ValueError("股票策略不能填写期权参数")
        if self.direction == "short":
            if self.instrument != "stock":
                raise ValueError("做空仅支持股票；看跌观点请使用买入看跌期权")
            if self.order.trailing_stop is not None:
                raise ValueError("做空策略暂不支持移动止损，请使用 bracket 止损止盈")
        if self.instrument == "option":
            if self.option is None:
                raise ValueError("期权策略需要填写期权参数")
            if self.order.stop_loss or self.order.take_profit or self.order.trailing_stop:
                raise ValueError("期权不支持 bracket/移动止损，请在期权参数中设置权利金止损止盈")
            if self.position.mode == "risk_based":
                raise ValueError("期权策略请按金额、净值比例或固定张数开仓")
            if self.order.time_in_force != "day":
                raise ValueError("期权订单只使用当日有效（day）")
        return self

    @property
    def is_short(self) -> bool:
        return self.direction == "short"

    @property
    def is_option(self) -> bool:
        return self.instrument == "option"


class StrategyCreate(BaseModel):
    definition: RuleDefinition


class StrategyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    description: str
    template_key: str | None
    is_template: bool
    enabled: bool
    version: int
    definition: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class StrategyVersionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    strategy_id: str
    version: int
    definition: dict[str, Any]
    created_at: datetime


class BacktestRequest(BaseModel):
    strategy_id: str
    start: datetime
    end: datetime
    initial_cash: float = Field(default=100_000, gt=0)
    slippage_bps: float = Field(default=5, ge=0, le=1000)
    commission: float = Field(default=0, ge=0)
    symbols: list[str] | None = Field(default=None, min_length=1, max_length=10)
    benchmark: str = "SPY"
    data_feed: Literal["sip", "iex"] = "sip"
    # Also run the same definition on the other feed and report the differences.
    compare_feed: bool = False

    @field_validator("symbols")
    @classmethod
    def normalize_backtest_symbols(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        symbols = [symbol.strip().upper() for symbol in value if symbol.strip()]
        if not symbols:
            raise ValueError("至少需要一个回测标的")
        if len(set(symbols)) != len(symbols):
            raise ValueError("回测标的不能重复")
        if any(not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", symbol) for symbol in symbols):
            raise ValueError("回测标的代码格式不正确")
        return symbols

    @field_validator("benchmark")
    @classmethod
    def normalize_benchmark(cls, value: str) -> str:
        symbol = value.strip().upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", symbol):
            raise ValueError("基准代码格式不正确")
        return symbol

    @model_validator(mode="after")
    def validate_range(self) -> BacktestRequest:
        if self.end <= self.start:
            raise ValueError("回测结束时间必须晚于开始时间")
        return self


class BacktestRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    strategy_id: str
    status: str
    parameters: dict[str, Any]
    metrics: dict[str, Any]
    equity_curve: list[dict[str, Any]]
    benchmark_curve: list[dict[str, Any]]
    trades: list[dict[str, Any]]
    decisions: list[dict[str, Any]] | None = None
    error: str | None
    created_at: datetime
    completed_at: datetime | None


class BacktestSummaryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    strategy_id: str
    status: str
    parameters: dict[str, Any]
    metrics: dict[str, Any]
    error: str | None
    created_at: datetime
    completed_at: datetime | None


class DraftBacktestRequest(BaseModel):
    definition: RuleDefinition
    start: datetime
    end: datetime
    initial_cash: float = Field(default=100_000, gt=0)
    slippage_bps: float = Field(default=5, ge=0, le=1000)
    commission: float = Field(default=0, ge=0)
    benchmark: str = "SPY"
    data_feed: Literal["sip", "iex"] = "sip"

    @field_validator("benchmark")
    @classmethod
    def normalize_benchmark(cls, value: str) -> str:
        symbol = value.strip().upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", symbol):
            raise ValueError("基准代码格式不正确")
        return symbol

    @model_validator(mode="after")
    def validate_range(self) -> DraftBacktestRequest:
        if self.end <= self.start:
            raise ValueError("回测结束时间必须晚于开始时间")
        return self


class DraftBacktestRead(BaseModel):
    id: str
    status: str
    parameters: dict[str, Any]
    metrics: dict[str, Any]
    equity_curve: list[dict[str, Any]]
    benchmark_curve: list[dict[str, Any]]
    trade_count: int = 0
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None
    created_at: datetime
    completed_at: datetime | None = None


class RiskSettingsUpdate(BaseModel):
    max_symbol_pct: float = Field(gt=0, le=100)
    max_total_exposure_pct: float = Field(gt=0, le=100)
    max_positions: int = Field(ge=1, le=30)
    max_daily_loss_pct: float = Field(gt=0, le=100)
    max_intraday_drawdown_pct: float = Field(gt=0, le=100)
    stale_data_seconds: int = Field(ge=60, le=86400)
    cash_sweep_enabled: bool = Field(default=False)
    cash_sweep_symbol: str = Field(default="SGOV", max_length=16)
    cash_sweep_buffer_pct: float = Field(default=2.0, ge=0.0, le=20.0)
    cash_sweep_paused_until: datetime | None = None
    cash_sweep_cooldown_minutes: int = Field(default=60, ge=0, le=1440)
    cash_sweep_min_trade_usd: float = Field(default=1000.0, ge=0, le=1_000_000)


class RiskSettingsRead(RiskSettingsUpdate):
    model_config = ConfigDict(from_attributes=True)

    id: int


class LlmSettingsUpdate(BaseModel):
    provider: Literal["openai", "openai_responses", "anthropic"] = "openai"
    base_url: str = Field(min_length=8, max_length=500, pattern=r"^https?://")
    model: str = Field(min_length=1, max_length=120)
    api_key: str = Field(default="", max_length=4000)


class StrategyDraftRequest(BaseModel):
    text: str = Field(min_length=4, max_length=4000)
    current_definition: dict[str, Any] | None = None


class EngineAction(BaseModel):
    reason: str = Field(default="用户操作", max_length=300)
    # Pause cancels only unfilled QuantPilot entries; protections stay active.
    cancel_orders: bool = True


class AccountCancelAction(BaseModel):
    reason: str = Field(default="用户账户级紧急撤单", max_length=300)
    confirm_account_scope: bool = False
    control_context: str = Field(min_length=32, max_length=32, pattern="^[0-9a-f]+$")


class OrderCancelAction(BaseModel):
    reason: str = Field(default="用户手动撤单", max_length=300)
    control_context: str = Field(min_length=32, max_length=32, pattern="^[0-9a-f]+$")


class PositionCloseAction(BaseModel):
    reason: str = Field(default="用户手动平仓", max_length=300)
    control_context: str = Field(min_length=32, max_length=32, pattern="^[0-9a-f]+$")


class ConnectionConfigUpdate(BaseModel):
    # Deliberately avoid Field validators here: Pydantic includes invalid input
    # in validation responses, which must never expose an API secret.
    api_key_id: str = ""
    api_secret_key: str = ""
    data_feed: Literal["iex"] = "iex"


class ConnectionConfigRead(BaseModel):
    configured: bool
    paper: bool = True
    source: Literal["web", "env", "none"]
    api_key_hint: str | None = None
    feed: str = "iex"
    updated_at: datetime | None = None


class BrokerConfigTarget(BaseModel):
    broker: Literal["alpaca", "ibkr"] = "alpaca"
    trading_mode: Literal["paper", "live"] = "paper"
    ibkr_gateway_url: str = "https://127.0.0.1:5000/v1/api"
    ibkr_account_id: str = ""
    ibkr_verify_tls: bool = True
    revision: int = Field(default=0, ge=0)


class MarketDataSourceUpdate(BaseModel):
    source: Literal["alpaca", "ibkr"] = "alpaca"


class BrokerConfigUpdate(BrokerConfigTarget):
    confirmation_text: str = ""
    challenge_token: str = ""


class AuthSetupRequest(BaseModel):
    # Password validation is intentionally performed manually so FastAPI never
    # echoes password values in a validation error response.
    username: str = ""
    password: str = ""


class AuthPasswordChange(BaseModel):
    current_password: str = ""
    new_password: str = ""


class AuthUserRead(BaseModel):
    id: int
    username: str
    role: Literal["admin", "user"]
    is_active: bool
    alpaca_configured: bool = False
    created_at: datetime
    last_login_at: datetime | None = None


class UserCreateRequest(BaseModel):
    username: str = ""
    password: str = ""
    role: Literal["admin", "user"] = "user"


class UserUpdateRequest(BaseModel):
    role: Literal["admin", "user"] | None = None
    is_active: bool | None = None


class UserPasswordResetRequest(BaseModel):
    password: str = ""


class AuthStatusRead(BaseModel):
    setup_required: bool
    authenticated: bool
    user: AuthUserRead | None = None


class OAuthTokenRead(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    scope: Literal["admin", "user"] = "user"


class WatchlistGroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=40)


class WatchlistGroupUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=40)
    position: int | None = Field(default=None, ge=0, le=1000)


class WatchlistItemCreate(BaseModel):
    symbol: str = Field(min_length=1, max_length=16)
    group_id: int

    @field_validator("symbol")
    @classmethod
    def normalize_symbol(cls, value: str) -> str:
        symbol = value.strip().upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", symbol):
            raise ValueError("股票代码格式不正确")
        return symbol


class WatchlistItemUpdate(BaseModel):
    group_id: int | None = None
    position: int | None = Field(default=None, ge=0, le=1000)


class WatchlistUpdate(BaseModel):
    symbols: list[str] = Field(min_length=1, max_length=30)

    @field_validator("symbols")
    @classmethod
    def normalize(cls, value: list[str]) -> list[str]:
        return sorted(set(symbol.strip().upper() for symbol in value if symbol.strip()))


class ResearchStudyCreate(BaseModel):
    strategy_id: str
    train_start: AwareDatetime
    train_end: AwareDatetime
    oos_end: AwareDatetime
    initial_cash: float = Field(default=100_000, gt=0)
    slippage_bps: float = Field(default=5, ge=0, le=1000)
    commission: float = Field(default=0, ge=0)
    benchmark: str = "SPY"
    data_feed: Literal["sip", "iex"] = "sip"

    @model_validator(mode="after")
    def validate_windows(self) -> ResearchStudyCreate:
        if not self.train_start < self.train_end < self.oos_end:
            raise ValueError("需要满足：训练开始 < 训练结束（样本外开始） < 样本外结束")
        self.benchmark = self.benchmark.strip().upper()
        return self


class ResearchTrialRequest(BaseModel):
    mode: Literal["neighbors", "custom"] = "neighbors"
    label: str = Field(default="", max_length=80)
    definition: RuleDefinition | None = None


class ResearchFreezeRequest(BaseModel):
    trial_id: str


AlertChannelType = Literal["slack", "discord", "telegram", "custom"]
AlertSeverityFilter = Literal["critical", "all"]


class AlertChannelCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    channel_type: AlertChannelType = "custom"
    webhook_url: str = Field(min_length=8, max_length=1024)
    bearer_token: str | None = Field(default=None, max_length=512)
    severity_filter: AlertSeverityFilter = "critical"
    enabled: bool = True
    cooldown_seconds: int = Field(default=300, ge=0, le=86400)


class AlertChannelUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    channel_type: AlertChannelType | None = None
    webhook_url: str | None = Field(default=None, min_length=8, max_length=1024)
    bearer_token: str | None = Field(default=None, max_length=512)
    clear_bearer_token: bool = False
    severity_filter: AlertSeverityFilter | None = None
    enabled: bool | None = None
    cooldown_seconds: int | None = Field(default=None, ge=0, le=86400)


class AlertChannelRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    channel_type: str
    url_preview: str
    has_bearer_token: bool
    severity_filter: str
    enabled: bool
    cooldown_seconds: int
    created_at: datetime
    updated_at: datetime


class AlertDeliveryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    channel_id: str | None
    channel_name: str
    channel_type: str
    event_category: str
    severity: str
    symbol: str | None
    message: str
    status: str
    http_status: int | None
    latency_ms: int | None
    attempts: int
    error: str | None
    created_at: datetime


class AlertTestResult(BaseModel):
    ok: bool
    http_status: int | None = None
    latency_ms: int | None = None
    error: str | None = None


class ActiveAlertItem(BaseModel):
    id: str
    severity: str
    category: str
    symbol: str | None = None
    message: str
    created_at: datetime


class ActiveAlertsRead(BaseModel):
    incident_count: int
    items: list[ActiveAlertItem]
