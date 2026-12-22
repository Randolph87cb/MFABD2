# BrownDust II PC 自动化实验

这是一个面向 BrownDust II PC 客户端的最小自动化实验仓库，目前只保留已验证的窗口识别、后台截图、后台点击、启动游戏和进入卡带内场景相关代码。

## 环境

- Windows
- Python 3.10+
- BrownDust II PC 客户端

安装依赖：

```powershell
python -m pip install -r requirements.txt
```

## 每日定时任务

在 Windows PowerShell 中安装或更新计划任务：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\install_daily_task.ps1
```

安装脚本会创建项目内 `.venv`、安装 `requirements.txt`，并注册每天 `08:30` 运行的
`BrownDust2DailyAutomation`。正式日常的单步等待最多 10 分钟，包括网络检查、登录加载、
返回主页和领奖确认。已识别的游戏下载可持续等待，计划任务没有整轮执行时限。

Codex CLI 在每次运行时重新读取系统和用户保存的 PATH，按 PATH 顺序选择默认 CLI，
避免计划任务继承旧环境后继续调用旧版本。更新命令行 CLI 或调整 PATH 后，下次运行即可生效。
默认计划任务不保存具体 CLI 路径；已有任务需重新运行安装脚本以移除旧的固定路径：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\install_daily_task.ps1 -SkipDependencyInstall
```

