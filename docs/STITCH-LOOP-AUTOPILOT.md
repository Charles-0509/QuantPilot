# Stitch Loop 全自动维护闭环（Autopilot）

本文档说明 QuantPilot 的**混合全自动 Stitch Loop 闭环**如何工作以及如何在本地电脑（受支持地区）一键启动。

## 架构概览

`@google/stitch` 官方 CLI 开放了 `workspaces`、`loops`（`goals`）、`insights` 与 `solutions`（`assessments`）的全部读写与生成能力，但屏蔽了 `tasks` 端点。因此整条全自动闭环严格基于官方 CLI 接口，支持两种模式：

### 模式 1（默认，`--mode sync-issues`）：Stitch 出方案 + 云端 Antigravity 批量实现与合并
```text
[本地机器 · 受支持地区]                            [Antigravity 云端定时任务 · 7x24]
scripts/stitch-loop-feeder.py                     每 30 分钟自动巡检
  │                                                 │
  ├─ 1. 检查无 open Stitch PR 且当前无待办批次        ├─ 1. 若有 open Stitch PR：批量审校/解冲突/验证合并
  ├─ 2. 选 6 个高优先级不冲突 solutions（每 insight≤1）├─ 2. 若 Batch Status 为 ready_for_implementation：
  ├─ 3. 拉取完整 specMarkdown 同步到协调 Issue        │    逐项审校方案合理性与安全边界，通盘批量实现代码
  └─ 4. 队列耗尽时自动生成方案 / 刷新 insights        ├─ 3. 跑完 AGENTS.md 全量检查 100% 通过后推 main
                                                    └─ 4. 重置协调 Issue 为 idle 并留总结，触发下一批
```

### 模式 2（`--mode autonomous-loops`）：Loop 原生 `SUBMIT_ASSETS` + 云端批量审校合并
将活跃 Loop 的 `autonomyLevel` 设为官方 `SUBMIT_ASSETS`，由 Stitch Loop 自行把方案提交为 GitHub PR，云端 Antigravity 定时任务在 PR 批次静默 15 分钟后统一深度审校、解冲突、跑完 `AGENTS.md` 校验并合并到 `main`。

> **安全边界**：云端定时任务只合入 `main`，绝不自动打 `vX.Y.Z` 发布标签；Paper 服务器的 `scripts/quantpilot-cd.py` 仅部署稳定 Release 标签，上线节奏仍完全由你掌控。

---

## 本地机器启动步骤

确保本地已安装 Node.js 20+、Python 3.12+ 且 `gh auth status` 已登录：

```bash
cd /你的/QuantPilot路径
git pull

# 1. 安装并开启 Loop（已执行过可跳过）
npm install -g @google/stitch
stitch enable loop
stitch login
stitch config set workspace <你的-workspace-id>

# 2. 先用 --dry-run 验证（不写入任何变更）
python3 scripts/stitch-loop-feeder.py --batch-size 6 --dry-run

# 3. 正式启动后台循环（每 5 分钟巡检一次，每批同步 6 个方案）
python3 scripts/stitch-loop-feeder.py --batch-size 6 --daemon --interval 300
```

如果想尝试 Stitch 原生自动提 PR 模式，只需改为：

```bash
python3 scripts/stitch-loop-feeder.py --mode autonomous-loops --dry-run
```

### 使用 crontab / macOS `launchd` 常驻

**crontab**：
```cron
*/10 * * * * cd /path/to/QuantPilot && /usr/bin/env python3 scripts/stitch-loop-feeder.py --batch-size 6 >> "$HOME/.local/state/quantpilot-stitch-feeder/feeder.log" 2>&1
```

**macOS `launchd`**（保存至 `~/Library/LaunchAgents/com.quantpilot.stitch-feeder.plist` 后执行 `launchctl load -w`）：
```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.quantpilot.stitch-feeder</string>
  <key>WorkingDirectory</key>
  <string>/path/to/QuantPilot</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/env</string>
    <string>python3</string>
    <string>scripts/stitch-loop-feeder.py</string>
    <string>--batch-size</string>
    <string>6</string>
  </array>
  <key>StartInterval</key>
  <integer>300</integer>
  <key>StandardOutPath</key>
  <string>/tmp/quantpilot-stitch-feeder.log</string>
  <key>StandardErrorPath</key>
  <string>/tmp/quantpilot-stitch-feeder.err</string>
</dict>
</plist>
```

---

## 参数说明

- `--mode sync-issues|autonomous-loops`：默认 `sync-issues`。
- `--batch-size 6`：每批最大方案数（默认 `6`，范围 `1-20`）。
- `--insight-cooldown-hours 6`：方案消耗完后，自动刷新 Loop insights 的冷却小时数。
- `--no-generate-insights`：仅消化现有 insights/solutions，不自动触发新一轮扫描。
- 本地状态和互斥锁保存在 `~/.local/state/quantpilot-stitch-feeder/`，不污染 Git 工作区。
