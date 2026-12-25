#!/usr/bin/env python3
"""趋势榜查询核心：MCP 服务器、skill 和命令行共用。指标定义与网页（site/app.js）一致。

数据源默认是本项目的 site/data/，可用环境变量 RADAR_DATA 指向别的目录或 URL（比如部署后的 Pages 地址 .../data）。

命令行：
  python3 scripts/radar.py domains
  python3 scripts/radar.py top finance --window 7 --sort accel --limit 10
  python3 scripts/radar.py top all --query agent --min-stars 1000 --only-hn --show-hidden
  python3 scripts/radar.py repo owner/name
  python3 scripts/radar.py compare owner/a owner/b [owner/c ...] --window 30
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

DATA = os.environ.get("RADAR_DATA") or str(Path(__file__).resolve().parent.parent / "site" / "data")
CACHE_TTL = int(os.environ.get("RADAR_CACHE_TTL", 900))  # 远程 RADAR_DATA 缓存有效期（秒），默认 15 分钟
USER_AGENT = "xingshi-radar/1.0 (+https://github.com/ye4wzp/xingshi-radar)"
SORTS = ("gain", "rate", "accel", "stars")
WINDOWS = (7, 30, 90)
HIDE_DEFAULT = ("collection",)
HN_TRIGGER = 20  # 峰值前后的 HN 帖子至少这么多分，才当作引爆点（与 app.js 一致）
HN_BADGE = 30    # 窗口期内 HN 帖子达到此分数才在榜单上显示「HN 分数」标记（与 app.js 一致）

_CACHE: dict[tuple[str, str], dict] = {}
_ALL_INDEX: dict[int, dict[str, dict]] = {}
_DATA_VERSION: dict[str, tuple[str | None, str | None]] = {}


def clear_cache() -> None:
    """清空内存缓存（主要用于测试或强制刷新）。"""
    _CACHE.clear()
    _ALL_INDEX.clear()
    _DATA_VERSION.clear()


def _sync_version(name: str, data: dict) -> None:
    """当 index.json 切换到新一天/新版本时，联动失效同一数据源下其余已缓存文件，避免跨日错位。"""
    if name != "index" or not isinstance(data, dict):
        return
    ver = (data.get("last_day"), data.get("updated"))
    prev_ver = _DATA_VERSION.get(DATA)
    if prev_ver is not None and prev_ver != ver:
        for k in [k for k in _CACHE if k[0] == DATA and k[1] != "index"]:
            del _CACHE[k]
        _ALL_INDEX.clear()
    _DATA_VERSION[DATA] = ver


def _load(name: str):
    """按文件 mtime（本地）或 TTL + ETag/Last-Modified（远程，支持 gzip）自动刷新缓存，避免常驻 MCP 进程读到过期数据。"""
    key = (DATA, name)
    entry = _CACHE.get(key)

    if DATA.startswith(("http://", "https://")):
        now = time.monotonic()
        if entry is not None and (now - entry["ts"]) < CACHE_TTL:
            return entry["data"]
        url = f"{DATA.rstrip('/')}/{name}.json"
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        }
        if entry is not None:
            if entry.get("etag"):
                headers["If-None-Match"] = entry["etag"]
            if entry.get("lm"):
                headers["If-Modified-Since"] = entry["lm"]
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                data = json.loads(raw.decode("utf-8"))
                _CACHE[key] = {
                    "ts": now,
                    "etag": r.headers.get("ETag"),
                    "lm": r.headers.get("Last-Modified"),
                    "data": data,
                }
                if name == "all":
                    _ALL_INDEX.clear()
                _sync_version(name, data)
                return data
        except urllib.error.HTTPError as e:
            if e.code == 304 and entry is not None:
                entry["ts"] = now
                return entry["data"]
            raise

    path = Path(DATA) / f"{name}.json"
    mtime = path.stat().st_mtime_ns
    if entry is not None and entry.get("mtime") == mtime:
        return entry["data"]
    data = json.loads(path.read_text(encoding="utf-8"))
    _CACHE[key] = {"mtime": mtime, "data": data}
    if name == "all":
        _ALL_INDEX.clear()
    _sync_version(name, data)
    return data


def index():
    return _load("index")


def mentions():
    """scripts/mentions.py 生成的 Hacker News 讨论；缺失、网络超时或损坏时安全降级为空。"""
    try:
        data = _load("mentions")
        if not isinstance(data, dict) or not isinstance(data.get("repos"), dict):
            return {"repos": {}, "min_gain_90": None}
        return data
    except (FileNotFoundError, urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, gzip.BadGzipFile):
        return {"repos": {}, "min_gain_90": None}


def _hn_cut(window: int) -> str:
    return (date.fromisoformat(index()["last_day"]) - timedelta(days=window - 1)).isoformat()


def _hn_top(name: str, window: int, cut: str | None = None, m_repos: dict | None = None) -> int:
    """窗口期内 HN 帖子的最高分，没有就是 0。"""
    if cut is None:
        cut = _hn_cut(window)
    if m_repos is None:
        m_repos = mentions()["repos"]
    return max((s["points"] for s in m_repos.get(name, []) if s["date"] >= cut), default=0)


def _peak(r):
    """90 天里增星最多的一天，以及前 1 天到后 2 天内 ≥HN_TRIGGER 分的 HN 帖子（可能就是引爆点）。"""
    d = r["daily"]
    last_day = index()["last_day"]
    if not d:
        return {"date": None, "gain": 0, "hn_nearby": []}
    k = max(range(len(d)), key=d.__getitem__)
    if d[k] <= 0:
        return {"date": None, "gain": 0, "hn_nearby": []}
    day = date.fromisoformat(last_day) - timedelta(days=len(d) - 1 - k)
    lo, hi = (day - timedelta(days=1)).isoformat(), (day + timedelta(days=2)).isoformat()
    nearby = [s for s in mentions()["repos"].get(r["name"], []) if lo <= s["date"] <= hi and s["points"] >= HN_TRIGGER]
    return {"date": day.isoformat(), "gain": d[k], "hn_nearby": nearby}


def domains():
    return index()["domains"]


def _repos(domain: str):
    if domain != "all" and domain not in {d["id"] for d in domains()}:
        raise ValueError(f"unknown domain {domain!r}; use 'all' or one of: {', '.join(d['id'] for d in domains())}")
    return _load(domain)["repos"]


def metrics(r, w, shift=0):
    """与 app.js 的 metrics() 相同；shift=1 表示整体往前挪一天，用来算昨天的排名。"""
    d = r["daily"]
    n = len(d)
    end = max(n - shift, 0)
    gain = sum(d[max(end - w, 0):end])
    stars_end = r["stars"] - sum(d[end:n])
    half = min(w, n // 2)  # 90 天窗口只能拿近 45 天对比前 45 天
    cur, prev = sum(d[max(end - half, 0):end]), sum(d[max(end - 2 * half, 0):max(end - half, 0)])
    k = 5 * half  # 平滑项：日均 5 星以下的波动不算加速
    accel = (cur + k) / (prev + k) if k > 0 else 1.0
    return {
        "gain": gain,
        "rate": gain / max(stars_end - gain, 1),
        "accel": accel,
        "accelerating": k > 0 and cur >= k and accel >= 2,
    }


def _row(r, m, rank, rank_change, hn_pts):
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
        "hn_top_points": hn_pts,
    }


def top(
    domain="all",
    window=30,
    sort="gain",
    min_stars=None,
    max_stars=None,
    language=None,
    query=None,
    hide=HIDE_DEFAULT,
    limit=20,
    only_hn=False,
    max_age_days=None,
    active_within_days=None,
):
    """按网页同样的规则筛选排序。hide 里可放 collection / inactive / anomaly；learning 领域不隐藏 collection。"""
    if window not in WINDOWS:
        raise ValueError(f"window must be one of {WINDOWS}")
    if sort not in SORTS:
        raise ValueError(f"sort must be one of {SORTS}")
    if max_age_days is not None and max_age_days < 0:
        raise ValueError("max_age_days must be >= 0")
    if active_within_days is not None and active_within_days < 0:
        raise ValueError("active_within_days must be >= 0")
    if limit is not None and limit < 0:
        raise ValueError("limit must be >= 0")

    hide_set = set(hide or ())
    if domain == "learning":
        hide_set.discard("collection")
    q = (query or "").strip().lower()
    idx = index()
    last_date = date.fromisoformat(idx["last_day"])
    age_cut = (last_date - timedelta(days=max_age_days)).isoformat() if max_age_days is not None else None
    active_cut = (last_date - timedelta(days=active_within_days)).isoformat() if active_within_days is not None else None
    hn_cut = _hn_cut(window)
    m_repos = mentions()["repos"]

    rows = []
    hidden = {}
    for r in _repos(domain):
        if min_stars is not None and r["stars"] < min_stars or max_stars is not None and r["stars"] > max_stars:
            continue
        if language and (r["language"] or "").lower() != language.lower():
            continue
        if age_cut is not None and r["created"] < age_cut:
            continue
        if active_cut is not None and r["pushed"] < active_cut:
            continue
        if q and q not in r["name"].lower() and q not in r["description"].lower() and not any(q in t for t in r["topics"]):
            continue
        hn_pts = _hn_top(r["name"], window, cut=hn_cut, m_repos=m_repos)
        if only_hn and hn_pts < HN_BADGE:
            continue
        h = hide_set & set(r["flags"])
        if h:
            primary = next((f for f in ("anomaly", "collection", "inactive") if f in h), None) or sorted(h)[0]
            hidden[primary] = hidden.get(primary, 0) + 1
            continue
        rows.append((r, metrics(r, window), metrics(r, window, 1), hn_pts))

    key = {"gain": "gain", "rate": "rate", "accel": "accel"}.get(sort)
    if key:
        rows.sort(key=lambda x: (-x[1][key], -x[0]["stars"]))
        prev_rank = {x[0]["name"]: i for i, x in enumerate(sorted(rows, key=lambda x: (-x[2][key], -x[0]["stars"])))}
    else:
        rows.sort(key=lambda x: -x[0]["stars"])
        prev_rank = None

    out = [
        _row(r, m, i + 1, None if prev_rank is None else prev_rank[r["name"]] - i, hn_pts)
        for i, (r, m, _, hn_pts) in enumerate(rows[:limit])
    ]
    return {
        "domain": domain,
        "window_days": window,
        "sort": sort,
        "data_as_of": idx.get("last_day"),
        "matched": len(rows),
        "hidden": hidden,
        "repos": out,
    }


def _find(name: str):
    all_repos = _repos("all")
    key = id(all_repos)
    lookup = _ALL_INDEX.get(key)
    if lookup is None:
        lookup = {r["name"].lower(): r for r in all_repos}
        _ALL_INDEX.clear()
        _ALL_INDEX[key] = lookup
    return lookup.get(name.lower())


def repo(name: str):
    """单个仓库的详情、HN 讨论、增星峰值，以及近 90 天每日增星（从旧到新，最后一天是 data_as_of）。"""
    r = _find(name)
    if r:
        d = r["daily"]
        names = {x["id"]: x["name"] for x in domains()}
        return {
            **{k: r[k] for k in ("name", "description", "language", "stars", "forks", "created", "pushed", "topics", "flags", "flag_notes")},
            "url": f"https://github.com/{r['name']}",
            "domains": [{"id": i, "name": names.get(i, i)} for i in r["domains"]],
            "gain_7d": sum(d[-7:]),
            "gain_30d": sum(d[-30:]),
            "gain_90d": sum(d[-90:]),
            "acceleration_7d": round(metrics(r, 7)["accel"], 2),
            "peak": _peak(r),
            "hn_mentions": mentions()["repos"].get(r["name"], []),
            "data_as_of": index().get("last_day"),
            "daily_stars_90d": d,
        }
    return None


def fmt_pct(rate: float, gain: int | None = None) -> str:
    """与网页 fmtPct() 保持一致：无增星显示 —，增速 >= 1000% 显示倍数 ×N。"""
    if gain == 0:
        return "—"
    if rate >= 10:
        return f"×{round(rate + 1)}"
    p = rate * 100
    return "+" + (f"{round(p)}" if p >= 100 else f"{p:.0f}" if p >= 10 else f"{p:.1f}") + "%"


def compare(names, window=30):
    """几个仓库并排：窗口指标、HN 最高分和 90 天每日增星。找不到的放进 missing（按大小写去重）。"""
    if window not in WINDOWS:
        raise ValueError(f"window must be one of {WINDOWS}")
    hn_cut = _hn_cut(window)
    m_repos = mentions()["repos"]
    found, missing = [], []
    seen: set[str] = set()
    for raw_n in names:
        n = (raw_n or "").strip()
        if not n:
            continue
        key = n.lower()
        if key in seen:
            continue
        seen.add(key)
        r = _find(n)
        if r is None:
            missing.append(n)
            continue
        m = metrics(r, window)
        found.append({
            "name": r["name"],
            "url": f"https://github.com/{r['name']}",
            "description": r["description"],
            "stars": r["stars"],
            "forks": r["forks"],
            "created": r["created"],
            "gain_7d": sum(r["daily"][-7:]),
            "gain_30d": sum(r["daily"][-30:]),
            "gain_90d": sum(r["daily"][-90:]),
            "growth_rate": round(m["rate"], 4),
            "acceleration": round(m["accel"], 2),
            "flags": r["flags"],
            "flag_notes": r["flag_notes"],
            "hn_top_points": _hn_top(r["name"], window, cut=hn_cut, m_repos=m_repos),
            "peak": _peak(r),
            "daily_stars_90d": r["daily"],
        })
    return {"window_days": window, "data_as_of": index().get("last_day"), "repos": found, "missing": missing}


def candidates(domain="finance", top_n=30, min_gain_7d=50, active_days=60, max_stars=None, exclude=None):
    """挑出某领域内近期加速、无异常、活跃的选题候选（learning 领域保留合集）。"""
    if top_n < 0:
        raise ValueError("top_n must be >= 0")
    if min_gain_7d < 0:
        raise ValueError("min_gain_7d must be >= 0")
    if active_days < 0:
        raise ValueError("active_days must be >= 0")
    idx = index()
    domain_name = {d["id"]: d["name"] for d in idx["domains"]}.get(domain, "全部领域" if domain == "all" else domain)
    active_cut = (date.fromisoformat(idx["last_day"]) - timedelta(days=active_days)).isoformat()
    done = {x.lower() for x in (exclude or ())}
    blocked_flags = {"anomaly", "inactive"} if domain == "learning" else {"anomaly", "inactive", "collection"}
    hn_cut = _hn_cut(30)
    m_repos = mentions()["repos"]

    rows = []
    for r in _repos(domain):
        if blocked_flags & set(r["flags"]):
            continue
        if r["name"].lower() in done or r["pushed"] < active_cut:
            continue
        if max_stars is not None and r["stars"] > max_stars:
            continue
        m7 = metrics(r, 7)
        if m7["gain"] < min_gain_7d:
            continue
        score = (math.log10(m7["gain"]) if m7["gain"] >= 1 else 0.0) * m7["accel"]
        rows.append({
            "score": round(score, 2),
            "acceleration_7d": round(m7["accel"], 2),
            "gain_7d": m7["gain"],
            "hn_top_points": _hn_top(r["name"], 30, cut=hn_cut, m_repos=m_repos),
            "repo": r,
        })
    rows.sort(key=lambda x: (-x["score"], -x["repo"]["stars"]))
    return {
        "domain": domain,
        "domain_name": domain_name,
        "data_as_of": idx["last_day"],
        "excluded_count": len(done),
        "candidates": rows[:top_n],
    }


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
    t.add_argument("--only-hn", action="store_true", help=f"仅看窗口期内有 ≥{HN_BADGE} 分 HN 讨论的仓库")
    t.add_argument("--max-age-days", type=int, help="仅看近 N 天内新建的仓库")
    t.add_argument("--active-within-days", type=int, help="仅看近 N 天内有推送的仓库")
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
        res = top(
            args.domain,
            args.window,
            args.sort,
            args.min_stars,
            args.max_stars,
            args.language,
            args.query,
            hide,
            args.limit,
            only_hn=args.only_hn,
            max_age_days=args.max_age_days,
            active_within_days=args.active_within_days,
        )
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=1))
            return
        print(
            f"# {args.domain} · 近 {args.window} 天 · 按 {args.sort} 排序 · 数据截至 {res['data_as_of']} · 匹配 {res['matched']} 个"
            + (f" · 已隐藏 {res['hidden']}" if res["hidden"] else "")
        )
        for r in res["repos"]:
            mv = "" if not r["rank_change"] else (f" ▲{r['rank_change']}" if r["rank_change"] > 0 else f" ▼{-r['rank_change']}")
            tags = " ".join(filter(None, [
                "加速" if r["accelerating"] else "",
                f"HN:{r['hn_top_points']}" if r["hn_top_points"] >= HN_BADGE else "",
                *("⚠异常" for f in r["flags"] if f == "anomaly"),
            ]))
            print(f"{r['rank']:>3}{mv:<6} {r['name']:<45} ★{r['stars']:>7}  +{r['gain']:<6} {fmt_pct(r['growth_rate'], r['gain']):>7}  ×{r['acceleration']:<5} {tags}")
    elif args.cmd == "repo":
        res = repo(args.name)
        print(json.dumps(res, ensure_ascii=False, indent=1) if res else f"{args.name} 不在榜单数据里")
    else:
        res = compare(args.names, args.window)
        print(f"# 对比 · 近 {args.window} 天 · 数据截至 {res['data_as_of']}" + (f" · 找不到 {res['missing']}" if res["missing"] else ""))
        for r in res["repos"]:
            p = r["peak"]
            hn = f" · 峰值附近 HN {max(s['points'] for s in p['hn_nearby'])} 分" if p["hn_nearby"] else ""
            peak_str = f"{p['date']} +{p['gain']}" if p["date"] else "—"
            w_gain = r[f"gain_{args.window}d"]
            print(
                f"{r['name']:<40} ★{r['stars']:>7}  7天 +{r['gain_7d']:<6} 30天 +{r['gain_30d']:<6} 90天 +{r['gain_90d']:<7}"
                f" 增速 {fmt_pct(r['growth_rate'], w_gain)}  ×{r['acceleration']}  峰值 {peak_str}{hn}"
            )


if __name__ == "__main__":
    main()
