# 打开游戏记录

## 当前启动入口

在项目根目录运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\open_game.ps1
```

也可使用 `-Timeout 120` 调整启动器无进度等待时间。该入口使用项目 `.venv`，调用
`tools/open_game.py`：已有游戏窗口时直接复用，否则通过官方启动器和当前协议
`browndust2:games/10000002?usn=0` 打开游戏并等待窗口。日志进度可延长无进度等待，
普通等待累计最多 10 分钟，只有明确识别到游戏下载时可持续等待。
超时或磁盘空间不足时返回失败，不直接运行游戏主程序。

若本次启动器日志最后停在 `Launcher update requires administrator privileges.
Requesting elevation...`，脚本仍保留完整的无进度等待时间，让正常更新有机会完成；
权限请求结束此前的下载等待。只检查本轮新增记录，若启动器切换日志文件，以最新文件为准。
超过时限仍无窗口且末尾仍为权限请求时，返回 `LauncherUpdateRequired`（`PermissionError` 子类）
和官方日志路径，不再重复启动。

首次进入和断点重新登录遇到上述阻塞时，日常摘要保留 `result=failed` 并标记
`launcher_update_required=true`。监督器在本轮收尾成功且核实本次失败摘要后记录
`repair_deferred_launcher_update`，以失败退出，不再发起代码修复或重复拉起游戏。
普通权限错误、旧摘要和凭据核账均不触发此分支。
请在交互桌面完成官方启动器更新和必要的管理员确认，再由监督器正常续跑。
无需清除每日状态或强制阶段。修复线程不启动游戏、操作提权弹窗或更改计划任务权限。

此脚本只打开游戏，不点击标题页、不执行每日任务、不修改每日完成状态。
下文 `10000001` 的路径及句柄为历史验证记录，不作为当前启动配置。

### 如何核对修复后的续跑

监督器每次续跑都会新建日常子进程，但监督器自身沿用启动时加载的代码。
如果修复期间更新了监督器，当前子进程可以写出新标记，旧监督器仍可能继续请求修复。
核对时先看本次日常摘要的 `launcher_update_required`，再看同一监督器
`events.jsonl` 中对应的 `attempt_result` 和紧随其后的事件。
只有新监督器在收尾成功后记录 `repair_deferred_launcher_update` 并停止重试，
才能确认暂停逻辑实际生效。这个事件表示更新仍需人工处理，日常仍然失败。

## 成功标准

- 能启动 `BrownDust II.exe` 进程。
- 能找到主窗口标题 `BrownDust II`。
- 主窗口类名为 `UnityWndClass`。
- 能通过 `tools/probe_printwindow.py` 抓到游戏画面。

## 成功流程

使用 Neowiz 启动器并带协议参数启动：

```powershell
Start-Process -FilePath 'C:\ProgramData\Neowiz\Browndust2Starter\Browndust2Starter.exe' -ArgumentList 'browndust2:games/10000001?usn=0' -WorkingDirectory 'C:\ProgramData\Neowiz\Browndust2Starter'
```

本次验证结果：

- 启动后出现游戏进程：`BrownDust II.exe`
- 进程路径：`D:\Neowiz\Browndust2\Browndust2_10000001\BrownDust II.exe`
- 窗口标题：`BrownDust II`
- 窗口类名：`UnityWndClass`
- 本次窗口句柄：`0x911E8`
- 客户端画面截图验证：`python tools\probe_printwindow.py` 返回 `printwindow_ok=True`

## 失败点

### 直接启动主程序失败

命令：

```powershell
Start-Process -FilePath 'D:\Neowiz\Browndust2\Browndust2_10000001\BrownDust II.exe' -WorkingDirectory 'D:\Neowiz\Browndust2\Browndust2_10000001' -WindowStyle Hidden
```

现象：

- `BrownDust II.exe` 进程出现。
- `UnityCrashHandler64.exe` 子进程出现。
- 轮询约 45 秒后，`MainWindowHandle` 仍为 `0x0`。
- 没有可用的游戏窗口标题。

判断：

- 直接启动主程序不是可靠入口。
- 后续打开游戏应使用启动器协议参数。

### 不带参数启动器不可靠

命令：

```powershell
Start-Process -FilePath 'C:\ProgramData\Neowiz\Browndust2Starter\Browndust2Starter.exe' -WorkingDirectory 'C:\ProgramData\Neowiz\Browndust2Starter'
```

现象：

- 只看到 `Browndust2Starter` 进程，窗口句柄为 `0x0`。
- 没有快速产生可用的 `BrownDust II` 游戏窗口。

判断：

- 不带 `browndust2:games/10000001?usn=0` 参数不适合作为自动化入口。

## 下一步可复用逻辑

后续脚本打开游戏时，应：

1. 先检查是否已有 `BrownDust II` / `UnityWndClass` 窗口。
2. 如果没有，则用启动器协议参数启动。
3. 轮询等待窗口标题和类名。
4. 使用 `tools/probe_printwindow.py` 或等价截图函数确认画面可抓取。

已实现最小复用脚本：

```powershell
python tools\open_game.py --timeout 90
```

当前已验证：游戏已打开时，该脚本能直接识别现有窗口并输出 `game_window=0x911E8 title=BrownDust II class=UnityWndClass`，不会重复启动。
