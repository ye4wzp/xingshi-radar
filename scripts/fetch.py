#!/usr/bin/env python3
"""按 domains.json 搜索各领域仓库，维护近 90 天每日增星，写入 site/data/。

增量更新：每天用搜索结果里的总星数减去上次存的总星数，得到昨天的增星。
只有新出现的仓库、断更太久的仓库、以及轮到校准的 1/7 仓库，才调
GET /repos/{owner}/{repo}/stargazers/history（2026-09 上线）拉精确的每日数据。
旧的 stargazers 列表接口自 2026-06 起只对仓库协作者开放，不能再用。

状态存在 state/repos.json，Actions 里由 data 分支带入带出。
"""
from __future__ import annotations

import http.client
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "site" / "data"
STATE = ROOT / "state" / "repos.json"
API = "https://api.github.com"
API_HOST = "api.github.com"
TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
USER_AGENT = "xingshi-radar/1.0 (+https://github.com/ye4wzp/xingshi-radar)"
DAYS = 90
DAY = 86400
TRENDING_KEEP = 7  # 官方热榜收录近 7 天上过 Trending 的仓库，避免榜单每天变动导致仓库闪进闪出
RECHECK = 7  # 每个仓库每 7 天用 history 接口校准一次；断更超过 7 天也整段重拉
BUDGET = int(os.environ.get("HISTORY_BUDGET", 4000))  # 单次运行最多调多少次 history 接口
# UTC 零点后前 N 小时内，GitHub /stargazers/history 对昨天（last_day）的聚合通常尚有 ~27% 延迟；
# 在此窗口内校准只覆盖已定稿的 daily[:-1]，last_day 沿用总星差值以消除校准日人为凹坑。
HISTORY_LAG_HOURS = int(os.environ.get("HISTORY_LAG_HOURS", 10))
MAX_DESC = 350  # GitHub 网页上的描述上限；超长的基本是堆关键词的垃圾仓库
MAX_SEARCH_SPLITS = 4
COLLECTION_TOPICS = {
    "awesome", "awesome-list", "awesome-lists", "curated-list", "tutorial", "tutorials", "roadmap",
    "interview", "interview-questions", "cheatsheet", "book", "books", "courses", "learning-resources",
}

_RATE_LOCK = threading.Lock()
_RATE_UNTIL = 0.0
_TLS = threading.local()
_USE_KEEPALIVE = not urllib.request.getproxies()


def utc_date(ts: float) -> date:
    return datetime.fromtimestamp(ts, timezone.utc).date()


def day_to_date(day_num: int) -> date:
    return datetime.fromtimestamp(day_num * DAY, timezone.utc).date()


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _wait_rate_limit() -> None:
    while True:
        with _RATE_LOCK:
            wait = _RATE_UNTIL - time.monotonic()
        if wait <= 0:
            return
        time.sleep(min(wait, 30.0))


def _signal_rate_limit(wait_secs: int) -> None:
    global _RATE_UNTIL
    until = time.monotonic() + wait_secs
    with _RATE_LOCK:
        if until > _RATE_UNTIL:
            _RATE_UNTIL = until
            print(f"  rate limited, pausing all workers for {wait_secs}s", file=sys.stderr)


