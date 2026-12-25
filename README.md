# QuantPilot — Alpaca / IBKR 量化交易平台

QuantPilot 是一个完全本地运行的美股/ETF量化交易程序。它提供中文 Web UI、条件卡片规则编辑器、历史回测、用户级风险控制和 Alpaca Paper / IBKR 自动执行。

> 默认模拟环境。Alpaca 始终为 Paper；IBKR 默认 Paper。启用 IBKR 真实账户必须阅读风险声明并准确输入“我同意并确认”，后端强制验证一次性、用户和账户配置绑定的确认。切回模拟账户或其他券商后需重新确认。
> IBKR 使用 Client Portal Gateway，需人工登录/双重认证；[安装与接入说明](docs/IBKR.md)。当前无已登录网关，真实账户连接与 IBKR Paper 成交尚未实联验证。

## 功能

- 深色未来科技风格中文控制台。
- 5分钟、15分钟、30分钟、1小时和日线策略。
- 递归 AND/OR/NOT 条件树与 JSON 版本管理。
- SMA、EMA、RSI、MACD、布林带、ATR、ROC、最高/最低价、成交量均线和偏离率。
- SMA趋势、RSI均值回归、布林带、MACD、Donchian、量价突破和定投模板。
- GOOGL 专用研究模板：日线趋势突破、15分钟趋势回调、15分钟量价突破与日线布林带回归；默认禁用，需复制、回测后再启用。
- 下一根K线成交的事件式回测，支持滑点、限价、止损止盈和保守的同K线成交顺序。
- 回测时可覆盖策略股票池，快速测试 GOOGL、AAPL、NVDA 等不同标的，并与 SPY、QQQ、IWM、DIA、VTI 等常用ETF比较。
- 回测任务后台异步运行，历史列表只加载摘要；高频净值曲线自动保留极值并降采样，减少页面卡顿。
- Alpaca IEX / Paper 与 IBKR Gateway 双券商账户、行情、持仓和订单同步；每位用户选择一个当前券商。
- IBKR 第一版支持 USD 美股/ETF、市价/限价与 Bracket，订单以 REST 轮询同步；移动止损、现金归集暂不支持。
- Alpaca 读取请求具备明确超时、指数退避重试、交易/行情独立断路器与自动半开恢复；短时网络故障不再要求手动重启引擎。
- 连接状态区分未配置、待探测、已连接、降级和断路保护；上游不可用时暂停新订单，并把无法确认的数据标为“未知”而不是误报为零余额、空仓或休市。
- 订单提交使用确定性的 `client_order_id` 对账；响应丢失时先恢复远端订单，不盲目重复提交。
- 单股票仓位、总暴露、最大持仓数、单日亏损和日内回撤熔断。
- SQLite 持久化、Alembic 基线迁移、信号幂等和订单对账。
- 管理员创建用户；每个用户独立拥有 Alpaca Paper 凭据、策略、回测、风控、观察列表、日志与交易引擎。
- 全部界面时间与行情图表固定使用 UTC+8（Asia/Shanghai），不受浏览器所在时区影响。
- 策略只管理自己成交形成的仓位；手动持仓和其他策略持仓不会被策略离场信号整仓关闭。
- 持续核对 Alpaca 实际持仓、开放卖单与本地策略归属；检测到手工卖出、卖单超量、实际持仓不足或空头时，立即暂停引擎并进入持久化执行安全隔离。
- 风控同时计算已成交持仓、未成交买单和本次拟下单金额，并在拒绝日志中显示全局/策略两层限制。

## 一键部署（Debian/Ubuntu）

从 GitHub Releases 下载指定版本的安装脚本与 `SHA256SUMS`，先通过 `sha256sum -c` 校验完整性再以 `sudo` 执行（默认获取最新稳定版，也可将 `VERSION` 改为指定标签如 `v1.7.1`）：

