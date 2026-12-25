#!/usr/bin/env python3
"""从趋势榜数据里挑内容选题候选：近期加速、无异常增长、非合集（learning 除外）、仍在更新、并可选排除已写/已跳过列表。

只读：复用 scripts/radar.py（支持 RADAR_DATA 环境变量指向线上数据），结果以 Markdown 表格打印到标准输出。
用法：python3 scripts/candidates.py [领域 id，默认 finance] [--top 30] [--min-gain 50] [--max-stars N] [--exclude-dir <dir>] > candidates.md
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import radar  # noqa: E402


def done_repos(exclude_dir: str | None) -> set[str]:
    if not exclude_dir:
        return set()
    base = Path(exclude_dir).expanduser()
    names = set()
    for f in ("covered_repos.txt", "skipped_repos.txt"):
        p = base / f
        if p.exists():
            names |= {line.strip().lower() for line in p.read_text(encoding="utf-8").splitlines() if line.strip()}
    return names


def main():
    ap = argparse.ArgumentParser(description="从趋势榜挑内容选题候选")
    ap.add_argument("domain", nargs="?", default="finance")
    ap.add_argument("--top", type=int, default=30)
    ap.add_argument("--min-gain", type=int, default=50, help="近 7 天最少增星数（默认 50）")
    ap.add_argument("--active-days", type=int, default=60, help="近多少天内有推送（默认 60）")
    ap.add_argument("--max-stars", type=int, help="可选：限制总星数上限，专门挑中小黑马")
    ap.add_argument(
        "--exclude-dir",
        default=os.environ.get("RADAR_EXCLUDE_DIR"),
        help="Optional directory containing covered_repos.txt / skipped_repos.txt to exclude.",
    )
    args = ap.parse_args()

    done = done_repos(args.exclude_dir)
    res = radar.candidates(
        domain=args.domain,
        top_n=args.top,
        min_gain_7d=args.min_gain,
        active_days=args.active_days,
        max_stars=args.max_stars,
        exclude=done,
    )

    print(f"# {res['domain_name']} 选题候选（趋势榜数据截至 {res['data_as_of']}）\n")
    excl_note = "异常增长、不活跃" if args.domain == "learning" else "异常增长、合集/教程、不活跃"
    print(
        f"已排除{excl_note}、超过 {args.active_days} 天未推送的仓库，以及 covered/skipped 里的 {res['excluded_count']} 个项目。"
        "分数 = log10(7 天增星) × 加速倍数。\n"
    )
    print("| 分数 | 项目 | ⭐ | 7天增⭐ | 加速 | HN 30天 | 简介 |")
    print("|---|---|---|---|---|---|---|")
    for item in res["candidates"]:
        r = item["repo"]
        desc = r["description"].replace("|", "/").replace("\n", " ")[:70]
        hn = str(item["hn_top_points"]) if item["hn_top_points"] >= radar.HN_BADGE else "—"
        print(
            f"| {item['score']:.1f} | [{r['name']}](https://github.com/{r['name']}) | {r['stars']} "
            f"| +{item['gain_7d']} | ×{item['acceleration_7d']:.1f} | {hn} | {desc} |"
        )


if __name__ == "__main__":
    main()