def _close_conn() -> None:
    conn = getattr(_TLS, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except OSError:
            pass
        _TLS.conn = None


def _request_raw(path_and_query: str, headers: dict[str, str]):
    """直连环境复用 thread-local Keep-Alive HTTPSConnection；配置代理时自动走 urllib。"""
    if _USE_KEEPALIVE:
        conn = getattr(_TLS, "conn", None)
        if conn is None:
            conn = http.client.HTTPSConnection(API_HOST, timeout=30)
            _TLS.conn = conn
        try:
            conn.request("GET", path_and_query, headers=headers)
            resp = conn.getresponse()
            body = resp.read()
            return resp.status, dict(resp.getheaders()), body
        except (http.client.HTTPException, OSError):
            _close_conn()
            raise
    req = urllib.request.Request(API + path_and_query, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, dict(r.headers.items()), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers.items()), e.read()


def _header(headers: dict[str, str], name: str) -> str | None:
    low = name.lower()
    for k, v in headers.items():
        if k.lower() == low:
            return v
    return None


def get(path, params=None):
    current_path_q = path + ("?" + urllib.parse.urlencode(params) if params else "")
    url = API + current_path_q
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": USER_AGENT,
    }
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"

    err_attempts = 0
    rl_attempts = 0
    redirects = 0
    while err_attempts < 6 and rl_attempts < 12:
        _wait_rate_limit()
        try:
            status, resp_headers, raw_body = _request_raw(current_path_q, headers)
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, http.client.HTTPException):
            err_attempts += 1
            time.sleep(min(2 ** err_attempts, 30))
            continue

        if status in (301, 302, 307, 308):
            loc = _header(resp_headers, "Location")
            if loc and redirects < 3:
                resolved = urllib.parse.urljoin(API + current_path_q, loc)
                parsed = urllib.parse.urlsplit(resolved)
                if parsed.scheme == "https" and parsed.hostname == API_HOST:
                    current_path_q = parsed.path + ("?" + parsed.query if parsed.query else "")
                    url = API + current_path_q
                    redirects += 1
                    continue

        if status == 202:
            # GitHub 统计接口异步生成缓存时返回 202 Accepted，退避重试；耗尽后走失败保护
            err_attempts += 1
            retry_after = _header(resp_headers, "Retry-After")
            wait = int(retry_after) if retry_after and retry_after.isdigit() else min(2 * err_attempts, 15)
            time.sleep(max(wait, 1))
            continue

        if 200 <= status < 300:
            try:
                return json.loads(raw_body)
            except json.JSONDecodeError:
                err_attempts += 1
                time.sleep(min(2 ** err_attempts, 30))
                continue

        body = raw_body.decode(errors="replace")
        retry_after = _header(resp_headers, "Retry-After")
        remaining = _header(resp_headers, "X-RateLimit-Remaining")
        reset_at = _header(resp_headers, "X-RateLimit-Reset")

        if status in (403, 429) and ("rate limit" in body.lower() or retry_after or remaining == "0"):
            rl_attempts += 1
            if retry_after and retry_after.isdigit():
                wait = int(retry_after)
            elif remaining == "0" and reset_at and reset_at.isdigit():
                wait = int(reset_at) - int(time.time())
            else:
                wait = 60
            wait = max(wait, 1) + 2
            _signal_rate_limit(wait)
            continue

        if status in (404, 409, 451):
            return None
        if status >= 500:
            err_attempts += 1
            time.sleep(min(2 ** err_attempts, 30))
            continue
        raise RuntimeError(f"{status} {url}: {body[:200]}")

    raise RuntimeError(f"gave up: {url}")


def _search_once(q):
    items = []
    total_count = 0
    for page in range(1, 11):
        t = time.time()
        res = get("/search/repositories", {"q": q, "sort": "stars", "order": "desc", "per_page": 100, "page": page})
        if res is None:
            if page == 1:
                print(f"  warning: search returned empty/None for {q!r}", file=sys.stderr)
            break
        if page == 1:
            total_count = res.get("total_count", 0)
        batch = res.get("items", [])
        items += batch
        if len(batch) < 100:
            time.sleep(max(0, 2.05 - (time.time() - t)))
            break
        time.sleep(max(0, 2.05 - (time.time() - t)))  # 搜索接口 30 次/分钟
    return items, total_count


def search(query, min_stars, max_stars=None, depth=0):
    """搜索仓库；超过 GitHub 单次 1000 条上限时按星数区间自动拆分补全。"""
    if "stars:" in query:
        q = f"{query} archived:false"
    elif max_stars is not None:
        q = f"{query} stars:{min_stars}..{max_stars} archived:false"
    else:
        q = f"{query} stars:>={min_stars} archived:false"

    items, total_count = _search_once(q)
    if total_count > 1000 and items and "stars:" not in query:
        lowest = items[-1]["stargazers_count"]
        can_split = depth < MAX_SEARCH_SPLITS and lowest > min_stars and (max_stars is None or lowest < max_stars)
        if can_split:
            print(f"  search cap hit ({total_count} > 1000, got {len(items)}) for {q!r}; splitting <= {lowest}★", file=sys.stderr)
            more = search(query, min_stars, max_stars=lowest, depth=depth + 1)
            seen = {r["full_name"] for r in items}
            items.extend(r for r in more if r["full_name"] not in seen)
        else:
            print(f"  warning: search cap hit ({total_count} > 1000, got {len(items)}) for {q!r}, truncated", file=sys.stderr)
    return items


def expand_dates(query, now):
    """把 {date-90} 这类占位符换成 90 天前的日期（UTC）。"""
    return re.sub(r"\{date-(\d+)\}", lambda m: utc_date(now - int(m.group(1)) * DAY).isoformat(), query)