```bash
VERSION="$(curl -fsSL https://api.github.com/repos/Charles-0509/QuantPilot/releases/latest | sed -nE 's/.*"tag_name"[[:space:]]*:[[:space:]]*"(v[0-9]+\.[0-9]+\.[0-9]+)".*/\1/p' | head -n 1)"
curl -fsSLO "https://github.com/Charles-0509/QuantPilot/releases/download/${VERSION}/install.sh"
curl -fsSLO "https://github.com/Charles-0509/QuantPilot/releases/download/${VERSION}/SHA256SUMS"
sha256sum -c --ignore-missing SHA256SUMS
sudo QUANTPILOT_INSTALL_REF="${VERSION}" bash install.sh
```

安装器会自动安装或检查 Docker，询问安装目录（默认 `/opt/quantpilot`）和访问端口（默认 `10000`），校验 `quan` 的 SHA-256 哈希并在 `docker-compose.yml` 中固定对应版本号的 AMD64/ARM64 镜像。完成后通过 `http://服务器IP:端口` 打开首次初始化页面并创建管理员。已有安装可使用同一脚本修复，或在二次确认后删除。

安装后可使用：

```bash
quan update
quan upgrade
quan status
quan logs
quan restart
quan start
quan stop
```

`quan update` 只比较运行版本与 GitHub 最新稳定标签；有更新时提示运行 `quan upgrade`，不会主动拉取镜像。

## 从仓库启动

1. 首次使用时复制环境文件（不需要在其中填写密钥）：

```bash
cp .env.example .env
```

2. 启动：

```bash
docker compose pull
docker compose up -d
```

