# 小猫 / xiaomao-agent

小猫是一个跑在你自己 Mac 上的**个人项目进度秘书**。

它每天晚上告诉你三件事：今天哪些项目有进展，每项改动的代码现在在哪，明天从哪继续。它读取你登记的个人仓库。如果你还配置了个人目录，它也会扫描其中 `origin` 远端地址匹配指定个人 GitHub 账号的仓库。它只读不写，不替你写代码，也不派活。

## English overview

Xiaomao helps developers pick up where they left off across personal projects on a Mac. Its evening report shows what changed and what to do next. It reads projects without modifying them and shows which changes are uncommitted, committed only on the Mac, pushed to a branch, or merged into the default branch. It checks the remote branches last recorded on the Mac to tell whether a commit was pushed or merged.

The command below generates a sample report in Chinese from three fictional projects and scripted AI replies. The demo checks that the same commit is counted only once across project copies. A separate test simulates a model error and checks that Xiaomao still calls the notifier once. The demo involves no real users and does not measure model accuracy.

I set the requirements, defined what the tests had to show, and directed two AI coding tools, Claude Code and Codex, to implement the changes.

## 离线看一份样例晚报

克隆后，在仓库根目录用 Git 和 Python 3.11 或更高版本运行下面这条命令。它用测试里的虚构仓库和模拟回答生成晚报和依据，并在终端显示两份文件。无需安装小猫或 Ollama。

```bash
XIAOMAO_DEMO="$(mktemp -d)" &&
  TZ=Asia/Taipei GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
    python3 -m tests.feature_scenario --output "$XIAOMAO_DEMO" > "$XIAOMAO_DEMO/scenario-output.json" &&
  printf '晚报正文\n' &&
  cat "$XIAOMAO_DEMO/sample-body.txt" &&
  printf '\n晚报依据\n' &&
  cat "$XIAOMAO_DEMO/sample-detail.txt"
```

## 每天你会收到什么

每晚 21:30 结束当天的统计，大约 21:45 前送达一份晚报，同时弹一条系统通知。下面两行来自另一份用虚构项目生成的晚报，省略了状态图标。见[晚报测试](tests/test_plain_report.py)。

```
  · 提交说明写着「数据来源可配置」  已推送
  · 提交说明写着「筛选可一键清除」  已合并
```

每条改动后面的标记表示代码现在在哪：

| 标记 | 意思 |
| --- | --- |
| 🟡 未提交 | 改了，还没 commit |
| 🟠 仅本机 | commit 了，还没推到 GitHub |
| 🔵 已推送 | 推到 GitHub 了，还没合进主分支 |
| 🟢 已合并 | 已经在 GitHub 的主分支里 |

没有远端仓库的项目只会出现前两种，项目名后面标「（无远端）」。小猫按本机上次同步到的远端分支记录判断是否已推送或已合并。单条提交换了编号，只要改动内容匹配，仍可认作已合并。多条提交合成一条时，原提交可能仍显示「已推送」。

## 你会用到的几样东西

