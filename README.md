# Agent Tracker

Agent Tracker 是一个本地 AI Agent 会话面板。它读取受支持的客户端会话，按工作目录汇总项目、最近活动和 Agent 切换时间线。

## 项目背景

因为作者平时到处薅各家 AI 工具的羊毛，同一个项目常常会有多个 Agent 轮流参与；时间一长，根本记不清某个项目最后是在哪个客户端里运行的、上次推进到了哪一步。于是顺手用 AI 做了这个小工具——目前内置适配的 Agent 都是作者本人日常在用的客户端，后续也可以按需扩展。

另外，作者还维护了一个多 Agent 协作流项目，感兴趣的话也可以看看：[Co-Agents](https://github.com/Yig524/Co-Agents)。

## 界面预览

> 以下截图均基于虚构演示数据生成，不含任何真实目录或个人会话记录。

![主面板概览](docs/screenshot-dashboard.png)

![项目时间线与多 Agent 切换追踪](docs/screenshot-timeline.png)

## 快速启动

需要 Python 3.12 或更高版本，无需安装第三方 Python 包。DeepSeek Harness 需要 Python 3.14 或更高版本。

**Windows**

```powershell
py -3 app.py
```

如果已将 Python 加入 PATH，也可运行 `python app.py` 或双击 `start.bat`。运行 `create_shortcut.ps1` 可创建桌面快捷方式。

**macOS / Linux**

```sh
python3 app.py
```

应用默认在 `http://127.0.0.1:18923` 打开面板，并在后台扫描一次。启动后可用网页上的「刷新数据」重新采集。关闭页面后，服务通常会在约两分钟内退出。

### 常用参数

使用对应平台的 Python 命令运行 `app.py`，并在命令末尾追加参数。

| 参数 | 用途 |
| --- | --- |
| `--scan-only` | 扫描一次并在终端输出 JSON，然后退出 |
| `--scan-only --force-scan` | 忽略增量缓存，全量重扫 |
| `--db ./data/another.sqlite` | 使用指定的索引文件 |
| `--port 18924` | 指定本地 HTTP 端口 |
| `--no-browser --no-auto-exit` | 禁止自动打开浏览器，保持服务运行 |

## 数据源

采集器按下表查找本地文件。客户端的安装方式或版本可能改变文件位置或存储结构。缺少数据源时，面板会显示该采集器的状态，其余采集器仍可运行。

| Agent | 默认目录 | 自定义目录的环境变量 |
| --- | --- | --- |
| Codex | `~/.codex` | `CODEX_HOME` |
| Antigravity | `~/.gemini/antigravity` | `ANTIGRAVITY_HOME` |
| ZCode | `~/.zcode` | `ZCODE_HOME` |
| WorkBuddy | `~/.workbuddy` | `WORKBUDDY_HOME` |
| DeepSeek Harness | `~/.dsh` | `DSH_HOME` |

在启动应用前设置环境变量，值应指向包含对应数据库或 `sessions` 目录的客户端数据根目录。例如，PowerShell 使用 `$env:DSH_HOME = "C:\path\to\dsh-home"`，macOS / Linux 使用 `export DSH_HOME="$HOME/path/to/dsh-home"`。

采集器位于 `collectors/`。新采集器继承 `BaseCollector`，随后在 `scanner.py` 的 `get_collectors()` 中注册。

## 本地数据

- 采集器以只读方式访问客户端数据。项目自己的索引默认写入 `data/index.sqlite`，其中可能包含会话标题、从首条提示词生成的摘要标题、工作目录、会话标识和时间。已索引的会话在源端清理后仍可能保留在索引里。
- 面板本身不需要账号，HTTP 接口没有登录验证。请保持默认的回环地址，仅在本机使用。
- 分享代码、错误日志或截图前，请确认其中没有个人会话、真实目录或账号信息。仓库默认忽略运行时数据目录、SQLite 文件及其附属文件、日志、会话导出和本地环境配置。