3. 打开 [http://localhost:10000](http://localhost:10000)。首次启动先创建初始管理员；管理员可在“用户管理”创建其他账户。每位用户登录后，在 Alpaca Dashboard 切换到 **Paper Account**，进入“设置”填写自己的 API Key 与 Secret。网页配置会以密文保存到本机 SQLite 数据库；解密密钥仅保存在同一台机器的 `data/.credentials.key`，请保护 Docker 的 `data/` 目录。

4. `.env` 仅作为原始管理员 `id=1` 的兼容后备配置；其他用户必须在网页中填写自己的凭据：

```env
APCA_API_KEY_ID=你的模拟盘Key
APCA_API_SECRET_KEY=你的模拟盘Secret
ALPACA_DATA_FEED=iex
```

Docker 默认将 `10000` 端口发布到 `0.0.0.0`，可通过 `HTTP + IP` 直接访问，也可由 Nginx/Caddy 提供 `HTTPS + 域名/IP`。默认 `QUANTPILOT_COOKIE_SECURE=false` 兼容两种入口；公网 HTTP 会明文传输密码和会话，不应在不可信网络使用。仅允许 HTTPS 访问时可设置 `QUANTPILOT_COOKIE_SECURE=true`。网页只会在该用户没有策略归属持仓、未结 QuantPilot 订单、待对账订单意图和活动执行隔离时允许更换券商、账户或 Alpaca 凭据；更新成功后引擎进入安全暂停状态，需在“自动交易”页面确认后重新启动。管理员网页配置优先于 `.env`；普通用户没有共享的 `.env` 后备凭据。

当前 IBKR 功能需使用本源码构建或经过验证的本地部署镜像；尚未发布对应公共版本。旧版本也可以直接拉取 AMD64/ARM64 公共镜像：`ghcr.io/charles-0509/quantpilot:1.5.0` 或 `ghcr.io/charles-0509/quantpilot:latest`。

已有部署在线升级（Alembic 会自动保留数据并把原有记录归到管理员）：

```bash
quan update
quan upgrade
```

`quan upgrade` 会将 `docker-compose.yml` 与 `/etc/quantpilot/quan.conf` 切换到目标稳定版本标签、拉取镜像并等待 `/api/health` 验证；若健康检查超时会自动回滚到升级前的固定版本镜像。健康检查通过后，`quan` 会从 GitHub Releases 下载并校验 `SHA256SUMS` 再更新自身，最后才清理旧的 QuantPilot 镜像；不会删除数据库、用户配置、策略或交易记录。升级到 1.5.0 时 Alembic 自动迁移到 `0006_execution_incidents`。Alpaca 短时 TLS 断流、连接超时、HTTP 429 与 5xx 会自动重试，连续失败时进入断路保护并在冷却后自动恢复。

## Alpaca 连接状态

- `未配置（unconfigured）`：当前用户尚未填写 Alpaca Paper API Key 与 Secret。
- `待探测（unknown）`：凭据已配置，但本次进程尚未完成一次成功或失败的 Alpaca 请求。
- `已连接（connected）`：最近的交易与行情链路正常，引擎可以接受新订单。
- `降级（degraded）`：出现可恢复的连接错误；系统自动重试并安全跳过无法取得完整快照的策略轮次。
- `断路保护（circuit_open）`：连续失败达到阈值后暂时停止访问故障通道，默认30秒后自动半开探测；成功后无需人工重启即可恢复。

“交易引擎已开启”表示用户希望自动交易持续运行；只有运行状态同时显示“可接受新订单”时才会创建订单。上游故障期间，应用自身 `/api/health` 仍保持正常，避免 Docker 因第三方网络波动反复重启。可选的超时、重试、断路器和缓存环境变量见 [部署说明](docs/DEPLOYMENT.md#alpaca-连接可靠性参数)。

发现持仓与订单冲突时，QuantPilot 会阻止新增风险，重读券商订单、成交和持仓，并在支持时独立查询单标的数量。真实违规需要人工确认后恢复。只有临时核对引发的暂停才有资格自动恢复。单次漏读、等待超时或多条策略共同持仓都不能作为清空归属的依据。

在“自动交易”和“风险中心”查看持仓保护、最近对账与处置记录。价格已越过原保护区间时，系统保留证据并提示人工核查。升级不会自动补录历史现金管理订单，也不保证无保护的历史仓位已获保护。详见[执行规则](docs/RULES.md)和[升级与监控核对](docs/DEPLOYMENT.md#171-升级与监控核对)。

## 推荐使用顺序

1. 从策略库复制模板。
2. 在规则编辑器中修改股票池、条件、仓位与风控。
3. 在回测实验室使用至少一个完整市场阶段验证。
4. 在策略库启用策略。
5. 在自动交易页启动引擎。
6. 观察一段时间模拟盘行为，再决定是否继续改进规则。

## 开发与测试

首次克隆仓库后建议安装 pre-commit 钩子，提交前自动执行 YAML/文件格式检查、Ruff、ShellCheck、`bash -n` 与前端类型检查：

```bash
pip install pre-commit
pre-commit install
# 如需手动全量运行
pre-commit run --all-files
```

前端：

```bash
cd frontend
npm install
npm test -- --run
npm run build
```

后端（Python 3.12 + [uv](https://docs.astral.sh/uv/)；生产 Docker 镜像仅包含运行时依赖，不预装 `pytest` 与 `ruff`）：

```bash
# 按 uv.lock 安装运行时与开发依赖
uv sync --frozen

# 代码检查（与 CI 一致）
PYTHONPATH=backend uv run ruff check backend/app --select E9,F63,F7,F82,F401,F841

# 运行后端测试（与 CI 一致）
PYTHONPATH=backend uv run python -m pytest backend/tests -n auto --dist worksteal -q -p no:cacheprovider

# 修改 pyproject.toml 依赖后更新 uv.lock
uv lock
```

部署与管理脚本语法及 ShellCheck 检查：

```bash
bash -n scripts/install.sh
bash -n scripts/quan
shellcheck scripts/install.sh scripts/quan
```

登录后的 API 文档位于 [http://localhost:10000/docs](http://localhost:10000/docs)。FRP、Nginx 与 HTTPS 配置参见 [部署说明](docs/DEPLOYMENT.md)。

## 数据与模拟限制

- 免费 IEX 并不代表全美交易所 SIP 全市场成交量。
- 免费实时订阅最多使用30个股票代码；应用在启用策略时会检查。
- Alpaca Paper 不完整模拟市场冲击、订单排队、真实延迟滑点、费用和分红。
- 本程序不是投资建议，历史回测和模拟盘收益不代表未来表现。

详细资料参见 [架构说明](docs/ARCHITECTURE.md) 与 [规则格式](docs/RULES.md)。
