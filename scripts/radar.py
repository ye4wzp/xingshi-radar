#!/usr/bin/env python3
"""趋势榜查询核心：MCP 服务器、skill 和命令行共用。指标定义与网页（site/app.js）一致。

数据源默认是本项目的 site/data/，可用环境变量 RADAR_DATA 指向别的目录或 URL（比如部署后的 Pages 地址 .../data）。

命令行：
  python3 scripts/radar.py domains
  python3 scripts/radar.py top finance --window 7 --sort accel --limit 10
  python3 scripts/radar.py top all --query agent --min-stars 1000 --show-hidden
  python3 scripts/radar.py repo owner/name
  python3 scripts/radar.py compare owner/a owner/b [owner/c ...] --window 30
"""
import argparse
import json
import os
import urllib.error
import urllib.request
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

DATA = os.environ.get("RADAR_DATA") or str(Path(__file__).resolve().parent.parent / "site" / "data")
SORTS = ("gain", "rate", "accel", "stars")
WINDOWS = (7, 30, 90)
HIDE_DEFAULT = ("collection",)


@lru_cache(maxsize=None)
def _load(name):
    if DATA.startswith(("http://", "https://")):
        with urllib.request.urlopen(f"{DATA.rstrip('/')}/{name}.json", timeout=60) as r:
            return json.load(r)
    return json.loads((Path(DATA) / f"{name}.json").read_text())


def index():
    return _load("index")


def mentions():
    """scripts/mentions.py 生成的 Hacker News 讨论；还没生成过就当作空。"""
    try:
        return _load("mentions")
    except (FileNotFoundError, urllib.error.HTTPError):
        return {"repos": {}, "min_gain_90": None}


def _hn_top(name, window):
    """窗口期内 HN 帖子的最高分，没有就是 0。"""
    cut = (date.fromisoformat(index()["last_day"]) - timedelta(days=window - 1)).isoformat()
    return max((s["points"] for s in mentions()["repos"].get(name, []) if s["date"] >= cut), default=0)


HN_TRIGGER = 20  # 峰值前后的 HN 帖子至少这么多分，才当作引爆点（与 app.js 一致）


def _peak(r):
    """90 天里增星最多的一天，以及前 1 天到后 2 天内 ≥HN_TRIGGER 分的 HN 帖子（可能就是引爆点）。"""
    d = r["daily"]
    k = max(range(len(d)), key=d.__getitem__)
    day = date.fromisoformat(index()["last_day"]) - timedelta(days=len(d) - 1 - k)
    lo, hi = (day - timedelta(days=1)).isoformat(), (day + timedelta(days=2)).isoformat()
    nearby = [s for s in mentions()["repos"].get(r["name"], []) if lo <= s["date"] <= hi and s["points"] >= HN_TRIGGER]
    return {"date": day.isoformat(), "gain": d[k], "hn_nearby": nearby}


def domains():
    return index()["domains"]


def _repos(domain):
    if domain != "all" and domain not in {d["id"] for d in domains()}:
        raise ValueError(f"unknown domain {domain!r}; use 'all' or one of: {', '.join(d['id'] for d in domains())}")
    return _load(domain)["repos"]