def repo_info_status(full_name) -> tuple[dict | None, bool]:
    """查询单个仓库元信息，返回 (info_or_none, is_transient_error)。"""
    try:
        return get(f"/repos/{full_name}"), False
    except RuntimeError as e:
        print(f"  skip {full_name}: {e}", file=sys.stderr)
        return None, True


def repo_info(full_name):
    return repo_info_status(full_name)[0]


def _fetch_html(url: str, attempts: int = 3) -> str | None:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html"})
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, http.client.HTTPException) as e:
            if attempt == attempts - 1:
                print(f"  trending {url}: {e}", file=sys.stderr)
                return None
            time.sleep(2 ** attempt)
    return None


def fetch_trending(languages) -> tuple[list[str], int]:
    """抓 GitHub 官方 Trending（日/周/月 × 指定语言，空字符串表示全部语言），返回 (去重仓库名列表, 成功页面数)。"""
    names = []
    ok_pages = 0
    for lang in languages:
        for since in ("daily", "weekly", "monthly"):
            path = f"/trending/{urllib.parse.quote(lang)}" if lang else "/trending"
            html = _fetch_html(f"https://github.com{path}?since={since}")
            if html is not None:
                ok_pages += 1
                names += re.findall(r'href="/([\w.-]+/[\w.-]+)/stargazers"', html)
            time.sleep(1)
    names = list(dict.fromkeys(names))
    if not names:
        if ok_pages == 0:
            print("  warning: all GitHub Trending requests failed (network error)", file=sys.stderr)
        else:
            print("  warning: no repos parsed from GitHub Trending (page layout changed?)", file=sys.stderr)
    return names, ok_pages


