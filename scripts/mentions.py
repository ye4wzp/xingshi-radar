#!/usr/bin/env python3
"""按时间切片反向拉取近 90 天内指向 GitHub 的 Hacker News 帖子，匹配写入 site/data/mentions.json。

相比逐仓库查询（4000+ 次请求、耗时约 30 分钟且易触发 403），按时间窗反向拉取只需 ~30-45 次请求，
10-20 秒即可覆盖全部在榜仓库。只收链接直指仓库（或其 issue/子页面）的帖子；发在博客、X、Reddit 上的
讨论查不到，所以「没找到」不等于「没有外部讨论」。
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "site" / "data"
API = "https://hn.algolia.com/api/v1/search_by_date"
USER_AGENT = "xingshi-radar/1.0 (+https://github.com/ye4wzp/xingshi-radar)"
SLICE_DAYS = 3  # 每片 3 天，通常 300-800 条 < Algolia 单次 1000 条上限；超限时自动二分
MIN_SLICE_SECS = 3600
MAX_PER_REPO = 8

REPO_URL_RE = re.compile(
    r"^https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?(?:[/?#]|$)",
    re.I,
)


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def extract_repo(url: str) -> str | None:
    """从 HN 帖子 URL 提取小写 owner/repo；非 GitHub 仓库链接返回 None。"""
    m = REPO_URL_RE.match((url or "").strip())
    if not m:
        return None
    return f"{m.group(1)}/{m.group(2)}".lower()


def _fetch_page(start_ts: int, end_ts: int) -> dict | None:
    q = urllib.parse.urlencode({
        "query": "github.com",
        "restrictSearchableAttributes": "url",
        "tags": "story",
        "numericFilters": f"created_at_i>={start_ts},created_at_i<{end_ts}",
        "hitsPerPage": 1000,
    })
    req = urllib.request.Request(f"{API}?{q}", headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (403, 429) or e.code >= 500:
                retry_after = e.headers.get("Retry-After")
                wait = int(retry_after) if retry_after and retry_after.isdigit() else min(3 * (2 ** attempt), 30)
                if attempt < 4:
                    time.sleep(wait)
                    continue
            print(f"  hn slice {start_ts}..{end_ts} failed: HTTP {e.code}", file=sys.stderr)
            return None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, json.JSONDecodeError) as e:
            if attempt == 4:
                print(f"  hn slice {start_ts}..{end_ts} failed: {e}", file=sys.stderr)
                return None
            time.sleep(min(2 ** (attempt + 1), 20))
    return None


def fetch_window(start_ts: int, end_ts: int) -> tuple[list[dict], int]:
    """拉取 [start_ts, end_ts) 内全部 GitHub HN 帖子；命中 1000 条上限时自动二分时间窗。"""
    res = _fetch_page(start_ts, end_ts)
    if res is None:
        return [], 1
    nb_hits = res.get("nbHits", 0)
    hits = res.get("hits", [])
    if nb_hits >= 1000 and (end_ts - start_ts) > MIN_SLICE_SECS:
        mid = (start_ts + end_ts) // 2
        left_hits, left_fail = fetch_window(start_ts, mid)
        right_hits, right_fail = fetch_window(mid, end_ts)
        return left_hits + right_hits, left_fail + right_fail
    return hits, 0


def build_mentions(hits: list[dict], tracked: dict[str, str], prev_repos: dict[str, list[dict]], since_iso: str, failed_slices: int) -> dict[str, list[dict]]:
    """按仓库汇总去重；若有切片失败，保留旧数据中仍在时间窗内的记录以免丢失。"""
    by_repo: dict[str, dict[str, dict]] = {}

    if failed_slices > 0 and prev_repos:
        for repo_name, stories in prev_repos.items():
            canonical = tracked.get(repo_name.lower())
            if not canonical:
                continue
            bucket = by_repo.setdefault(canonical, {})
            for s in stories:
                if s.get("date", "") >= since_iso and s.get("hn"):
                    bucket[s["hn"]] = s

    for h in hits:
        url = h.get("url") or ""
        key = extract_repo(url)
        if not key or key not in tracked:
            continue
        canonical = tracked[key]
        oid = h.get("objectID")
        if not oid:
            continue
        hn_url = f"https://news.ycombinator.com/item?id={oid}"
        story = {
            "date": (h.get("created_at") or "")[:10],
            "points": h.get("points") or 0,
            "comments": h.get("num_comments") or 0,
            "title": h.get("title") or "",
            "url": url,
            "hn": hn_url,
        }
        bucket = by_repo.setdefault(canonical, {})
        old = bucket.get(hn_url)
        if old is None or story["points"] >= old.get("points", 0):
            bucket[hn_url] = story

    out = {}
    for canonical, bucket in by_repo.items():
        ranked = sorted(bucket.values(), key=lambda x: (-x["points"], -x["comments"], x["date"]))[:MAX_PER_REPO]
        if ranked:
            out[canonical] = ranked
    return out


def main():
    index = json.loads((DATA / "index.json").read_text(encoding="utf-8"))
    repos = json.loads((DATA / "all.json").read_text(encoding="utf-8"))["repos"]
    tracked = {r["name"].lower(): r["name"] for r in repos}
    days = int(index.get("days") or (len(repos[0]["daily"]) if repos else 90))
    last = datetime.fromisoformat(index["last_day"]).replace(tzinfo=timezone.utc)
    # 往前多查 1 天，覆盖第 0 天峰值前一日的 HN 发帖
    since_ts = int(last.timestamp()) - days * 86400
    until_ts = int(last.timestamp()) + 86400
    since_iso = datetime.fromtimestamp(since_ts, timezone.utc).date().isoformat()

    slices = []
    step = SLICE_DAYS * 86400
    cur = since_ts
    while cur < until_ts:
        nxt = min(cur + step, until_ts)
        slices.append((cur, nxt))
        cur = nxt

    print(f"hn mentions: fetching {len(slices)} time slices ({days + 1}d) for {len(tracked)} tracked repos", file=sys.stderr)
    all_hits: list[dict] = []
    failed = 0
    with ThreadPoolExecutor(4) as ex:
        for hits, fails in ex.map(lambda w: fetch_window(w[0], w[1]), slices):
            all_hits.extend(hits)
            failed += fails

    prev_path = DATA / "mentions.json"
    prev_repos = {}
    prev_corrupt = False
    if prev_path.exists():
        try:
            raw_prev = json.loads(prev_path.read_text(encoding="utf-8"))
            if not isinstance(raw_prev, dict) or not isinstance(raw_prev.get("repos", {}), dict):
                raise ValueError("mentions.json repos must be an object")
            prev_repos = raw_prev.get("repos", {})
        except (OSError, json.JSONDecodeError, ValueError) as e:
            print(f"hn mentions: warning: failed to read previous {prev_path}: {e}", file=sys.stderr)
            prev_repos = {}
            prev_corrupt = True

    if failed > 0 and prev_corrupt:
        print(
            f"hn mentions: {failed} slice(s) failed and previous {prev_path} is unreadable; refusing to overwrite",
            file=sys.stderr,
        )
        sys.exit(1)

    if slices and failed >= len(slices) and not all_hits:
        action = f"keeping existing {prev_path}" if prev_path.exists() else f"refusing to write empty {prev_path}"
        print(
            f"hn mentions: all {len(slices)} slice(s) failed ({failed} errors); {action}",
            file=sys.stderr,
        )
        sys.exit(1)

    found = build_mentions(all_hits, tracked, prev_repos, since_iso, failed)
    write_atomic(
        prev_path,
        json.dumps(
            {
                "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "min_gain_90": 0,
                "repos": found,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ),
    )
    print(
        f"hn mentions: {len(all_hits)} raw stories -> {len(found)} repos matched, {failed} failed slice(s)",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