def metrics(r, w, shift=0):
    """与 app.js 的 metrics() 相同；shift=1 表示整体往前挪一天，用来算昨天的排名。"""
    d = r["daily"]
    n = len(d)
    end = n - shift
    gain = sum(d[max(end - w, 0):end])
    stars_end = r["stars"] - sum(d[end:n])
    half = min(w, n // 2)  # 90 天窗口只能拿近 45 天对比前 45 天
    cur, prev = sum(d[max(end - half, 0):end]), sum(d[max(end - 2 * half, 0):max(end - half, 0)])
    k = 5 * half  # 平滑项：日均 5 星以下的波动不算加速
    return {"gain": gain, "rate": gain / max(stars_end - gain, 1), "accel": (cur + k) / (prev + k), "accelerating": cur >= k and (cur + k) / (prev + k) >= 2}


def _row(r, m, rank, rank_change, window):
    return {
        "rank": rank,
        "rank_change": rank_change,
        "name": r["name"],
        "url": f"https://github.com/{r['name']}",
        "description": r["description"],
        "language": r["language"],
        "stars": r["stars"],
        "forks": r["forks"],
        "gain": m["gain"],
        "growth_rate": round(m["rate"], 4),
        "acceleration": round(m["accel"], 2),
        "accelerating": m["accelerating"],
        "flags": r["flags"],
        "flag_notes": r["flag_notes"],
        "domains": r["domains"],
        "created": r["created"],
        "pushed": r["pushed"],
        "hn_top_points": _hn_top(r["name"], window),
    }


def top(domain="all", window=30, sort="gain", min_stars=None, max_stars=None, language=None,
        query=None, hide=HIDE_DEFAULT, limit=20):
    """按网页同样的规则筛选排序。hide 里可放 collection / inactive / anomaly；learning 领域不隐藏 collection。"""
    if window not in WINDOWS:
        raise ValueError(f"window must be one of {WINDOWS}")
    if sort not in SORTS:
        raise ValueError(f"sort must be one of {SORTS}")
    hide = set(hide or ())
    if domain == "learning":
        hide.discard("collection")
    q = (query or "").strip().lower()
    rows = []
    hidden = {}
    for r in _repos(domain):
        if min_stars is not None and r["stars"] < min_stars or max_stars is not None and r["stars"] > max_stars:
            continue
        if language and (r["language"] or "").lower() != language.lower():
            continue
        if q and q not in r["name"].lower() and q not in r["description"].lower() and not any(q in t for t in r["topics"]):
            continue
        h = hide & set(r["flags"])
        if h:
            for f in h:
                hidden[f] = hidden.get(f, 0) + 1
            continue
        rows.append((r, metrics(r, window), metrics(r, window, 1)))
    key = {"gain": "gain", "rate": "rate", "accel": "accel"}.get(sort)
    if key:
        rows.sort(key=lambda x: (-x[1][key], -x[0]["stars"]))
        prev_rank = {x[0]["name"]: i for i, x in enumerate(sorted(rows, key=lambda x: (-x[2][key], -x[0]["stars"])))}
    else:
        rows.sort(key=lambda x: -x[0]["stars"])
        prev_rank = None
    out = [_row(r, m, i + 1, None if prev_rank is None else prev_rank[r["name"]] - i, window) for i, (r, m, _) in enumerate(rows[:limit])]
    return {
        "domain": domain,
        "window_days": window,
        "sort": sort,
        "data_as_of": index().get("last_day"),
        "matched": len(rows),
        "hidden": hidden,
        "repos": out,
    }


def _find(name):
    return next((r for r in _repos("all") if r["name"].lower() == name.lower()), None)


def repo(name):
    """单个仓库的详情、HN 讨论、增星峰值，以及近 90 天每日增星（从旧到新，最后一天是 data_as_of）。"""
    r = _find(name)
    if r:
        d = r["daily"]
        names = {x["id"]: x["name"] for x in domains()}
        return {
            **{k: r[k] for k in ("name", "description", "language", "stars", "forks", "created", "pushed", "topics", "flags", "flag_notes")},
            "url": f"https://github.com/{r['name']}",
            "domains": [{"id": i, "name": names.get(i, i)} for i in r["domains"]],
            "gain_7d": sum(d[-7:]), "gain_30d": sum(d[-30:]), "gain_90d": sum(d[-90:]),
            "acceleration_7d": round(metrics(r, 7)["accel"], 2),
            "peak": _peak(r),
            "hn_mentions": mentions()["repos"].get(r["name"], []),
            "data_as_of": index().get("last_day"),
            "daily_stars_90d": d,
        }
    return None


def compare(names, window=30):
    """几个仓库并排：窗口指标、HN 最高分和 90 天每日增星。找不到的放进 missing。"""
    found, missing = [], []
    for n in names:
        r = _find(n)
        if r is None:
            missing.append(n)
            continue
        m = metrics(r, window)
        found.append({
            "name": r["name"], "url": f"https://github.com/{r['name']}", "description": r["description"],
            "stars": r["stars"], "forks": r["forks"], "created": r["created"],
            "gain_7d": sum(r["daily"][-7:]), "gain_30d": sum(r["daily"][-30:]), "gain_90d": sum(r["daily"]),
            "growth_rate": round(m["rate"], 4), "acceleration": round(m["accel"], 2),
            "flags": r["flags"], "flag_notes": r["flag_notes"], "hn_top_points": _hn_top(r["name"], window),
            "peak": _peak(r), "daily_stars_90d": r["daily"],
        })
    return {"window_days": window, "data_as_of": index().get("last_day"), "repos": found, "missing": missing}


def main():
    ap = argparse.ArgumentParser(description="GitHub 领域趋势榜查询")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("domains", help="列出领域")
    t = sub.add_parser("top", help="某个领域（或 all）的榜单")
    t.add_argument("domain", nargs="?", default="all")
    t.add_argument("--window", type=int, default=30, choices=WINDOWS)
    t.add_argument("--sort", default="gain", choices=SORTS)
    t.add_argument("--min-stars", type=int)
    t.add_argument("--max-stars", type=int)
    t.add_argument("--language")
    t.add_argument("--query")
    t.add_argument("--hide", default="collection", help="逗号分隔：collection,inactive,anomaly；传空字符串表示都不隐藏")
    t.add_argument("--show-hidden", action="store_true", help="等同于 --hide ''")
    t.add_argument("--limit", type=int, default=20)
    t.add_argument("--json", action="store_true")
    rp = sub.add_parser("repo", help="单个仓库详情")
    rp.add_argument("name")
    cp = sub.add_parser("compare", help="几个仓库并排对比")
    cp.add_argument("names", nargs="+")
    cp.add_argument("--window", type=int, default=30, choices=WINDOWS)
    args = ap.parse_args()

    if args.cmd == "domains":
        for d in domains():
            print(f"{d['id']:<12} {d['group']:<8} {d['name']}（{d['count']} 个，≥{d['min_stars']}★）{d['description']}")
    elif args.cmd == "top":
        hide = () if args.show_hidden else tuple(x for x in args.hide.split(",") if x)
        res = top(args.domain, args.window, args.sort, args.min_stars, args.max_stars, args.language, args.query, hide, args.limit)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=1))
            return
        print(f"# {args.domain} · 近 {args.window} 天 · 按 {args.sort} 排序 · 数据截至 {res['data_as_of']} · 匹配 {res['matched']} 个"
              + (f" · 已隐藏 {res['hidden']}" if res["hidden"] else ""))
        for r in res["repos"]:
            mv = "" if not r["rank_change"] else (f" ▲{r['rank_change']}" if r["rank_change"] > 0 else f" ▼{-r['rank_change']}")
            tags = " ".join(filter(None, ["加速" if r["accelerating"] else "", *("⚠异常" for f in r["flags"] if f == "anomaly")]))
            print(f"{r['rank']:>3}{mv:<6} {r['name']:<45} ★{r['stars']:>7}  +{r['gain']:<6} {r['growth_rate']:>7.1%}  ×{r['acceleration']:<5} {tags}")
    elif args.cmd == "repo":
        res = repo(args.name)
        print(json.dumps(res, ensure_ascii=False, indent=1) if res else f"{args.name} 不在榜单数据里")
    else:
        res = compare(args.names, args.window)
        print(f"# 对比 · 近 {args.window} 天 · 数据截至 {res['data_as_of']}" + (f" · 找不到 {res['missing']}" if res["missing"] else ""))
        for r in res["repos"]:
            p = r["peak"]
            hn = f" · 峰值附近 HN {max(s['points'] for s in p['hn_nearby'])} 分" if p["hn_nearby"] else ""
            print(f"{r['name']:<40} ★{r['stars']:>7}  7天 +{r['gain_7d']:<6} 30天 +{r['gain_30d']:<6} 90天 +{r['gain_90d']:<7}"
                  f" 增速 {r['growth_rate']:.1%}  ×{r['acceleration']}  峰值 {p['date']} +{p['gain']}{hn}")


if __name__ == "__main__":
    main()