def trending_names(languages):
    """兼容接口：仅返回去重后的仓库名列表。"""
    return fetch_trending(languages)[0]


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
    """返回长度 DAYS 的列表，从旧到新，最后一项是 last_day（UTC 日序号）；异常或结构不合法返回 None。"""
    try:
        weeks = get(f"/repos/{full_name}/stargazers/history", {"per_page": DAYS // 7 + 2})
    except RuntimeError as e:
        print(f"  skip {full_name}: {e}", file=sys.stderr)
        return None
    if weeks is None:
        return None
    if not isinstance(weeks, list):
        print(f"  skip {full_name}: unexpected stargazers/history payload type {type(weeks).__name__}", file=sys.stderr)
        return None
    by_day = {}
    for w in weeks:
        if not isinstance(w, dict):
            print(f"  skip {full_name}: unexpected stargazers/history item {type(w).__name__}", file=sys.stderr)
            return None
        wk = w.get("week")
        days_arr = w.get("days")
        if (
            not isinstance(wk, int)
            or isinstance(wk, bool)
            or not isinstance(days_arr, list)
            or not all(isinstance(n, int) and not isinstance(n, bool) for n in days_arr)
        ):
            print(f"  skip {full_name}: malformed stargazers/history week entry", file=sys.stderr)
            return None
        for i, n in enumerate(days_arr):
            by_day[wk // DAY + i] = n
    return [by_day.get(last_day - DAYS + 1 + k, 0) for k in range(DAYS)]


def _normalize_gain(raw_gain: int, gap: int, elapsed_secs: float | None) -> int:
    """按实际采样时长把总星差值归一化到 gap 个 24h，避免跨日重复运行或 cron 抖动导致估偏。"""
    if raw_gain <= 0 or not elapsed_secs or elapsed_secs <= 0 or gap <= 0:
        return max(raw_gain, 0)
    expected = gap * DAY
    scale = max(0.25, min(4.0, expected / elapsed_secs))
    return max(round(raw_gain * scale), 0)


def roll(prev, gap, stars_now, elapsed_secs: float | None = None):
    """用总星数差值把上次的 daily 往后推 gap 天。差值是净增（取消点星会抵扣），由定期校准纠正。"""
    gain = _normalize_gain(max(stars_now - prev["stars"], 0), gap, elapsed_secs)
    split = [gain // gap] * gap
    split[-1] += gain - sum(split)
    return (prev["daily"] + split)[-DAYS:]


def merge_calibrated_daily(hist, prev, gap, stars_now, history_lagging, elapsed_secs: float | None = None):
    """合并校准拉回的 history 与最新一日增星。

    当脚本在 UTC 零点后数小时内运行时，GitHub 的 /stargazers/history 对 last_day 尚未聚合完整，
    用总星差值扣除已定稿的中间天数来推算 last_day，避免校准日出现 ~27% 人为凹坑。
    """
    if not history_lagging or prev is None or not gap or gap <= 0 or gap > RECHECK:
        return hist
    total_est = _normalize_gain(max(stars_now - prev["stars"], 0), gap, elapsed_secs)
    finalized_mid = sum(hist[-gap:-1]) if gap > 1 else 0
    last_est = max(total_est - finalized_mid, 0)
    return hist[:-1] + [last_est]


def flags(m, last_day):
    """页面和选题导出共用的标记：collection 合集/教程，inactive 半年没推送，anomaly 异常增长（疑似刷星）。"""
    out, notes = [], []
    if m["name"].split("/")[1].lower().startswith("awesome") or COLLECTION_TOPICS & set(m["topics"]):
        out.append("collection")
    if m["pushed"] < day_to_date(last_day - 180).isoformat():
        out.append("inactive")

    daily = m["daily"]
    g30 = sum(daily[-30:])
    g90 = sum(daily)
    if g30 >= 500:
        last30 = daily[-30:]
        peak = max(last30)
        peak_day = day_to_date(last_day - 29 + last30.index(peak))
        launch = (peak_day - date.fromisoformat(m["created"])).days <= 14  # 上线头两周的爆发是正常的
        if peak / g30 > 0.6 and not launch:
            notes.append(f"单日增星占近 30 天的 {peak / g30:.0%}")
    if g90 >= 500:
        if m["stars"] >= 1000 and m["forks"] / m["stars"] < 0.01:
            notes.append(f"fork 数仅为星数的 {m['forks'] / m['stars']:.1%}")
        if m["stars"] > 0 and g90 > m["stars"] * 1.15:
            notes.append(f"近 90 天累计增星（{g90:,}）高于当前总星数，疑似大量掉星或清理刷星")
    if notes:
        out.append("anomaly")
    return out, notes


def apply_owner_anomaly(meta):
    """同一账号下有 >=3 个仓库触发异常标记时，关联标记该账号下其余低 fork 率暴涨仓库。"""
    owner_hits = Counter(
        m["name"].split("/")[0].lower()
        for m in meta.values()
        if "anomaly" in m.get("flags", ())
    )
    bad_owners = {owner for owner, cnt in owner_hits.items() if cnt >= 3}
    if not bad_owners:
        return
    for m in meta.values():
        if "daily" not in m or "anomaly" in m["flags"]:
            continue
        owner = m["name"].split("/")[0].lower()
        if owner in bad_owners and sum(m["daily"]) >= 500 and m["forks"] / max(m["stars"], 1) < 0.03:
            m["flags"].append("anomaly")
            m["flag_notes"].append("同账号下多个仓库存在异常增长")


def select_todo(meta, state_repos, last_day, gap):
    """选出本轮需要调 history 接口的仓库：新仓库 > 断更超 RECHECK 天 > 最久未校准。"""
    todo = []
    for name in meta:
        prev = state_repos.get(name)
        if prev is None:
            todo.append((0, 0, name))
        elif gap is None or gap > RECHECK:
            todo.append((1, 0, name))
        elif "chk" in prev:
            if last_day - prev["chk"] >= RECHECK:
                todo.append((2, prev["chk"], name))
        elif zlib.crc32(name.encode()) % RECHECK == last_day % RECHECK:
            # 兼容尚未记录 chk 的旧状态文件，按哈希分摊 7 天平滑过渡
            todo.append((2, last_day - RECHECK, name))
    todo.sort()
    return [n for _, _, n in todo]


def main():
    config = json.loads((ROOT / "domains.json").read_text(encoding="utf-8"))
    now = time.time()
    last_day = int(now // DAY) - 1  # 只统计到昨天（UTC），当天不完整
    history_lagging = (now % DAY) < HISTORY_LAG_HOURS * 3600
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {"day": None, "repos": {}}
    gap = last_day - state["day"] if state["day"] is not None else None
    print(f"state: {len(state['repos'])} repos, gap {gap} day(s), history_lagging={history_lagging}", file=sys.stderr)

    domain_repos = {}
    raw = {}
    trending_seen = dict(state.get("trending_seen", {}))
    trending_domains = []

    # 先跑所有搜索型领域，再跑官方热榜：已在 raw 里的仓库无需重复调 /repos/{owner}/{repo}
    for d in config["domains"]:
        if d.get("source") == "trending":
            trending_domains.append(d)
            continue
        items = []
        for q in d["queries"]:
            q = expand_dates(q, now)
            batch = search(q, d["min_stars"])
            print(f"[{d['id']}] {q}: {len(batch)}", file=sys.stderr)
            items += batch
        found = [r for r in items if r["stargazers_count"] >= d["min_stars"] and accepts(d, r)]
        domain_repos[d["id"]] = list(dict.fromkeys(r["full_name"] for r in found))
        raw.update((r["full_name"], r) for r in found)

    transient_missing: set[str] = set()
    for d in trending_domains:
        today_names, ok_pages = fetch_trending(d["languages"])
        for n in today_names:
            trending_seen[n] = last_day
        if ok_pages > 0:
            trending_seen = {n: day for n, day in trending_seen.items() if last_day - day < TRENDING_KEEP}
        else:
            print(f"[{d['id']}] warning: keeping existing trending_seen ({len(trending_seen)} repos) due to fetch failure", file=sys.stderr)
        earlier_names = [n for n in trending_seen if n not in set(today_names)]
        all_names = today_names + earlier_names
        need_fetch = [n for n in all_names if n not in raw]
        reused = len(all_names) - len(need_fetch)
        fetched_info = {}
        if need_fetch:
            with ThreadPoolExecutor(8) as ex:
                for n, (info, is_transient) in zip(need_fetch, ex.map(repo_info_status, need_fetch)):
                    if info:
                        fetched_info[n] = info
                    elif is_transient:
                        transient_missing.add(n)
        today_ok = sum(1 for n in today_names if n in raw or n in fetched_info)
        earlier_ok = sum(1 for n in earlier_names if n in raw or n in fetched_info)
        items = [raw[n] if n in raw else fetched_info[n] for n in all_names if n in raw or n in fetched_info]
        print(
            f"[{d['id']}] GitHub Trending: {today_ok}/{len(today_names)} today + "
            f"{earlier_ok}/{len(earlier_names)} from last {TRENDING_KEEP}d ({reused} reused from search)",
            file=sys.stderr,
        )
        found = [r for r in items if r["stargazers_count"] >= d["min_stars"] and accepts(d, r)]
        domain_repos[d["id"]] = list(dict.fromkeys(r["full_name"] for r in found))
        raw.update((r["full_name"], r) for r in found)

    # 雷达来源（官方热榜、新秀）里的仓库常常没打 topic，按名称和描述里的关键词补进主题领域
    radar = {n for d in config["domains"] if d.get("radar") for n in domain_repos[d["id"]]}
    for d in config["domains"]:
        if not d.get("keywords"):
            continue
        pat = keyword_pattern(d["keywords"])
        ex_pat = keyword_pattern(d["exclude_keywords"]) if d.get("exclude_keywords") else None
        have = set(domain_repos[d["id"]])
        added = []
        for n in sorted(radar - have):
            r = raw[n]
            if r["stargazers_count"] < d["min_stars"] or not accepts(d, r):
                continue
            text = f"{n} {r.get('description') or ''}"
            if pat.search(text) and not (ex_pat and ex_pat.search(text)):
                added.append(n)
        if added:
            domain_repos[d["id"]] += added
            print(f"[{d['id']}] +{len(added)} by keywords", file=sys.stderr)

    meta = {}
    for d in config["domains"]:
        for name in domain_repos[d["id"]]:
            if name in meta:
                continue
            r = raw[name]
            meta[name] = {
                "name": name,
                "description": (r.get("description") or "").strip(),
                "language": r.get("language"),
                "stars": r["stargazers_count"],
                "forks": r["forks_count"],
                "created": (r.get("created_at") or "")[:10],
                "pushed": (r.get("pushed_at") or r.get("created_at") or "")[:10],
                "topics": r.get("topics", [])[:12],
            }

    todo = select_todo(meta, state["repos"], last_day, gap)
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

    now_ts = int(now)
    state_ts = state.get("ts")
    new_state = {"day": last_day, "ts": now_ts, "repos": {}, "trending_seen": trending_seen}
    drift = []  # 对比已定稿日期：上一周期差值滚动估计 vs history 精确值
    for name, m in meta.items():
        prev = state["repos"].get(name)
        base = m["stars"]
        base_ts = now_ts
        chk = prev.get("chk") if prev else None
        prev_ts = (prev.get("ts") if prev else None) or state_ts
        elapsed_secs = (now_ts - prev_ts) if (prev_ts and now_ts > prev_ts) else None
        if fetched.get(name) is not None:
            hist = fetched[name]
            daily = merge_calibrated_daily(hist, prev, gap, m["stars"], history_lagging, elapsed_secs=elapsed_secs)
            chk = last_day
            if prev is not None and gap and 0 < gap <= RECHECK:
                # 只对比已定稿的日期（扣除可能尚未聚合完整的 last_day）
                span = RECHECK - 1
                if history_lagging and gap + span <= DAYS:
                    est_val = sum(prev["daily"][-span:])
                    real_val = sum(hist[-(gap + span):-gap])
                    drift.append((est_val, real_val))
                elif not history_lagging:
                    drift.append((sum(roll(prev, gap, m["stars"], elapsed_secs=elapsed_secs)[-gap:]), sum(hist[-gap:])))
        elif prev is None:
            continue  # 还没有历史数据，下次运行再补
        elif gap == 0:
            daily, base = prev["daily"], prev["stars"]  # 同一天重复运行：保留原基准星数及原采样时间戳
            base_ts = prev_ts
        else:
            daily = roll(prev, gap, m["stars"], elapsed_secs=elapsed_secs)
        m["daily"] = daily
        m["flags"], m["flag_notes"] = flags(m, last_day)
        entry = {"stars": base, "daily": daily}
        if chk is not None:
            entry["chk"] = chk
        if base_ts is not None and base_ts != now_ts:
            entry["ts"] = base_ts
        new_state["repos"][name] = entry

    apply_owner_anomaly(meta)

    preserved = 0
    for n in transient_missing:
        if n not in new_state["repos"] and n in state["repos"]:
            # 下次恢复访问时强制用 history 接口重新校准，避免跳过当天后 daily 错位
            prev_entry = dict(state["repos"][n])
            prev_entry["chk"] = 0
            if "ts" not in prev_entry and state_ts is not None:
                prev_entry["ts"] = state_ts
            new_state["repos"][n] = prev_entry
            preserved += 1
    if preserved:
        print(f"preserved {preserved} repo state(s) after transient repo_info failure", file=sys.stderr)

    if drift:
        est, real = sum(e for e, _ in drift), sum(r for _, r in drift)
        errs = sorted(abs(e - r) / r for e, r in drift if r >= 20)
        median = f"{errs[len(errs) // 2]:.1%}" if errs else "n/a"
        label = f"finalized {RECHECK - 1}d" if history_lagging else f"{gap}d"
        print(
            f"drift check ({label}): {len(drift)} repos, estimated {est} vs history {real} stars "
            f"({est / max(real, 1) - 1:+.1%}), median per-repo error {median} (repos with >=20 stars/period)",
            file=sys.stderr,
        )

    OUT.mkdir(parents=True, exist_ok=True)
    published_count = sum(1 for m in meta.values() if "daily" in m)
    index = {
        "updated": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
        "last_day": day_to_date(last_day).isoformat(),
        "days": DAYS,
        "repos": published_count,
        "domains": [],
    }
    for d in config["domains"]:
        for n in domain_repos[d["id"]]:
            meta[n].setdefault("domains", []).append(d["id"])
    expected_files = {"all.json", "index.json", "mentions.json"}
    for d in config["domains"]:
        repos = [meta[n] for n in domain_repos[d["id"]] if "daily" in meta[n]]
        repos.sort(key=lambda r: -r["stars"])
        fname = f"{d['id']}.json"
        expected_files.add(fname)
        write_atomic(OUT / fname, json.dumps({"repos": repos}, ensure_ascii=False, separators=(",", ":")))
        index["domains"].append({
            "id": d["id"], "group": d["group"], "name": d["name"], "description": d["description"],
            "min_stars": d["min_stars"], "count": len(repos),
        })
        print(f"[{d['id']}] {len(repos)} repos written", file=sys.stderr)
    every = sorted((m for m in meta.values() if "daily" in m), key=lambda r: -r["stars"])
    write_atomic(OUT / "all.json", json.dumps({"repos": every}, ensure_ascii=False, separators=(",", ":")))
    write_atomic(OUT / "index.json", json.dumps(index, ensure_ascii=False, indent=1))

    # 清理已从 domains.json 移除的残留数据文件，全部静态产物落盘后再提交状态文件
    for p in OUT.glob("*.json"):
        if p.name not in expected_files:
            p.unlink(missing_ok=True)
            print(f"removed stale data file: {p.name}", file=sys.stderr)
    write_atomic(STATE, json.dumps(new_state, separators=(",", ":")))


if __name__ == "__main__":
    main()
