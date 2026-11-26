#!/usr/bin/env python3
"""给近 90 天涨星明显的仓库查 Hacker News 上的讨论，写入 site/data/mentions.json，用来解释「为什么在涨」。

由 daily.sh 在 fetch.py 之后调用，也可以单独运行。只收链接直指该仓库（或它的 issue/子页面）的帖子；
发在博客、X、Reddit 上的讨论查不到，所以「没找到」不等于「没有外部讨论」。
"""
import json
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
MIN_GAIN_90 = 300  # 90 天增星不到这个数的不查
API = "https://hn.algolia.com/api/v1/search_by_date"


def hn_stories(name, since):
    q = urllib.parse.urlencode({
        "query": f"github.com/{name}", "restrictSearchableAttributes": "url", "tags": "story",
        "numericFilters": f"created_at_i>{since}", "hitsPerPage": 100,
    })
    for attempt in range(4):
        try:
            with urllib.request.urlopen(f"{API}?{q}", timeout=30) as r:
                hits = json.load(r)["hits"]
            break
        except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
            if attempt == 3:
                print(f"  skip {name}: {e}", file=sys.stderr)
                return None
            time.sleep(2 ** attempt)
    prefix = f"github.com/{name.lower()}"
    out = []
    for h in hits:
        u = (h.get("url") or "").lower().split("://", 1)[-1].removeprefix("www.")
        if u == prefix or u.startswith((prefix + "/", prefix + "?", prefix + "#")):
            out.append({
                "date": h["created_at"][:10], "points": h.get("points") or 0, "comments": h.get("num_comments") or 0,
                "title": h.get("title") or "", "url": h["url"], "hn": f"https://news.ycombinator.com/item?id={h['objectID']}",
            })
    return sorted(out, key=lambda x: -x["points"])[:8]


def main():
    index = json.loads((DATA / "index.json").read_text())
    repos = json.loads((DATA / "all.json").read_text())["repos"]
    names = [r["name"] for r in repos if sum(r["daily"]) >= MIN_GAIN_90]
    last = datetime.fromisoformat(index["last_day"]).replace(tzinfo=timezone.utc)
    since = int(last.timestamp()) - (len(repos[0]["daily"]) - 1) * 86400
    print(f"hn mentions: checking {len(names)} repos", file=sys.stderr)
    found, failed = {}, 0
    with ThreadPoolExecutor(16) as ex:  # 单次请求约 2 秒；Algolia 限额 1 万次/小时，16 并发足够
        for name, stories in zip(names, ex.map(lambda n: hn_stories(n, since), names)):
            if stories is None:
                failed += 1
            elif stories:
                found[name] = stories
    (DATA / "mentions.json").write_text(json.dumps({
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "min_gain_90": MIN_GAIN_90,
        "repos": found,
    }, ensure_ascii=False, separators=(",", ":")))
    print(f"hn mentions: {len(found)} repos with stories, {failed} failed", file=sys.stderr)


if __name__ == "__main__":
    main()
