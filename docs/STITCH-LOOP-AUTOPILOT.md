# Stitch Loop 全自动维护闭环（Autopilot）

本文档说明 QuantPilot 的**混合全自动 Stitch Loop 闭环**如何工作以及如何在本地电脑（受支持地区）一键启动。

## 架构概览

整条流水线分为两部分，通过 GitHub PR 与单个状态协调 Issue（`[Stitch Autopilot] Batch Status`）解耦协作：

```text
[本地机器 · 受支持地区]                          [Antigravity 云端定时任务 · 7x24]
scripts/stitch-loop-feeder.py                   每 30 分钟自动巡检
  │                                               │
  ├─ 1. 检查无未合并 Stitch PR 且无活跃 Task         ├─ 1. 检查是否有 open Stitch PR
  ├─ 2. 按优先级选 6 个不冲突方案（每 insight 最多 1）  ├─ 2. 核对批次状态为 ready_for_review
  ├─ 3. 批量 POST .../tasks 启动写代码出 PR          ├─ 3. 逐个深度审校代码与交易安全边界
  ├─ 4. 追踪至全部任务终态 → 标为 ready_for_review    ├─ 4. 集成去冲突 + 修小问题 + 关闭不合格 PR
  └─ 5. 队列为空时自动生成方案 / 刷新 insights        ├─ 5. 跑 AGENTS.md 全量校验通过后推 main
                                                  └─ 6. 标为 idle，自动触发下一批循环
```

> **安全边界**：云端定时任务只合入 `main`，绝不自动打 `vX.Y.Z` 发布标签；Paper 服务器的 `scripts/quantpilot-cd.py` 仅部署稳定 Release 标签，因此生产/模拟盘上线节奏仍完全由你掌控。

---

## 本地机器一次性初始化

确保本地已安装 Node.js 20+、Python 3.12+ 与已登录的 GitHub CLI（`gh auth status`）：

```bash
# 1. 拉取仓库最新代码
git pull

# 2. 安装官方 Stitch CLI 并启用 Loop 工作区能力
npm install -g @google/stitch
stitch enable loop

# 3. 本地浏览器完成一次 Google OAuth 登录（刷新令牌会自动续期）
stitch login

# 4. 查找 QuantPilot 的 Workspace ID 并绑定到当前仓库（.stitch.json）
stitch find workspaces --fields id,displayName,repositories --limit 10 --json
stitch config set workspace <你的-workspace-id>

# 5. 先用 --dry-run 试跑一次，确认能正常读取待启动方案且不会写入任何变更
python3 scripts/stitch-loop-feeder.py --batch-size 6 --dry-run
```

> 建议把 `.stitch.json` 保留为本地配置，不要提交到 Git 仓库。

---

## 启动本地自动投喂（任选其一）

### 方式 A：前台 / tmux 守护运行（最简单，macOS / Linux 通用）

```bash
# 每 5 分钟巡检一次，每批启动 6 个方案
python3 scripts/stitch-loop-feeder.py --batch-size 6 --daemon --interval 300
```

### 方式 B：crontab 定时触发（macOS / Linux）

执行 `crontab -e`，加入以下一行（把路径替换为你本机仓库路径）：

```cron
*/10 * * * * cd /path/to/QuantPilot && /usr/bin/env python3 scripts/stitch-loop-feeder.py --batch-size 6 >> "$HOME/.local/state/quantpilot-stitch-feeder/feeder.log" 2>&1
```

### 方式 C：macOS `launchd` 后台常驻

保存为 `~/Library/LaunchAgents/com.quantpilot.stitch-feeder.plist`（替换路径后执行 `launchctl load -w ~/Library/LaunchAgents/com.quantpilot.stitch-feeder.plist`）：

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

## 常用参数与排障

- `--batch-size 6`：每批最大启动方案数（默认 `6`，支持 `1-20`）。
- `--max-batch-wait-minutes 90`：若某批有任务卡住超过 90 分钟，自动放行已产出的 PR 进入审校合并，避免整条流水线死等。
- `--insight-cooldown-hours 6`：方案消耗完后，触发新一轮 `insights/generate` 的最小冷却间隔。
- `--no-generate-insights`：仅消费现有 insights/solutions，不自动触发新一轮扫描。
- 本地状态与互斥锁保存在 `~/.local/state/quantpilot-stitch-feeder/`（`state.json` 和 `feeder.lock`），不污染 Git 工作区。
- 若需暂停自动闭环：停止本地定时任务即可；云端定时任务可在 Antigravity 中暂停或删除。
