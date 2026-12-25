---
name: github-trend-radar
description: 查「星势」GitHub 领域趋势榜：覆盖 25 个细分领域（AI Agent、MCP、投资量化、机器人、DevOps、安全等），外加 GitHub 官方热榜和新秀雷达两个不看标签的来源。可查仓库总星数、近 7/30/90 天增星、增速、加速度、排名变化，以及刷星嫌疑标记。当用户问「某领域最近什么 GitHub 项目在火/在涨」「找正在起势的开源项目」「某个仓库最近涨星怎么样」「GitHub 趋势/热门项目/选题」，或要刷新趋势榜数据、导出选题候选时使用。
---

# 星势 · GitHub 领域趋势榜

本 Skill 对应的脚本位于本文件上两级目录（即仓库根目录 `<repo-dir>` 下的 `scripts/`）。

## 查询

**已配置 `github-trend-radar` MCP 工具时优先使用 MCP**：`list_domains` → `top_repos` → `get_repo`，多项目对比用 `compare_repos`。

没有 MCP 时直接调用命令行脚本（规则和输出与 MCP、网页完全一致；可通过环境变量 `RADAR_DATA=https://radar.miaowu.app/data` 读取远程线上数据）：

```bash
python3 <repo-dir>/scripts/radar.py domains
python3 <repo-dir>/scripts/radar.py top <领域id|all> --window 7|30|90 --sort gain|rate|accel|stars \
  [--min-stars N] [--max-stars N] [--language Python] [--query 关键词] [--hide collection,inactive,anomaly] \
  [--only-hn] [--max-age-days 180] [--active-within-days 60] [--limit 20] [--json]
python3 <repo-dir>/scripts/radar.py repo owner/name
python3 <repo-dir>/scripts/radar.py compare owner/a owner/b [--window 30]
```

常见问法怎么查：

| 用户想要 | 参数 |
|---|---|
| 某领域最近最火 | `--window 30 --sort gain` |
| 正在起势、还没火透的 | `--window 7 --sort accel --hide collection,anomaly`，可再加 `--max-stars 5000` |
| 小项目里涨得最猛的 | `--sort rate --min-stars 500 --max-stars 5000` |
| 不限领域、刚冒头的新项目 | 领域用 `new-repos`（近 90 天新建）或 `gh-trending`（官方热榜） |
| 某个仓库的走势 | `repo owner/name`，看 `daily_stars_90d` 和 `flags` |
| 为什么突然涨 | `repo owner/name`，看 `peak`：峰值日期，以及峰值前后 ≥20 分的 HN 帖子（`hn_nearby`） |
| 几个项目谁更猛 | `compare a b c`，或 MCP 的 `compare_repos` |

## 回答时必须做到

- **注明 `data_as_of`**：数据是截至那天（UTC）的完整日，不含当天。
- **标出 `anomaly` 并转述 `flag_notes`**，例如「fork 数仅为星数的 0.6%，疑似刷星」。不要把有这个标记的项目当成正面推荐。
- `collection` 是 awesome 合集、教程、书籍，默认已隐藏。用户问「学习资源」时，用 `learning` 领域或者去掉这个隐藏。
- 增速（growth_rate）在起点星数很小时会非常夸张，比较的时候结合 `gain` 一起看。
- 解释「为什么涨」时：`hn_nearby` 有帖子，就说是 HN 带起来的，并给出分数和链接；没有的话，说「HN 上没找到，可能来自 X、Reddit、公众号等其他渠道」，不要编造原因。

## 数据过期了怎么办

先看 `data_as_of`。如果比昨天早，告诉用户数据是哪天的，并询问要不要刷新。刷新是增量的，大约 15 分钟，适合放到后台跑：

```bash
GITHUB_TOKEN=$(gh auth token) python3 <repo-dir>/scripts/fetch.py
```

## 选题候选导出

```bash
python3 <repo-dir>/scripts/candidates.py finance --top 30 [--exclude-dir /path/to/topics]
```

只读脚本：按「近期加速、无异常增长、非合集、60 天内有推送」输出 Markdown 候选表；可通过 `--exclude-dir` 或 `RADAR_EXCLUDE_DIR` 传入含 `covered_repos.txt` / `skipped_repos.txt` 的目录自动去重。

## 新增领域

编辑 `<repo-dir>/domains.json`（字段说明见 `<repo-dir>/README.md`），改完后重跑 `fetch.py` 生效。