表里的 `xiaomao` 是安装后的命令。还没安装可以[直接用源码试用](#先在临时目录试一下)。

| 东西 | 在哪 | 做什么 |
| --- | --- | --- |
| 晚报 | 通知，或生成晚报后运行 `xiaomao latest daily --print` | 上面那样的白话总结，最多展开 3 个项目，每个最多 3 条。其余有进展的项目各列一行 |
| 依据 | 菜单「查看日报依据」，或生成晚报后运行 `xiaomao latest daily --details --print` | 列出提交状态、判断理由和采集问题。内容过长时，文件末尾会提示已达到展示上限，原始记录仍保留 |
| 菜单栏 | 屏幕右上角的小猫图标（SwiftBar 插件） | 今天的摘要、明天先做什么、很久没提交的项目，每分钟刷新 |
| 问小猫 | 菜单「问小猫…」，或 `xiaomao ask "问题"` | 用本机模型回答关于最近几天项目的问题，见下一节 |

### 问小猫

问小猫用的是本机的 Ollama 模型，默认 `qwen3.6:35b`，不连云端。它只看三类资料：

1. 最近几天的晚报记录（默认 7 天，最多 14 天）；
2. 各项目说明里「这个项目是做什么的」那一句；
3. 文档库里最新的几份交接（要在配置里指定文档库位置）。

它不扫描仓库，也不读源代码。回答分三种：

- **项目回答**：模型按项目资料给出具体答案时，必须列出出处。小猫会核对出处是否在本次提供的晚报、项目说明或交接里，回答里的数字和结论仍可能有错。普通提问如果被模型当成常识，也可能显示没有出处的回答。
- **常识问题**：模型有把握时直接回答，并标明「这是模型自己的回答，没有依据」。
- **要看代码、做判断或者没把握的问题**：不硬答，改为给你一句可以直接发给 Codex 或 Claude 的问题。

现在每问一次大约要 1 分钟，大部分时间花在加载模型上。菜单里的入口目前是一次性弹窗：问一句、答一句，不能接着追问。改成真正的对话窗口还在调研。

## 小猫不做什么

- **不写你的仓库**：不 fetch、不提交、不跑你项目里的测试、不执行 hooks。只用只读的 Git 命令。
- **不碰公司项目**：扫描范围包括已登记的个人仓库，以及从个人目录发现、`origin` 远端地址匹配指定个人 GitHub 账号的仓库。发现未登记、归属不明的仓库时，只列为候选，不读代码。
- **扫描不用模型**：每 5 分钟一次的扫描和平时的查询都不加载模型。模型只在补充晚报解读、回答提问时用到，而且只能看到程序挑出来的事实，没有执行命令或写文件的权限。
- **模型出问题不耽误晚报**：先发规则生成的晚报和通知，模型解读完成后再原地补上，标题加「已补充解读」，不会再发第二条通知。
- **看不到另一台电脑**：MacBook 上还没推送的工作，小猫看不到，每份晚报末尾都会提醒一句。

小猫和 Session Steward「小镇」的关系：在小镇里，小猫同样只做进度秘书，只读事实、写自己的解释，不接手任务。详见[核心方案第十节](docs/coordination/xiaomao-core-plan.md)。

## 现在的状态

- **已经能用**：白话晚报、四档代码状态、通知、菜单栏、依据文件、问小猫（命令行和一次性弹窗）。
- **已知问题**：
  - 晚报偶尔晚于 21:45 送达，因为送出前要先完整扫一遍所有项目，大约需要 10 分钟。
  - 后台读取个别工作树的 Git 信息会偶尔超时，晚报里体现为「N 处采集问题」。
  - 本机模型没在运行时，晚报条目直接显示提交原文，没有中文解读。
  - 把多个提交压成一个再合并的情况，原来的提交可能仍显示为「已推送」。
- **接下来**：先修上面的问题；再做阶段 2，包括两台电脑的同步、早上开工提醒、未推送提醒；然后是阶段 3，包括功能时间线和每周进度。完整路线见[核心方案](docs/coordination/xiaomao-core-plan.md)。

`pyproject.toml` 里的版本号还是 `0.2.2`，没有随功能更新。正式安装实际运行哪个版本，以本机 `~/Library/Application Support/Xiaomao/release/` 下的目录和两个定时任务的配置为准。

## 安装与运行

### 需要什么

- macOS、Git、Python 3.11 或更高版本。小猫核心只用 Python 标准库，没有第三方依赖。
- 可选：[SwiftBar](https://github.com/swiftbar/SwiftBar)（菜单栏）、Ollama 和本地模型（晚报解读、问小猫）。

### 先在临时目录试一下

不需要安装。请打开一个单独的终端，在仓库根目录运行下面的命令。它会创建临时数据目录，并让这个终端接下来的小猫命令都使用它。创建失败时会退出这个终端。

```bash
XIAOMAO_HOME="$(mktemp -d)" || exit 1
export XIAOMAO_HOME
export PYTHONPATH="$PWD/src"
python3 -m xiaomao init
python3 -m xiaomao doctor
python3 -m xiaomao projects discover --root "$PWD"
```

首次初始化的项目清单是空的。上面的 `discover` 只列出发现的仓库。确认当前目录是你想扫描的个人仓库后，在同一个终端运行下面这段，登记项目、扫描、生成晚报，再查看正文和依据。这里的工作树就是你打开来编辑项目文件的目录。第一次扫描只记录当前状态，供以后比较。刚开始试用，晚报里可能还没有进展。

```bash
python3 - "$XIAOMAO_HOME/config.json" "$PWD" <<'PY'
import json
import sys
from pathlib import Path

config_path, repo = Path(sys.argv[1]), sys.argv[2]
config = json.loads(config_path.read_text(encoding="utf-8"))
config["projects"] = [{
    "project_id": "tryout",
    "approved_root": repo,
    "worktrees": [{"worktree_id": "tryout-main", "path": repo}],
}]
config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
python3 -m xiaomao scan
python3 -m xiaomao daily
python3 -m xiaomao latest daily --print
python3 -m xiaomao latest daily --details --print
```

试用结束后退出这个终端。

### 常用命令

试用时请在同一个终端运行下表命令。已用 `pip install -e .` 安装小猫，可以把 `python3 -m xiaomao` 换成 `xiaomao`。

| 想做什么 | 命令 |
| --- | --- |
| 生成今天的晚报并打印文件路径（不发通知、不用模型） | `python3 -m xiaomao daily`。需要先登记项目或配置个人仓库目录。补报可加 `--date 2026-11-09`，没有当天记录时会提示没读到进度 |
| 看已生成的最新晚报 / 依据 | `python3 -m xiaomao latest daily --print` / `python3 -m xiaomao latest daily --details --print` |
| 生成并让模型补充解读 | `python3 -m xiaomao daily --with-model`。有新变化、推理未暂停且本机 Ollama 和模型可用时，才会尝试补充解读 |
| 问问题 | `python3 -m xiaomao ask "最近三天试用项目做了什么" --days 3 --project tryout`。当天在截止时间（默认 21:30）前生成的是预览。提问需要该项目最近三天内至少有一份在对应日期的截止时间或之后生成的晚报，并准备好本机模型。可用 `--model` 选择配置里允许的模型。Ollama 没运行时，小猫会尝试从已配置的外接盘启动它 |
| 手动扫描一次 | `python3 -m xiaomao scan` |
| 看运行是否正常 | `python3 -m xiaomao health` |
| 暂停 / 恢复扫描或模型 | `python3 -m xiaomao pause scan`、`python3 -m xiaomao resume scan`（模型用 `infer`） |
| 发现仓库、调整已登记项目 | `python3 -m xiaomao projects discover --root "$PWD"`、`python3 -m xiaomao projects configure --project tryout --worktrees all` |
| 设置晚报时间和通知 | `python3 -m xiaomao projects configure --time 21:30 --timezone Asia/Taipei --notify on` |
| 查看交接模板 | `python3 -m xiaomao docs template`，见[文档交接说明](docs/DOCUMENT_HANDOFF.md) |

### 数据放在哪

- 正式数据目录是 `~/Library/Application Support/Xiaomao/`，里面有 `config.json`（登记了哪些项目）、`xiaomao.sqlite`（采集记录）和 `reports/`（晚报、依据、菜单内容）。
- 可以用 `--home` 参数或环境变量 `XIAOMAO_HOME` 换一个目录。
- 定时任务是两个用户级 LaunchAgent：扫描每 5 分钟一次；晚报每天 21:30 生成，另外每 5 分钟检查一次有没有错过的晚报需要补发。
- 本地模型放在外接盘上，路径在 `config.json` 的 `external` 一项里。小猫不会把模型下载到内置盘。

### 升级正式安装

正式安装用的是一份固定的发布目录，`main` 上的改动不会自动生效。升级步骤是：

1. 在新目录跑隔离验收；
2. 备份配置、定时任务、菜单链接、报告和数据库；
3. 再把两个定时任务和菜单插件切到新目录。

每份备份里都附带回退脚本。详见[运行切换说明](docs/RUNTIME_0.2.md)。

## 开发

### 测试

文档交接的 MCP 测试需要可选的 MCP SDK。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 scripts/accept.py --isolated
```

第二条在临时目录创建样例 Git 仓库和工作树，跑一遍流程，并检查样例文件、暂存区和 hooks 都没有被改动。正式数据目录以及真实外接盘和模型环境会显示 `NOT_RUN`，表示本次未执行这些检查。

修改流程和注意事项见 [CONTRIBUTING.md](CONTRIBUTING.md)。

### 目录

```text
src/xiaomao/            核心代码：命令行入口 cli.py、采集、存储、晚报、四档状态、问小猫、菜单渲染、文档交接
tests/                  测试，全部使用临时目录和合成的 Git 仓库
scripts/                隔离验收、两个定时任务的入口脚本、问小猫弹窗、Ollama 启停
scripts/swiftbar/       菜单栏插件和图标
integrations/skills/    给 Agent 用的文档交接技能
docs/                   各功能的详细说明
docs/coordination/      核心方案（产品主线）、接手说明
```

### 进一步阅读

- [核心方案](docs/coordination/xiaomao-core-plan.md)：小猫要做什么、不做什么、分几个阶段。**改功能前先读这份。**
- [接手说明](docs/coordination/claude-code-start-here.md)：Claude Code 或 Codex 接手时从哪开始。
- [ARCHITECTURE.md](ARCHITECTURE.md)：数据怎么流动、各模块负责什么、哪些规则不能破坏。
- [AGENTS.md](AGENTS.md)：在这个仓库里工作的约定，包括 GitHub 账号检查。
- [每日总结说明](docs/DAILY_UPGRADE.md)、[功能日报说明](docs/FUNCTIONAL_DAILY.md)、[文档交接说明](docs/DOCUMENT_HANDOFF.md)、[运行切换说明](docs/RUNTIME_0.2.md)。

## 许可证

MIT（写在 `pyproject.toml` 里，仓库里还没有单独的 LICENSE 文件）。
