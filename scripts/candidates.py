#!/usr/bin/env python3
"""从趋势榜数据里挑内容选题候选：近期加速、无异常增长、不是合集、仍在更新、并可选排除已写/已跳过列表。

只读：读取 site/data/，结果以 Markdown 表格打印到标准输出，不改任何文件。
用法：python3 scripts/candidates.py [领域 id，默认 finance] [--top 30] [--exclude-dir <dir>] > candidates.md
"""
import argparse
import json
import math
import os
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "site" / "data"


def done_repos(exclude_dir: str | None):
    if not exclude_dir:
        return set()
    base = Path(exclude_dir).expanduser()
    names = set()
    for f in ("covered_repos.txt", "skipped_repos.txt"):
        p = base / f
        if p.exists():
            names |= {line.strip().lower() for line in p.read_text().splitlines() if line.strip()}
    return names


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("domain", nargs="?", default="finance")
    ap.add_argument("--top", type=int, default=30)
    ap.add_argument(
        "--exclude-dir",
        default=os.environ.get("RADAR_EXCLUDE_DIR"),
        help="Optional directory containing covered_repos.txt / skipped_repos.txt to exclude.",
    )
    args = ap.parse_args()

    index = json.loads((DATA / "index.json").read_text())
    name = {d["id"]: d["name"] for d in index["domains"]}.get(args.domain, args.domain)
    repos = json.loads((DATA / f"{args.domain}.json").read_text())["repos"]
    active_cut = (date.fromisoformat(index["last_day"]) - timedelta(days=60)).isoformat()
    done = done_repos(args.exclude_dir)

    rows = []
    for r in repos:
        if r["flags"] or r["name"].lower() in done or r["pushed"] < active_cut:
            continue
        g7, p7 = sum(r["daily"][-7:]), sum(r["daily"][-14:-7])
        if g7 < 50:
            continue
        accel = (g7 + 35) / (p7 + 35)  # 与页面「加速」同样的平滑：日均 5 星以下的波动不算
        rows.append((math.log10(g7) * accel, accel, g7, r))
    rows.sort(key=lambda x: -x[0])

    print(f"# {name} 选题候选（趋势榜数据截至 {index['last_day']}）\n")
    print(f"已排除异常增长、合集/教程、60 天没推送的仓库，以及 covered/skipped 里的 {len(done)} 个项目。"
          "分数 = log10(7 天增星) × 加速倍数。\n")
    print("| 分数 | 项目 | ⭐ | 7天增⭐ | 加速 | 简介 |")
    print("|---|---|---|---|---|---|")
    for score, accel, g7, r in rows[:args.top]:
        desc = r["description"].replace("|", "/")[:70]
        print(f"| {score:.1f} | [{r['name']}](https://github.com/{r['name']}) | {r['stars']} | +{g7} | ×{accel:.1f} | {desc} |")


if __name__ == "__main__":
    main()
