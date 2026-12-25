<div align="center">

# 星势 · GitHub 领域趋势榜

**按 25 个细分领域 + 2 个无标签黑马雷达追踪 GitHub 仓库近 90 天每日增星，带刷星检测、Hacker News 讨论溯源、多仓库曲线对比、MCP Server 与 Agent Skill。**

[![在线访问](https://img.shields.io/badge/▶_在线浏览-radar.miaowu.app-D02F1C?style=for-the-badge)](https://radar.miaowu.app/)
[![GitHub Pages 镜像](https://img.shields.io/badge/镜像-GitHub%20Pages-2563EB?style=for-the-badge)](https://ye4wzp.github.io/xingshi-radar/)

[![每日自动更新](https://github.com/ye4wzp/xingshi-radar/actions/workflows/update.yml/badge.svg)](https://github.com/ye4wzp/xingshi-radar/actions/workflows/update.yml)
[![MCP Server](https://img.shields.io/badge/MCP-4%20Read--Only%20Tools-10B981?style=flat-square)](#给-ai-用mcp-和-skill)
[![License: MIT](https://img.shields.io/badge/license-MIT-64748B?style=flat-square)](LICENSE)

<p><img src="docs/media/hero-cover.png" alt="星势 · GitHub 领域趋势榜" width="860"></p>

</div>

## 界面预览

![星势 · GitHub 领域趋势榜界面预览](docs/preview.png)

## 它解决了什么问题

GitHub 官方 Trending 只有总榜和语言榜，很难按细分领域（如 AI Agent、MCP、量化金融、机器人、安全）找正在起势的小而美项目，也容易被 awesome 合集和刷星仓库刷屏。

**星势**（`xingshi-radar`）按 **25 个细分领域（5 大分组）** 追踪仓库近 90 天的每日增星，叠加 **2 个不看 topic 标签的雷达源**，支持按总星数区间筛选、按 7/30/90 天增星/增速/加速度排序，同时提供静态网页、命令行、MCP Server 与 Agent Skill 四种用法：

- **数据管线**：`scripts/fetch.py` 按 `domains.json` 增量抓取近 90 天每日增星，`scripts/mentions.py` 补全 Hacker News 讨论溯源，输出到 `site/data/`。
- **零依赖网页**：`site/` 是纯静态页面，无构建步骤、无第三方运行时依赖。
- **自动部署**：`.github/workflows/update.yml` 每天 UTC 08:23（北京时间 16:23）自动增量更新状态并发布到 `data` 分支与 GitHub Pages；主站 `https://radar.miaowu.app/` 直接同步 `data` 分支产物。

## 雷达来源和关键词归类

只按 topic 搜索会漏掉很多项目。实测 2026-10-06 的 GitHub 官方 Trending（日、周、月榜合计 40 个），有 52% 不在按 topic 收录的榜单里，其中包括 `anthropics/claude-code`、`deepseek-ai/DeepGEMM`。所以加了两个不看标签的来源：

- **GitHub 官方热榜**（`"source": "trending"`）：每天抓 Trending 的日、周、月榜，以及 `languages` 里列出的语言分榜，一次大约 300 个仓库。收录的是**近 7 天上过榜**的仓库（上榜日期记在状态文件的 `trending_seen` 里），避免同一天内 Trending 波动导致仓库闪进闪出。网页结构变化时只告警，不影响其他领域。
- **新秀雷达**：近 90 天新建、≥500★ 的仓库。搜索条件里的 `{date-90}` 会自动替换成 90 天前的日期；按创建时间拆成三段搜（单段超 1000 条时再按星数区间自动二分），避开单条搜索上限。

这两个来源标了 `"radar": true`，抓到的仓库会按名称和描述匹配各主题领域的 `keywords`，满足该领域的 `min_stars` 和排除规则就会补进对应领域。英文关键词按整词匹配（`cli` 不会命中 `PostgreSQL client`），中文按子串匹配。

## 页面功能

- **多维排序与表头点击**：支持增星、增速、加速、总星，也可直接点击表格列头排序。「加速」是本期增星对比上一期（90 天窗口按近 45 天对比前 45 天），带平滑，日均 5 星以下的波动不算。
- **排名变化**：`▲/▼` 表示跟昨天相比的名次变化（把窗口往前挪一天重新排）。
- **过滤与快捷筛选**：隐藏合集/教程（默认开启）、隐藏半年未更新、隐藏异常增长，并支持「仅新项目」（近 180 天新建）和「仅 HN」（窗口期内有 ≥30 分 HN 讨论）。
- **明暗主题切换**：默认跟随系统配色，刊头提供手动切换按钮（无闪烁加载、跨标签同步，切回系统配色时自动恢复跟随）。
- **异常与分类标记**：在 `fetch.py` 的 `flags()` 里统一计算，页面、MCP、CLI 和选题脚本共用同一套规则：
  - `anomaly` 异常增长：近 30 天增星 ≥500 且单日增星占比超过 60%（创建后 14 天内的上线爆发不算）；近 90 天增星 ≥500 且 fork 数不到星数的 1%，或近 90 天累计增星高出当前总星数 15% 以上（疑似大量掉星/清理刷星）；以及同一账号下 ≥3 个仓库触发异常时的关联低 fork 暴涨仓库。
  - `collection` 合集/教程：仓库名以 awesome 开头，或带教程、书籍、面试题类 topic。
  - `inactive` 半年没有推送。
- **总览、收藏与备份**：「全部领域」合并去重所有领域；「我的关注」只看收藏的仓库（存在浏览器 `localStorage` 里，支持导出/导入 JSON 备份）。
- **详情面板 & 为什么在涨**：点击任意一行查看 90 天每日增星图（支持桌面悬停与移动端轻触准星明细）、所属领域、topics、异常原因，以及增星峰值前后（-1 天到 +2 天）是否有 ≥20 分的 Hacker News 帖子（图上橙色圆点为 HN 发帖日；窗口期内有 ≥30 分帖子的仓库会在榜单上显示「HN 分数」标记）。数据来自 `scripts/mentions.py`（按时间窗反向拉取近 90 天全部指向 GitHub 的 HN 帖子，十几秒即可覆盖全部在榜仓库；未找到不代表没有在 X / Reddit 等渠道讨论）。
- **多仓库对比**：每行的 `⊕` 或详情里的「加入对比」，最多选 4 个跨领域仓库，查看累计增星 / 7 日均曲线（支持悬停/轻触准星对比）与指标对比表；选中状态写入 URL 的 `c=` 参数，弹窗内支持一键复制分享链接。

## 给 AI 用：MCP 和 Skill

查询逻辑统一放在 `scripts/radar.py`，网页、MCP、Skill、命令行四端共用同一套指标和规则。

### MCP Server（`mcp-server/server.py`）

基于 Python MCP SDK 2.x（stdio），提供 **4 个只读工具**：

| 工具 | 作用 |
|---|---|
| `list_domains` | 列出领域 id、分组、门槛、仓库数，以及数据截至日期 |
| `top_repos` | 某个领域或 `all` 的榜单，参数与网页筛选项一一对应：`window`、`sort`、星数范围、语言、关键词、`hide`、`only_hn`、`max_age_days`、`active_within_days`、`limit` |
| `get_repo` | 单个仓库的详情、异常原因、所属领域、增星峰值和对应 HN 帖子、90 天每日增星 |
| `compare_repos` | 2 到 6 个仓库并排对比 |

接入各客户端（将 `<repo-dir>` 替换为你的本地克隆路径；GUI 客户端读不到 shell `PATH`，建议写 `uv` 的绝对路径）：

```bash
# Claude Code
claude mcp add -s user github-trend-radar -- uv run --script <repo-dir>/mcp-server/server.py

# Codex
codex mcp add github-trend-radar -- $(command -v uv) run --script <repo-dir>/mcp-server/server.py
```

Claude Desktop、Cursor、Gemini / Antigravity CLI 的 JSON 配置（放进各自配置文件的 `mcpServers` 里）：

```json
{
  "github-trend-radar": {
    "command": "uv",
    "args": ["run", "--script", "<repo-dir>/mcp-server/server.py"],
    "env": {
      "RADAR_DATA": "https://radar.miaowu.app/data"
    }
  }
}
```

> 加上 `RADAR_DATA=https://radar.miaowu.app/data`（或 GitHub Pages 镜像 `https://ye4wzp.github.io/xingshi-radar/data`）后，**不需要本地拉取任何数据**，MCP 和 CLI 会直接查询线上每日更新的静态数据！

### Agent Skill

`skill/github-trend-radar/SKILL.md` 可直接软链或复制到 `~/.claude/skills/github-trend-radar`（或 `~/.agents/skills/`）：优先调用 MCP，未配 MCP 时自动走命令行；内置了回答时注明 `data_as_of`、如实转述刷星标记与 HN 溯源的规范。

### 命令行

```bash
python3 scripts/radar.py domains
python3 scripts/radar.py top finance --window 7 --sort accel --hide collection,anomaly --limit 10
python3 scripts/radar.py repo owner/name
python3 scripts/radar.py compare owner/a owner/b --window 30
```

## 选题候选导出

```bash
python3 scripts/candidates.py finance --top 30 [--exclude-dir /path/to/topics] > candidates.md
```

只读脚本：挑出某领域内近期加速、无异常增长、非合集、60 天内有推送的仓库并输出 Markdown 表格。可选通过 `--exclude-dir` 或环境变量 `RADAR_EXCLUDE_DIR` 指定包含 `covered_repos.txt` / `skipped_repos.txt` 的目录自动去重。

## 数据怎么更新

GitHub 自 2026-06 起不再公开 stargazers 列表，目前唯一的数据源是 `GET /repos/{owner}/{repo}/stargazers/history`。单次查询约 3 秒，每天全量拉几千个仓库跑不动，因此采用**增量更新**：

- **日常**：搜索结果本身带总星数，与上次存下的总星数相减即为昨日增星，无需额外调接口。
- **仅在三种情况调用 history 接口**：仓库首次出现补齐 90 天历史；断更超 7 天重新拉取；按 `chk` 校准时间戳轮换校准满 7 天的仓库（若被单次配额截断，下次优先补齐）。UTC 零点后前 10 小时内校准时，只覆写已定稿的 `daily[:-1]`，最新一日沿用差值推算以规避 GitHub 聚合延迟造成的校准日凹坑。
- **状态与缓存部署**：增量状态 `repos.json` 与压缩后的 `site-data.tar.gz` 强推保存在独立的 `data` 分支（只保留 1 个 commit）。定时任务走完整抓取，仅修改 `site/` 时自动复用缓存数据在十几秒内完成 Pages 部署。
- **超限自动拆分与配额控制**：单条 GitHub Search 命中 1,000 条上限时按星数区间自动二分补全；单次运行最多调用 `HISTORY_BUDGET`（默认 `4000`）次 history 接口，超出部分自动留给下次运行。
- **自动测试**：运行 `python3 -m unittest discover -s tests -v` 可校验领域配置、反刷星规则、HN 反向抓取逻辑、缓存刷新以及 Python (`radar.py`) 与前端 (`site/app.js`) 指标公式的一致性。

日常每天约调 1700 次接口，Actions 自带的 `GITHUB_TOKEN`（1000 次/小时）约 11–15 分钟跑完。首次全量补数据约需 9000 次；想提速可在仓库 Secrets 中配置 `GH_PAT`（fine-grained token，仅需 Public Repo 只读权限，额度提升至 5000 次/小时）。自建 VPS 镜像同步脚本、systemd 定时单元与 Nginx 配置模板见 `deploy/`。

## 自定义领域

在 `domains.json` 中新增一项：

```json
{
  "id": "rag",
  "group": "AI 应用",
  "name": "RAG",
  "description": "检索增强生成",
  "min_stars": 500,
  "queries": ["topic:rag", "topic:retrieval-augmented-generation"],
  "exclude": []
}
```

- `group` 决定目录分组，组按首次出现顺序排列。
- `keywords`（可选）：雷达来源抓到的仓库按这些词归类补进本领域。
- `exclude_topics`（可选）：排除带特定 topic 的仓库，减少串类（例如「AI 对话」排除了 `rag`）。
- `queries` 使用 GitHub 搜索语法，脚本自动补上 `stars:>=min_stars archived:false`（单条 query 上限 1000 条）。
- `min_stars` 决定该领域仓库数量与抓取成本，热门 topic 建议设高一点。
- 中文关键词搜索为模糊匹配，描述超 350 字会被自动过滤，其余不相关仓库可加入 `exclude`。

## 本地运行与可选 macOS 定时任务

### 快速本地运行

```bash
GITHUB_TOKEN=$(gh auth token) python3 scripts/fetch.py
python3 scripts/mentions.py
python3 -m http.server -d site 8000
```

### 可选：macOS launchd 本机定时更新与常驻预览

如果不部署到 GitHub Actions，可参考 `launchd/*.plist.example` 模板在 macOS 上配置定时更新（每天 08:30 跑 `scripts/daily.sh`）与本地 8766 预览服务：

> macOS 隐私保护会阻止 launchd 直接启动的 shell 访问「文稿」目录（报错 `Operation not permitted`），需先用 `osacompile` 封装一个无 Dock 图标的小 App，首次运行时点击一次「允许访问文稿」。

```bash
REPO_DIR="$(pwd)"

# 1. 生成定时更新小 App
osacompile -o ~/Applications/星势趋势榜更新.app -e "try
	do shell script \"/bin/zsh $REPO_DIR/scripts/daily.sh\"
end try"
plutil -insert LSUIElement -bool true ~/Applications/星势趋势榜更新.app/Contents/Info.plist
codesign --force --deep -s - ~/Applications/星势趋势榜更新.app

# 2. 复制模板并替换 __HOME__ 后加载定时任务
sed "s|__HOME__|$HOME|g" launchd/com.github-trend-radar.daily.plist.example > ~/Library/LaunchAgents/com.github-trend-radar.daily.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.github-trend-radar.daily.plist
launchctl kickstart gui/$(id -u)/com.github-trend-radar.daily
```

卸载定时任务：

```bash
launchctl bootout gui/$(id -u)/com.github-trend-radar.daily && rm ~/Library/LaunchAgents/com.github-trend-radar.daily.plist
```

## License

[MIT](LICENSE) © 2026 ye4wzp