如需固定某个 CLI，可以显式指定（此时后续运行不再自动选择）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\install_daily_task.ps1 -SkipDependencyInstall -CodexPath "$env:APPDATA\npm\codex.cmd"
```

安装和每次运行时都会检查 CLI 能否启动，并输出实际路径和版本；模型沿用本机 Codex 配置。
监督器为新建和续接的修复／开发线程显式启用完全访问，不再使用 `--approve-for-me`。
游戏操作通过项目本地 Python/Win32 入口完成，无需桌面端控制插件；使用方式与证据规则见
[`docs/cli-game-control.md`](docs/cli-game-control.md)。

公会相关内容按用户要求全部排除：不进入、不检查、不签到、不加入，也不作为后续开发缺口。

### 每日结算迁移（2026-12-04 起）

当前原日常计划暂停，由临时 08:30 开发计划逐项迁移；开发线程不运行整套日常或修改计划任务。
完整盘点、实机与定向测试见 [`2026-12-04迁移验收证据`](docs/daily-settlement-verification-2026-12-04.md)，
首轮经营迁移历史见 [`原始盘点`](docs/daily-settlement-migration.md)。
狩猎场、圣石洞穴走新版免费单项MAX；之后优先把免费抽卡、经营和已得玩法奖励合并到**零费用一键领取**。
各组件共享批次回执，单项保留独立意图；任何日未决输入先只读对账，不回退旧路重领或重打。
用户天赋神药预算为每游戏日不超过300；当前收费30、自动派遣和合并战斗仍关闭，零费用批次已独立核对。
任务、活动、通行证、邮件保留每轮重查，批次后产生的新奖励仍能领取。
赛季开发优先普通战斗及已有资格时的免费快速战斗，资格不足则推进其它获授权项；
不为解锁打未通关关卡、购买体力、刷新、改队伍或增加消耗，魔兽追踪者保留只读复核。
已三星普通5的免费AP快速战斗已接入，禁止通过未通关战斗制造资格。
镜中之战每轮按大厅当前免费酒执行，包括同日续跑。仅免费开关确认后按可用量战斗，回大厅核对至零，不购买、不补充。历史竞技场记录只保留，不参与执行或修复判断。
原日常恢复以完整盘点、闭环、去重、收尾、独立复核和已推送提交的验收凭据为准，由调度核验后处理；开发线程不直接恢复任务。

每轮运行由 `tools\daily_supervisor.py` 监督：

- 登录时检测维护公告，关闭游戏和本轮启动器，等待公告结束时间后一小时再登录并续跑；
  例如公告为 `07:50～11:30`，则在 `12:30` 重试。结束时间无法识别或已过期时，关闭后每小时重试；
  维护等待不占用自动修复次数，等待期间计划任务保持运行，避免并发启动；
- 正常流程结束后关闭精确识别到的游戏进程，以及本轮新建的官方启动器进程；
- 全部可运行阶段完成并成功收尾后，发送标题为“棕尘2每日任务”的 ntfy 通知。
  独立订阅配置保存在本机 `state/ntfy.config.json`，包含 `ntfyUrl`（服务器地址）
  和 `ntfyTopic`（每日任务专用 topic），该文件不提交到 Git。
  发送失败会记录在监督日志中，
  不改变每日任务完成结果，也不触发游戏重跑；
- 不启动识别标注网站；
- 启动时按[截图与日志保留规则](#截图与日志保留规则)检查四组日期日志，默认保留 7 天，受保护的批次可保留更久；
- 当前可运行阶段没有全部完成时，在当前目录创建 Codex 线程，读取日志并参考
  `.external\MFABD2-reference`；修复后使用正常状态机重试未完成阶段，最多修复两轮；
- 独立阶段失败会保留失败记录，确认恢复主页后继续后项；登录失败、维护或无法恢复主页时停止。
  竞技场、任务、活动、通行证、邮件每轮正常运行都会重查。其他已完成的消耗阶段不重放。
  修复线程按 [`docs/automation-repair.md`](docs/automation-repair.md) 使用共同页面特征与区域 OCR，
  按步骤读取全部失败原因，避免为单张截图或每个新赛季添加特殊分支。
- 自动修复前若主仓库已有未提交改动，监督器会停止自动修改，避免覆盖人工工作。
- 每日流程正常完成（包括修复后成功续跑）并成功收尾后，先发送完成通知，再新建一个独立
  Codex 开发线程，对比 `.external\MFABD2-reference`，推进一个缺失模块或部分模块的子功能。
  按 `docs/daily-automation-roadmap.md` 的差距顺序选择，缺少证据或前置条件时评估下一项；
  开发提示词指定使用已实测的本地 CLI 通道补 PC 证据，初始化白屏等待后只读复采，
  不沿用旧线程的桌面插件权限结论停止开发；控制通道通过仍不能代替目标模块验收。
  装备、交易等仍受已有白名单限制。通过必要测试及 PC 闭环验证后，接入真实每日入口，
  提交并推送，让下一游戏日的 `08:30` 计划任务加载新代码；不会因此重跑当天整套日常。
- 增量开发记录保存在本机 `state/daily_improvement.json`，按每天 `08:00` 的游戏日计数。
  同一游戏日最多启动一次，失败或中断也不重复启动；手动 `--force-phase` 不触发开发。
  主仓库有未提交改动或参考仓库不可用时暂停开发，不影响当天日常成功结果。
  开发线程结束只代表该轮结束，模块是否可启用与次日实测结果分别记录在路线图和每日日志；
  证据不足的功能保持关闭，开发失败也不会触发当天日常重跑。

以下命令检查监督器、Codex 和本地参考仓库，不启动游戏。**即使传入 `-Check`，监督器也会先执行过期日志清理**，只读盘点时不要运行。

```powershell
$Task = Get-ScheduledTask -TaskName BrownDust2DailyAutomation
$Check = Start-Process -FilePath $Task.Actions[0].Execute -ArgumentList ($Task.Actions[0].Arguments + " -Check") -NoNewWindow -Wait -PassThru
$Check.ExitCode
```

### 截图与日志保留规则

**现有自动清理。** [监督器](tools/daily_supervisor.py)启动时调用 `prune_old_logs`，只检查 `logs/` 下
`daily`、`daily-check`、`supervisor`、`recovery` 四组中的日期目录。按目录及其内容的最后修改时间计算，
超过 `--retention-days`（默认 7 天）才会尝试整目录删除。当前运行目录、当天监督目录和
`state/**/*.json` 引用的路径会保护相应批次。任一状态文件读取或解析失败时，本轮跳过清理。
`logs/manual/` 不在自动清理范围内，监督器也没有按容量淘汰截图的逻辑。

**新增人工复核规则。** 以下上限用于安排复核，不会改变监督器、计划任务或现有回执。以每批最后写入时间计算保留期。

| 截图范围 | 普通过程截图保留期 | 容量上限 | 复核时机 |
| --- | --- | --- | --- |
| 上述四组自动测试截图 | 默认 7 天，跟随监督器保留参数 | 四组合计 6 GiB | 每轮启动前看余量，收尾时核对新增截图 |
| `logs/manual/`（含 `cli-control/`）及已确认归属的独立手测批次 | 14 天 | 合计 2 GiB | 每次手动测试结束，按独立运行批次复核 |

- 从项目根目录单独运行脚本时，手测批次也可能在 `logs/free_gacha/` 或 `logs/daily_arena/`。先核对实际输出位置和调用来源，已计入自动测试的批次不重复统计。固定覆盖的探针截图（如 `printwindow_probe.png`）、自定义外部路径和归属不明的文件不纳入批量清理。
- 新增截图优先记录关键状态变化、操作前后、结算确认和失败现场。连续相同画面仅在不影响识别回放和验收时减少重复采集。
- 人工复核先排除在用批次、状态与回执引用、未决操作、未结案失败、迁移验收、人工标注和唯一复现样本。保留原路径及关联记录，禁止为释放空间改写状态或重放操作。新增保护项需在下次监督器启动前核对，现有程序不会自动识别所有例外。
- 每次复核列出已过期、无引用的普通截图及预计可释放量，按当次授权处理。超限时优先复核最旧批次，仍超限则报告受保护的占用，不缩短保留期或整组清空日志。跳过联接、符号链接和共享硬链接，状态不可读或关联不明时暂停清理。

### 完成通知配置与订阅

新机器需要先创建 `state/ntfy.config.json`，填入自己的服务器地址和每日任务专用 topic：

```json
{
  "ntfyUrl": "https://ntfy.example.com",
  "ntfyTopic": "browndust2-daily-example"
}
```

上面的值仅为示例，应替换为实际配置。该配置独立于 Codex 线程通知，保留在本机。

在手机 ntfy 首页点“＋”添加订阅，选择自定义服务器：服务器填写 `ntfyUrl`，
仅包含服务器地址；主题（topic）单独填写 `ntfyTopic`。显示名称可设为“棕尘2每日任务”。
保存订阅后，每日流程正常完成且游戏收尾成功时会发送通知。

## 已实现

打开游戏：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\open_game.ps1
```

该入口仅打开游戏，不执行日常；也可直接调用现有 Python 入口：

```powershell
python tools\open_game.py --timeout 90
```

验证后台截图：

```powershell
python tools\probe_printwindow.py
```

后台点击客户区坐标：

```powershell
python tools\win32_windowpos_click.py --x 950 --y 505
```

从标题页点击 `TOUCH TO START`，并确认进入上一次保存的卡带内 Field/地图场景：

```powershell
python tools\enter_game.py --timeout 90
```

静音游戏：

```powershell
python tools\mute_browndust.py
```

取消静音：

```powershell
python tools\mute_browndust.py --unmute
```

## 文档

- `docs/open-game.md`：打开游戏的成功流程和失败点。
- `docs/enter-game.md`：识别标题页、点击进入、识别 `pack_field` 的记录。
- `docs/game-context.md`：BrownDust II 概念与自动化词表。

## 当前限制

- `win32_windowpos_click.py` 会短暂移动游戏窗口到鼠标下方再恢复，这是从 MaaFramework `PostMessageWithWindowPos` 思路抽出的最小可用单元。
- 目前还没有实现真正的主页、Pack Collection、日常任务路径识别。
