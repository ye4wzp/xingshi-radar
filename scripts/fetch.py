#!/usr/bin/env python3
"""按 domains.json 搜索各领域仓库，维护近 90 天每日增星，写入 site/data/。

增量更新：每天用搜索结果里的总星数减去上次存的总星数，得到昨天的增星。
只有新出现的仓库、断更太久的仓库、以及每天轮到校准的 1/7 仓库，才调
GET /repos/{owner}/{repo}/stargazers/history（2026-09 上线）拉精确的每日数据。
旧的 stargazers 列表接口自 2026-06 起只对仓库协作者开放，不能再用。

状态存在 state/repos.json，Actions 里由 data 分支带入带出。
"""
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "site" / "data"
STATE = ROOT / "state" / "repos.json"
API = "https://api.github.com"
TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
DAYS = 90
DAY = 86400
TRENDING_KEEP = 7  # 官方热榜收录近 7 天上过 Trending 的仓库，避免榜单每天变动导致仓库闪进闪出
RECHECK = 7  # 每个仓库每 7 天用 history 接口校准一次；断更超过 7 天也整段重拉
BUDGET = int(os.environ.get("HISTORY_BUDGET", 4000))  # 单次运行最多调多少次 history 接口
MAX_DESC = 350  # GitHub 网页上的描述上限；超长的基本是堆关键词的垃圾仓库
COLLECTION_TOPICS = {
    "awesome", "awesome-list", "awesome-lists", "curated-list", "tutorial", "tutorials", "roadmap",
    "interview", "interview-questions", "cheatsheet", "book", "books", "courses", "learning-resources",
}


def get(path, params=None):
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    for attempt in range(6):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")
            if e.code in (403, 429) and ("rate limit" in body.lower() or e.headers.get("Retry-After")):
                if e.headers.get("Retry-After"):
                    wait = int(e.headers["Retry-After"])
                elif e.headers.get("X-RateLimit-Remaining") == "0":
                    wait = int(e.headers.get("X-RateLimit-Reset", 0)) - int(time.time())
                else:
                    wait = 60
                wait = max(wait, 1) + 1
                print(f"  rate limited, sleep {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue
            if e.code in (404, 409, 451):
                return None
            if e.code >= 500:
                time.sleep(2 ** attempt)
                continue
            raise RuntimeError(f"{e.code} {url}: {body[:200]}")
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException):
            time.sleep(2 ** attempt)
    raise RuntimeError(f"gave up: {url}")


def search(query, min_stars):
    """一条搜索最多返回 1000 个结果（GitHub 限制）。"""
    q = f"{query} stars:>={min_stars} archived:false"
    items = []
    for page in range(1, 11):
        t = time.time()
        res = get("/search/repositories", {"q": q, "sort": "stars", "order": "desc", "per_page": 100, "page": page})
        batch = (res or {}).get("items", [])
        items += batch
        if len(batch) < 100:
            break
        time.sleep(max(0, 2.05 - (time.time() - t)))  # 搜索接口 30 次/分钟
    time.sleep(max(0, 2.05 - (time.time() - t)))
    return items


def expand_dates(query, now):
    """把 {date-90} 这类占位符换成 90 天前的日期（UTC）。"""
    return re.sub(r"\{date-(\d+)\}", lambda m: date.fromtimestamp(now - int(m.group(1)) * DAY).isoformat(), query)


def repo_info(full_name):
    try:
        return get(f"/repos/{full_name}")
    except RuntimeError as e:
        print(f"  skip {full_name}: {e}", file=sys.stderr)
        return None


def trending_repos(languages):
    """GitHub 官方 Trending（日/周/月 × 指定语言，空字符串表示全部语言）。页面结构变了就告警并返回空，不影响其他领域。"""
    names = []
    for lang in languages:
        for since in ("daily", "weekly", "monthly"):
            path = f"/trending/{urllib.parse.quote(lang)}" if lang else "/trending"
            req = urllib.request.Request(f"https://github.com{path}?since={since}", headers={"User-Agent": "Mozilla/5.0"})
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    html = r.read().decode()
            except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as e:
                print(f"  trending {path}?since={since}: {e}", file=sys.stderr)
                continue
            names += re.findall(r'href="/([\w.-]+/[\w.-]+)/stargazers"', html)
            time.sleep(1)
    names = list(dict.fromkeys(names))
    if not names:
        print("  warning: no repos parsed from GitHub Trending (page layout changed?)", file=sys.stderr)
    with ThreadPoolExecutor(8) as ex:
        return [r for r in ex.map(repo_info, names) if r]


def keyword_pattern(keywords):
    """英文关键词按整词匹配，中文按子串匹配。"""
    parts = [rf"\b{re.escape(k)}\b" if k.isascii() else re.escape(k) for k in keywords]
    return re.compile("|".join(parts), re.I)


def accepts(d, r):
    return (r["full_name"].lower() not in {x.lower() for x in d.get("exclude", [])}
            and not r.get("archived")
            and len(r.get("description") or "") <= MAX_DESC
            and not set(d.get("exclude_topics", [])) & set(r.get("topics", [])))


def daily_stars(full_name, last_day):
    """返回长度 DAYS 的列表，从旧到新，最后一项是 last_day（UTC 日序号）。"""
    try:
        weeks = get(f"/repos/{full_name}/stargazers/history", {"per_page": DAYS // 7 + 2})
    except RuntimeError as e:
        print(f"  skip {full_name}: {e}", file=sys.stderr)
        return None
    if weeks is None:
        return None
    by_day = {}
    for w in weeks:
        for i, n in enumerate(w["days"]):
            by_day[w["week"] // DAY + i] = n
    return [by_day.get(last_day - DAYS + 1 + k, 0) for k in range(DAYS)]


def roll(prev, gap, stars_now):
    """用总星数差值把上次的 daily 往后推 gap 天。差值是净增（取消点星会抵扣），由定期校准纠正。"""
    gain = max(stars_now - prev["stars"], 0)
    split = [gain // gap] * gap
    split[-1] += gain - sum(split)
    return (prev["daily"] + split)[-DAYS:]


def flags(m, last_day):
    """页面和选题导出共用的标记：collection 合集/教程，inactive 半年没推送，anomaly 异常增长（疑似刷星）。"""
    out, notes = [], []
    if m["name"].split("/")[1].lower().startswith("awesome") or COLLECTION_TOPICS & set(m["topics"]):
        out.append("collection")
    if m["pushed"] < date.fromtimestamp((last_day - 180) * DAY).isoformat():
        out.append("inactive")
    g30 = sum(m["daily"][-30:])
    if g30 >= 500:
        last30 = m["daily"][-30:]
        peak = max(last30)
        peak_day = date.fromtimestamp((last_day - 29 + last30.index(peak)) * DAY)
        launch = (peak_day - date.fromisoformat(m["created"])).days <= 14  # 上线头两周的爆发是正常的
        if peak / g30 > 0.6 and not launch:
            notes.append(f"单日增星占近 30 天的 {peak / g30:.0%}")
        if m["stars"] >= 1000 and m["forks"] / m["stars"] < 0.01:
            notes.append(f"fork 数仅为星数的 {m['forks'] / m['stars']:.1%}")
    if notes:
        out.append("anomaly")
    return out, notes


def main():
    config = json.loads((ROOT / "domains.json").read_text())
    now = time.time()
    last_day = int(now // DAY) - 1  # 只统计到昨天（UTC），当天不完整
    state = json.loads(STATE.read_text()) if STATE.exists() else {"day": None, "repos": {}}
    gap = last_day - state["day"] if state["day"] is not None else None
    print(f"state: {len(state['repos'])} repos, gap {gap} day(s)", file=sys.stderr)

    domain_repos = {}
    raw = {}
    trending_seen = state.get("trending_seen", {})
    for d in config["domains"]:
        if d.get("source") == "trending":
            items = trending_repos(d["languages"])
            for r in items:
                trending_seen[r["full_name"]] = last_day
            trending_seen = {n: day for n, day in trending_seen.items() if last_day - day < TRENDING_KEEP}
            earlier = [n for n in trending_seen if n not in {r["full_name"] for r in items}]
            with ThreadPoolExecutor(8) as ex:
                items += [r for r in ex.map(repo_info, earlier) if r]
            print(f"[{d['id']}] GitHub Trending: {len(items) - len(earlier)} today + {len(earlier)} from the last {TRENDING_KEEP} days", file=sys.stderr)
        else:
            items = []
            for q in d["queries"]:
                q = expand_dates(q, now)
                batch = search(q, d["min_stars"])
                print(f"[{d['id']}] {q}: {len(batch)}", file=sys.stderr)
                items += batch
        found = [r for r in items if r["stargazers_count"] >= d["min_stars"] and accepts(d, r)]
        domain_repos[d["id"]] = list(dict.fromkeys(r["full_name"] for r in found))
        raw.update((r["full_name"], r) for r in found)

    # 雷达来源（官方热榜、新秀）里的仓库常常没打 topic，按名称和描述里的关键词补进主题领域
    radar = {n for d in config["domains"] if d.get("radar") for n in domain_repos[d["id"]]}
    for d in config["domains"]:
        if not d.get("keywords"):
            continue
        pat = keyword_pattern(d["keywords"])
        have = set(domain_repos[d["id"]])
        added = sorted(n for n in radar - have
                       if raw[n]["stargazers_count"] >= d["min_stars"] and accepts(d, raw[n])
                       and pat.search(f"{n} {raw[n].get('description') or ''}"))
        if added:
            domain_repos[d["id"]] += added
            print(f"[{d['id']}] +{len(added)} by keywords", file=sys.stderr)

    meta = {}
    for name in dict.fromkeys(n for ids in domain_repos.values() for n in ids):
        r = raw[name]
        meta[name] = {
            "name": name,
            "description": (r.get("description") or "").strip(),
            "language": r.get("language"),
            "stars": r["stargazers_count"],
            "forks": r["forks_count"],
            "created": r["created_at"][:10],
            "pushed": r["pushed_at"][:10],
            "topics": r.get("topics", [])[:12],
        }

    # 要调 history 接口的：新出现的 > 断更太久的 > 今天轮到校准的
    todo = []
    for name in meta:
        prev = state["repos"].get(name)
        if prev is None:
            todo.append((0, name))
        elif gap is None or gap > RECHECK:
            todo.append((1, name))
        elif zlib.crc32(name.encode()) % RECHECK == last_day % RECHECK:
            todo.append((2, name))
    todo = [n for _, n in sorted(todo)]
    if len(todo) > BUDGET:
        print(f"history budget {BUDGET} < {len(todo)} needed; the rest waits for the next run", file=sys.stderr)
        todo = todo[:BUDGET]
    print(f"fetching star history for {len(todo)} of {len(meta)} repos", file=sys.stderr)
    fetched = {}
    with ThreadPoolExecutor(12) as ex:
        for i, (name, daily) in enumerate(zip(todo, ex.map(lambda n: daily_stars(n, last_day), todo)), 1):
            fetched[name] = daily
            if i % 200 == 0:
                print(f"  {i}/{len(todo)}", file=sys.stderr)

    new_state = {"day": last_day, "repos": {}, "trending_seen": trending_seen}
    drift = []  # 当天被校准的仓库：差值推算 vs history 精确值，用来监控增量算法的误差
    for name, m in meta.items():
        prev = state["repos"].get(name)
        base = m["stars"]
        if fetched.get(name) is not None:
            daily = fetched[name]
            if prev is not None and gap and 0 < gap <= RECHECK:
                drift.append((sum(roll(prev, gap, m["stars"])[-gap:]), sum(daily[-gap:])))
        elif prev is None:
            continue  # 还没有历史数据，下次运行再补
        elif gap == 0:
            daily, base = prev["daily"], prev["stars"]  # 同一天重复运行：差值留到下次
        else:
            daily = roll(prev, gap, m["stars"])
        m["daily"] = daily
        m["flags"], m["flag_notes"] = flags(m, last_day)
        new_state["repos"][name] = {"stars": base, "daily": daily}

    if drift:
        est, real = sum(e for e, _ in drift), sum(r for _, r in drift)
        errs = sorted(abs(e - r) / r for e, r in drift if r >= 20)
        median = f"{errs[len(errs) // 2]:.1%}" if errs else "n/a"
        print(f"drift check: {len(drift)} repos, estimated {est} vs history {real} stars "
              f"({est / max(real, 1) - 1:+.1%}), median per-repo error {median} (repos with >=20 stars/period)", file=sys.stderr)

    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(new_state, separators=(",", ":")))
    OUT.mkdir(parents=True, exist_ok=True)
    index = {
        "updated": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
        "last_day": datetime.fromtimestamp(last_day * DAY, timezone.utc).date().isoformat(),
        "days": DAYS,
        "repos": len(new_state["repos"]),
        "domains": [],
    }
    for d in config["domains"]:
        for n in domain_repos[d["id"]]:
            meta[n].setdefault("domains", []).append(d["id"])
    for d in config["domains"]:
        repos = [meta[n] for n in domain_repos[d["id"]] if "daily" in meta[n]]
        repos.sort(key=lambda r: -r["stars"])
        (OUT / f"{d['id']}.json").write_text(json.dumps({"repos": repos}, ensure_ascii=False, separators=(",", ":")))
        index["domains"].append({
            "id": d["id"], "group": d["group"], "name": d["name"], "description": d["description"],
            "min_stars": d["min_stars"], "count": len(repos),
        })
        print(f"[{d['id']}] {len(repos)} repos written", file=sys.stderr)
    every = sorted((m for m in meta.values() if "daily" in m), key=lambda r: -r["stars"])
    (OUT / "all.json").write_text(json.dumps({"repos": every}, ensure_ascii=False, separators=(",", ":")))
    (OUT / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
