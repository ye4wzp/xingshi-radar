"""星势趋势榜自动化测试：覆盖配置校验、数据管线逻辑、反刷星规则、HN 反向匹配、缓存刷新及 Python/JS 指标一致性。"""
import gzip
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import fetch  # noqa: E402
import mentions  # noqa: E402
import radar  # noqa: E402


class TestDomainsConfig(unittest.TestCase):
    def test_domains_schema_and_keywords(self):
        cfg = json.loads((ROOT / "domains.json").read_text(encoding="utf-8"))
        domains = cfg["domains"]
        self.assertGreaterEqual(len(domains), 20)
        ids = [d["id"] for d in domains]
        self.assertEqual(len(ids), len(set(ids)), "duplicate domain ids")

        by_id = {d["id"]: d for d in domains}
        for d in domains:
            self.assertTrue(d["name"] and d["group"] and d["description"])
            self.assertIsInstance(d["min_stars"], int)
            self.assertGreaterEqual(d["min_stars"], 0)
            if d.get("source") == "trending":
                self.assertTrue(d.get("languages"))
            else:
                self.assertTrue(d.get("queries"))
            if d.get("keywords"):
                fetch.keyword_pattern(d["keywords"])
            if d.get("exclude_keywords"):
                fetch.keyword_pattern(d["exclude_keywords"])

        # 确认误报关键词已降噪
        db_pat = fetch.keyword_pattern(by_id["database"]["keywords"])
        self.assertIsNone(db_pat.search("alibaba/open-code-review Turn SQL schemas into graphs"))
        self.assertIsNotNone(db_pat.search("duckdb/duckdb An in-process SQL database"))

        devops_pat = fetch.keyword_pattern(by_id["devops"]["keywords"])
        devops_ex = fetch.keyword_pattern(by_id["devops"]["exclude_keywords"])
        sample = "shy3130/tick-stock-panel TSP自托管、零运维的 A 股量化工作台"
        self.assertIsNotNone(devops_pat.search(sample))
        self.assertIsNotNone(devops_ex.search(sample))

        fin_pat = fetch.keyword_pattern(by_id["finance"]["keywords"])
        self.assertIsNone(fin_pat.search("playportdev/playport runs Windows games on a stock, non-jailbroken iPhone"))
        self.assertIsNotNone(fin_pat.search("acme/alpha-desk Stock market backtesting engine"))


class TestFetchPipeline(unittest.TestCase):
    def test_expand_dates_uses_utc(self):
        # 2026-10-27T00:30:00Z
        ts = datetime(2026, 10, 27, 0, 30, 0, tzinfo=timezone.utc).timestamp()
        self.assertEqual(fetch.expand_dates("created:>={date-30}", ts), "created:>=2026-09-27")
        self.assertEqual(fetch.expand_dates("created:{date-90}..{date-61}", ts), "created:2026-07-29..2026-08-27")

    def test_roll_and_merge_calibrated_daily(self):
        prev = {"stars": 1000, "daily": [1] * 90}
        rolled = fetch.roll(prev, gap=3, stars_now=1010)
        self.assertEqual(len(rolled), 90)
        self.assertEqual(rolled[-3:], [3, 3, 4])

        # 模拟凌晨校准：hist[-1] 仅聚合了 70（落后 ~30%），而总星差值为 100
        hist = [5] * 89 + [70]
        merged = fetch.merge_calibrated_daily(hist, {"stars": 1000, "daily": [4] * 90}, gap=1, stars_now=1100, history_lagging=True)
        self.assertEqual(merged[:-1], hist[:-1])
        self.assertEqual(merged[-1], 100)

        # gap=2 时扣除已定稿的 hist[-2]，剩余归入 last_day
        hist2 = [5] * 88 + [80, 60]
        merged2 = fetch.merge_calibrated_daily(hist2, {"stars": 1000, "daily": [4] * 90}, gap=2, stars_now=1170, history_lagging=True)
        self.assertEqual(merged2[-2:], [80, 90])

        # 非滞后时段直接采用完整 history
        merged_full = fetch.merge_calibrated_daily(hist, {"stars": 1000, "daily": [4] * 90}, gap=1, stars_now=1100, history_lagging=False)
        self.assertEqual(merged_full, hist)

    def test_flags_and_owner_anomaly(self):
        last_day = int(datetime(2026, 10, 26, tzinfo=timezone.utc).timestamp() // fetch.DAY)

        # 1. 上线头 14 天单日爆发不标异常
        launch_repo = {
            "name": "acme/new-hot", "stars": 2000, "forks": 200, "created": "2026-10-20",
            "pushed": "2026-10-26", "topics": [], "daily": [0] * 89 + [1500],
        }
        fl, notes = fetch.flags(launch_repo, last_day)
        self.assertEqual(fl, [])
        self.assertEqual(notes, [])

        # 2. 老项目单日暴涨 >60% 标异常
        spike_repo = {
            "name": "acme/old-spike", "stars": 2000, "forks": 200, "created": "2025-01-01",
            "pushed": "2026-10-26", "topics": [], "daily": [0] * 89 + [800],
        }
        fl, notes = fetch.flags(spike_repo, last_day)
        self.assertIn("anomaly", fl)

        # 3. 30 天热度过去但 90 天内增星 >=500 且 fork <1% 仍应标异常
        past_farm = {
            "name": "farm/repo-a", "stars": 3000, "forks": 10, "created": "2026-06-01",
            "pushed": "2026-10-20", "topics": [], "daily": [50] * 60 + [1] * 30,
        }
        fl, notes = fetch.flags(past_farm, last_day)
        self.assertIn("anomaly", fl)
        self.assertTrue(any("fork" in n for n in notes))

        # 4. 近 90 天累计增星远高于当前总星（疑似刷星被清理）
        purged = {
            "name": "farm/purged", "stars": 800, "forks": 50, "created": "2026-07-01",
            "pushed": "2026-10-25", "topics": [], "daily": [15] * 90,
        }
        fl, notes = fetch.flags(purged, last_day)
        self.assertIn("anomaly", fl)
        self.assertTrue(any("掉星" in n for n in notes))

        # 5. 同账号 >=3 个异常仓库时，关联标记同账号第 4 个低 fork 暴涨仓库
        meta = {}
        for idx in range(3):
            name = f"SerialFarm/r{idx}"
            meta[name] = {
                "name": name, "stars": 3000, "forks": 1, "created": "2026-08-01",
                "pushed": "2026-10-25", "topics": [], "daily": [40] * 90,
                "flags": ["anomaly"], "flag_notes": ["fork 数仅为星数的 0.0%"],
            }
        meta["SerialFarm/r3"] = {
            "name": "SerialFarm/r3", "stars": 2000, "forks": 40, "created": "2026-08-01",
            "pushed": "2026-10-25", "topics": [], "daily": [10] * 90,
            "flags": [], "flag_notes": [],
        }
        fetch.apply_owner_anomaly(meta)
        self.assertIn("anomaly", meta["SerialFarm/r3"]["flags"])

    def test_select_todo_priority_and_search_split(self):
        meta = {"a/new": {}, "b/old-chk": {}, "c/fresh-chk": {}, "d/older-chk": {}}
        state_repos = {
            "b/old-chk": {"stars": 10, "daily": [0] * 90, "chk": 100},
            "c/fresh-chk": {"stars": 10, "daily": [0] * 90, "chk": 105},
            "d/older-chk": {"stars": 10, "daily": [0] * 90, "chk": 98},
        }
        todo = fetch.select_todo(meta, state_repos, last_day=107, gap=1)
        self.assertEqual(todo, ["a/new", "d/older-chk", "b/old-chk"])

        # Mock search 命中 1000 上限时自动二分
        first_batch = [{"full_name": f"o/r{i}", "stargazers_count": 2000 - i} for i in range(1000)]
        second_batch = [{"full_name": "o/r999", "stargazers_count": 1001}, {"full_name": "o/r1000", "stargazers_count": 1000}]
        with mock.patch.object(fetch, "_search_once", side_effect=[(first_batch, 1001), (second_batch, 2)]) as m:
            got = fetch.search("topic:mcp", 1000)
            self.assertEqual(len(got), 1001)
            self.assertEqual(m.call_count, 2)

        # total_count > 1000 但返回 996 条时也必须触发拆分（避免静默截断）
        short_batch = [{"full_name": f"o/s{i}", "stargazers_count": 2000 - i} for i in range(996)]
        tail_batch = [{"full_name": "o/s995", "stargazers_count": 1005}, {"full_name": "o/s996", "stargazers_count": 1000}]
        with mock.patch.object(fetch, "_search_once", side_effect=[(short_batch, 1050), (tail_batch, 2)]) as m2:
            got2 = fetch.search("topic:ai-agents", 1000)
            self.assertEqual(len(got2), 997)
            self.assertEqual(m2.call_count, 2)

    def test_get_redirects_202_and_history_type_guards(self):
        # 1. 同主机 301 重定向正常跟随
        with mock.patch.object(
            fetch,
            "_request_raw",
            side_effect=[
                (301, {"Location": "https://api.github.com/repositories/42"}, b""),
                (200, {}, b'{"id":42}'),
            ],
        ) as m_req:
            self.assertEqual(fetch.get("/repos/old/name"), {"id": 42})
            self.assertEqual(m_req.call_args_list[1].args[0], "/repositories/42")

        # 2. 跨主机 301 拒绝跟随（防止泄露 Bearer Token）
        with mock.patch.object(
            fetch,
            "_request_raw",
            return_value=(301, {"Location": "https://evil.example.com/steal"}, b""),
        ):
            with self.assertRaises(RuntimeError):
                fetch.get("/repos/old/name")

        # 3. 202 Accepted 退避重试，成功后返回数据；持续 202 耗尽后 fail-closed 返回 None
        with (
            mock.patch.object(fetch, "_request_raw", side_effect=[(202, {}, b"{}"), (200, {}, b"[]")]),
            mock.patch.object(fetch.time, "sleep"),
        ):
            self.assertEqual(fetch.get("/repos/a/b/stargazers/history"), [])

        with (
            mock.patch.object(fetch, "_request_raw", return_value=(202, {}, b'{"message":"Accepted"}')),
            mock.patch.object(fetch.time, "sleep"),
        ):
            self.assertIsNone(fetch.daily_stars("a/b", 20810))

        # 4. 非法 history 结构（dict / 非法元素）全部 fail-closed 返回 None，不得清零或抛 TypeError
        for bad_payload in ({}, {"message": "Accepted"}, [{"week": "bad", "days": []}], [{"week": 86400, "days": [True]}]):
            with mock.patch.object(fetch, "get", return_value=bad_payload):
                self.assertIsNone(fetch.daily_stars("a/b", 20810))

    def test_elapsed_time_roll_and_gap0_multi_run_normalization(self):
        # 36.5 小时增星 365 -> 归一化到 24h 应为 240（消除 +49.5% 估偏）
        prev = {"stars": 1000, "daily": [10] * 90}
        rolled = fetch.roll(prev, gap=1, stars_now=1365, elapsed_secs=36.5 * 3600)
        self.assertEqual(rolled[-1], 240)

        # 兼容无 elapsed_secs 的旧状态
        self.assertEqual(fetch.roll(prev, gap=1, stars_now=1100)[-1], 100)

        # 端到端模拟：同日 02:00Z + 14:00Z (gap=0) + 次日 14:00Z (gap=1, 实际间隔 36h) + pushed_at=None
        tmp = Path(tempfile.mkdtemp(prefix="fetch-gap0-test-"))
        try:
            out_dir = tmp / "site" / "data"
            state_path = tmp / "state" / "repos.json"
            (tmp / "domains.json").write_text(json.dumps({
                "domains": [
                    {
                        "id": "demo", "group": "AI", "name": "Demo", "description": "desc",
                        "min_stars": 100, "queries": ["topic:demo"],
                    }
                ]
            }), encoding="utf-8")

            t1 = datetime(2026, 12, 19, 2, 0, 0, tzinfo=timezone.utc).timestamp()
            t2 = datetime(2026, 12, 19, 14, 0, 0, tzinfo=timezone.utc).timestamp()
            t3 = datetime(2026, 12, 20, 14, 0, 0, tzinfo=timezone.utc).timestamp()
            day1 = int(t1 // fetch.DAY) - 1
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps({
                "day": day1,
                "ts": int(t1),
                "repos": {"acme/demo": {"stars": 1000, "daily": [10] * 90, "chk": day1}},
            }), encoding="utf-8")

            def make_item(stars):
                return [{
                    "full_name": "acme/demo", "description": "d", "language": "Python",
                    "stargazers_count": stars, "forks_count": 50,
                    "created_at": "2026-01-01T00:00:00Z", "pushed_at": None, "topics": [],
                }]

            # Run 2 (gap=0): 不校准，保留原始 02:00Z 的 base=1000 与 ts=t1
            with (
                mock.patch.object(fetch, "ROOT", tmp),
                mock.patch.object(fetch, "OUT", out_dir),
                mock.patch.object(fetch, "STATE", state_path),
                mock.patch.object(fetch, "time") as m_time,
                mock.patch.object(fetch, "search", return_value=make_item(1120)),
            ):
                m_time.time.return_value = t2
                fetch.main()
            st2 = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(st2["repos"]["acme/demo"]["stars"], 1000)
            self.assertEqual(st2["repos"]["acme/demo"]["ts"], int(t1))

            # Run 3 (gap=1, t3-t1 = 36h, raw gain = 360 -> 归一化为 240，且 pushed_at=None 降级为 created_at)
            with (
                mock.patch.object(fetch, "ROOT", tmp),
                mock.patch.object(fetch, "OUT", out_dir),
                mock.patch.object(fetch, "STATE", state_path),
                mock.patch.object(fetch, "time") as m_time,
                mock.patch.object(fetch, "search", return_value=make_item(1360)),
            ):
                m_time.time.return_value = t3
                fetch.main()
            st3 = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(st3["repos"]["acme/demo"]["daily"][-1], 240)
            self.assertNotIn("ts", st3["repos"]["acme/demo"])
            all_out = json.loads((out_dir / "all.json").read_text(encoding="utf-8"))["repos"]
            self.assertEqual(all_out[0]["pushed"], "2026-01-01")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_fetch_main_write_order_and_fail_closed_preservation(self):
        tmp = Path(tempfile.mkdtemp(prefix="fetch-main-test-"))
        try:
            out_dir = tmp / "site" / "data"
            state_path = tmp / "state" / "repos.json"
            out_dir.mkdir(parents=True)
            state_path.parent.mkdir(parents=True)
            (out_dir / "mentions.json").write_text('{"repos":{}}', encoding="utf-8")
            (out_dir / "obsolete.json").write_text('{"repos":[]}', encoding="utf-8")
            (tmp / "domains.json").write_text(json.dumps({
                "domains": [
                    {
                        "id": "gh-trending", "group": "雷达", "name": "官方热榜", "description": "desc",
                        "min_stars": 100, "source": "trending", "languages": [""], "radar": True,
                    }
                ]
            }), encoding="utf-8")

            now = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc).timestamp()
            last_day = int(now // fetch.DAY) - 1
            old_state = {
                "day": last_day - 1,
                "repos": {
                    "keep/transient": {"stars": 500, "daily": [2] * 90, "chk": last_day - 2},
                    "gone/deleted": {"stars": 400, "daily": [1] * 90, "chk": last_day - 2},
                    "ok/live": {"stars": 600, "daily": [3] * 90, "chk": last_day - 1},
                },
                "trending_seen": {
                    "keep/transient": last_day - 30,  # 正常应过期，但 Trending 全失败时必须保留
                    "gone/deleted": last_day - 1,
                    "ok/live": last_day - 1,
                },
            }
            state_path.write_text(json.dumps(old_state), encoding="utf-8")

            def fake_repo_info(name):
                if name == "keep/transient":
                    return None, True
                if name == "gone/deleted":
                    return None, False
                return {
                    "full_name": "ok/live", "description": "ok", "language": "Python",
                    "stargazers_count": 610, "forks_count": 60,
                    "created_at": "2025-01-01T00:00:00Z", "pushed_at": "2026-12-18T00:00:00Z", "topics": [],
                }, False

            writes = []
            orig_write = fetch.write_atomic

            def spy_write(path, text):
                writes.append(Path(path).name)
                return orig_write(path, text)

            with (
                mock.patch.object(fetch, "ROOT", tmp),
                mock.patch.object(fetch, "OUT", out_dir),
                mock.patch.object(fetch, "STATE", state_path),
                mock.patch.object(fetch, "time") as m_time,
                mock.patch.object(fetch, "fetch_trending", return_value=([], 0)),
                mock.patch.object(fetch, "repo_info_status", side_effect=fake_repo_info),
                mock.patch.object(fetch, "write_atomic", side_effect=spy_write),
            ):
                m_time.time.return_value = now
                fetch.main()

            self.assertEqual(writes[-1], "repos.json")
            self.assertLess(writes.index("all.json"), writes.index("index.json"))
            self.assertLess(writes.index("index.json"), writes.index("repos.json"))
            self.assertTrue((out_dir / "mentions.json").exists())
            self.assertFalse((out_dir / "obsolete.json").exists())

            idx = json.loads((out_dir / "index.json").read_text(encoding="utf-8"))
            all_data = json.loads((out_dir / "all.json").read_text(encoding="utf-8"))
            self.assertEqual(idx["repos"], 1)
            self.assertEqual(len(all_data["repos"]), 1)

            new_state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertIn("keep/transient", new_state["trending_seen"])
            self.assertIn("keep/transient", new_state["repos"])
            self.assertEqual(new_state["repos"]["keep/transient"]["chk"], 0)
            self.assertNotIn("gone/deleted", new_state["repos"])
            self.assertIn("ok/live", new_state["repos"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestMentions(unittest.TestCase):
    def test_extract_repo_and_build_mentions(self):
        self.assertEqual(mentions.extract_repo("https://github.com/Owner/Repo"), "owner/repo")
        self.assertEqual(mentions.extract_repo("http://www.github.com/Owner/Repo.git?foo=1#bar"), "owner/repo")
        self.assertEqual(mentions.extract_repo("https://github.com/Owner/Repo/issues/42"), "owner/repo")
        self.assertIsNone(mentions.extract_repo("https://example.com/github.com/Owner/Repo"))
        self.assertIsNone(mentions.extract_repo("https://github.com/Owner"))

        tracked = {"owner/repo": "Owner/Repo"}
        prev = {
            "Owner/Repo": [
                {"date": "2026-10-01", "points": 80, "comments": 20, "title": "Kept", "url": "https://github.com/Owner/Repo", "hn": "https://news.ycombinator.com/item?id=1"},
                {"date": "2026-01-01", "points": 99, "comments": 10, "title": "Expired", "url": "https://github.com/Owner/Repo", "hn": "https://news.ycombinator.com/item?id=2"},
            ]
        }
        hits = [
            {"objectID": "3", "created_at": "2026-10-20T12:00:00Z", "points": 120, "num_comments": 50, "title": "New", "url": "https://github.com/owner/repo"},
            {"objectID": "4", "created_at": "2026-10-21T12:00:00Z", "points": 500, "num_comments": 99, "title": "Other", "url": "https://github.com/owner/repo2"},
        ]
        # 有切片失败时应保留旧记录中未过期的条目，并忽略非精确匹配的 repo2
        out = mentions.build_mentions(hits, tracked, prev, since_iso="2026-07-29", failed_slices=1)
        self.assertEqual([s["title"] for s in out["Owner/Repo"]], ["New", "Kept"])

    def test_fetch_window_splits_on_cap(self):
        calls = []

        def fake_fetch(s, e):
            calls.append((s, e))
            if len(calls) == 1:
                return {"nbHits": 1200, "hits": [{"objectID": "cap"}]}
            return {"nbHits": 10, "hits": [{"objectID": f"{s}"}]}

        with mock.patch.object(mentions, "_fetch_page", side_effect=fake_fetch):
            hits, fails = mentions.fetch_window(0, 86400 * 2)
            self.assertEqual(fails, 0)
            self.assertEqual(len(calls), 3)
            self.assertEqual(len(hits), 2)

    def test_mentions_fail_closed_on_outage_and_corrupt_cache(self):
        tmp = Path(tempfile.mkdtemp(prefix="mentions-test-"))
        try:
            (tmp / "index.json").write_text(json.dumps({"last_day": "2026-12-18", "days": 6}), encoding="utf-8")
            (tmp / "all.json").write_text(json.dumps({"repos": [{"name": "acme/alpha", "daily": [1] * 6}]}), encoding="utf-8")
            prev_path = tmp / "mentions.json"

            # 1. 全部分片失败时保留既有 mentions.json 并以非零退出
            original = '{"updated":"2026-12-17","min_gain_90":0,"repos":{"acme/alpha":[{"title":"keep"}]}}'
            prev_path.write_text(original, encoding="utf-8")
            with (
                mock.patch.object(mentions, "DATA", tmp),
                mock.patch.object(mentions, "fetch_window", return_value=([], 1)),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    mentions.main()
            self.assertEqual(ctx.exception.code, 1)
            self.assertEqual(prev_path.read_text(encoding="utf-8"), original)

            # 2. 旧文件损坏且存在分片失败时拒绝覆写
            prev_path.write_text("{corrupt", encoding="utf-8")
            calls = [([], 1), ([{"objectID": "1", "created_at": "2026-12-17T00:00:00Z", "points": 50, "num_comments": 10, "title": "hi", "url": "https://github.com/acme/alpha"}], 0), ([], 0)]
            with (
                mock.patch.object(mentions, "DATA", tmp),
                mock.patch.object(mentions, "fetch_window", side_effect=calls),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    mentions.main()
            self.assertEqual(ctx.exception.code, 1)
            self.assertEqual(prev_path.read_text(encoding="utf-8"), "{corrupt")

            # 3. 旧文件损坏但全部分片成功时正常重建
            ok_hit = [{"objectID": "2", "created_at": "2026-12-17T00:00:00Z", "points": 80, "num_comments": 12, "title": "fresh", "url": "https://github.com/acme/alpha"}]
            with (
                mock.patch.object(mentions, "DATA", tmp),
                mock.patch.object(mentions, "fetch_window", side_effect=[(ok_hit, 0), ([], 0), ([], 0)]),
            ):
                mentions.main()
            rebuilt = json.loads(prev_path.read_text(encoding="utf-8"))
            self.assertEqual(rebuilt["repos"]["acme/alpha"][0]["title"], "fresh")

            # 4. 冷启动（无旧文件）且全部分片失败时必须非零退出，不得写出空文件
            prev_path.unlink()
            with (
                mock.patch.object(mentions, "DATA", tmp),
                mock.patch.object(mentions, "fetch_window", return_value=([], 1)),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    mentions.main()
            self.assertEqual(ctx.exception.code, 1)
            self.assertFalse(prev_path.exists())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestRadarAndJsParity(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="radar-test-"))
        self.orig_data = radar.DATA
        radar.DATA = str(self.tmp)
        radar.clear_cache()

        idx = {
            "updated": "2026-10-27T00:30:00+00:00",
            "last_day": "2026-10-26",
            "days": 90,
            "repos": 3,
            "domains": [
                {"id": "ai-agent", "group": "AI", "name": "AI Agent", "description": "Agents", "min_stars": 100, "count": 2},
                {"id": "learning", "group": "Dev", "name": "学习资源", "description": "Tutorials", "min_stars": 100, "count": 1},
            ],
        }
        repo_a = {
            "name": "acme/alpha", "description": "Fast AI agent", "language": "Python",
            "stars": 1200, "forks": 120, "created": "2026-09-01", "pushed": "2026-10-25",
            "topics": ["ai-agent"], "daily": [2] * 83 + [30] * 7,
            "flags": [], "flag_notes": [], "domains": ["ai-agent"],
        }
        repo_b = {
            "name": "acme/beta", "description": "Older agent", "language": "Go",
            "stars": 5000, "forks": 400, "created": "2024-01-01", "pushed": "2026-01-01",
            "topics": ["ai-agent"], "daily": [5] * 90,
            "flags": ["inactive"], "flag_notes": [], "domains": ["ai-agent"],
        }
        repo_c = {
            "name": "acme/awesome-ai", "description": "Awesome tutorial", "language": None,
            "stars": 3000, "forks": 300, "created": "2025-05-01", "pushed": "2026-10-20",
            "topics": ["awesome"], "daily": [1] * 83 + [20] * 7,
            "flags": ["collection"], "flag_notes": [], "domains": ["learning"],
        }
        (self.tmp / "index.json").write_text(json.dumps(idx), encoding="utf-8")
        (self.tmp / "all.json").write_text(json.dumps({"repos": [repo_a, repo_b, repo_c]}), encoding="utf-8")
        (self.tmp / "ai-agent.json").write_text(json.dumps({"repos": [repo_a, repo_b]}), encoding="utf-8")
        (self.tmp / "learning.json").write_text(json.dumps({"repos": [repo_c]}), encoding="utf-8")
        (self.tmp / "mentions.json").write_text(json.dumps({
            "updated": "2026-10-27T00:31:00+00:00",
            "min_gain_90": 0,
            "repos": {
                "acme/alpha": [
                    {"date": "2026-10-24", "points": 88, "comments": 30, "title": "Show HN: Alpha", "url": "https://github.com/acme/alpha", "hn": "https://news.ycombinator.com/item?id=99"}
                ]
            },
        }), encoding="utf-8")

    def tearDown(self):
        radar.DATA = self.orig_data
        radar.clear_cache()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_mtime_cache_invalidation(self):
        self.assertEqual(radar.index()["last_day"], "2026-10-26")
        idx_path = self.tmp / "index.json"
        updated = json.loads(idx_path.read_text(encoding="utf-8"))
        updated["last_day"] = "2026-10-27"
        time.sleep(0.02)
        idx_path.write_text(json.dumps(updated), encoding="utf-8")
        os.utime(idx_path, ns=(idx_path.stat().st_atime_ns, idx_path.stat().st_mtime_ns + 1_000_000))
        self.assertEqual(radar.index()["last_day"], "2026-10-27")

    def test_filters_and_candidates(self):
        res_hn = radar.top("all", window=7, only_hn=True)
        self.assertEqual([r["name"] for r in res_hn["repos"]], ["acme/alpha"])

        res_new = radar.top("all", window=30, max_age_days=90, hide=())
        self.assertEqual([r["name"] for r in res_new["repos"]], ["acme/alpha"])

        res_active = radar.top("ai-agent", window=30, active_within_days=30)
        self.assertEqual([r["name"] for r in res_active["repos"]], ["acme/alpha"])

        # learning 领域候选不误杀 collection
        cand_learning = radar.candidates("learning", min_gain_7d=50)
        self.assertEqual([c["repo"]["name"] for c in cand_learning["candidates"]], ["acme/awesome-ai"])

        with self.assertRaises(ValueError):
            radar.compare(["acme/alpha"], window=14)

    def test_radar_edge_cases_gzip_and_version_invalidation(self):
        # 1. 负 limit / 负 top_n 报错；candidates min_gain_7d=0 不崩
        with self.assertRaises(ValueError):
            radar.top("all", limit=-1)
        with self.assertRaises(ValueError):
            radar.candidates("ai-agent", top_n=-1)
        with self.assertRaises(ValueError):
            radar.candidates("ai-agent", min_gain_7d=-1)

        # 加入 0 增星仓库验证 _peak() 与 min_gain_7d=0
        all_path = self.tmp / "all.json"
        ai_path = self.tmp / "ai-agent.json"
        zero_repo = {
            "name": "acme/zero", "description": "Zero gain", "language": "Rust",
            "stars": 500, "forks": 50, "created": "2025-01-01", "pushed": "2026-10-25",
            "topics": ["ai-agent"], "daily": [0] * 90,
            "flags": [], "flag_notes": [], "domains": ["ai-agent"],
        }
        for p in (all_path, ai_path):
            d = json.loads(p.read_text(encoding="utf-8"))
            d["repos"].append(zero_repo)
            p.write_text(json.dumps(d), encoding="utf-8")
        radar.clear_cache()

        z_detail = radar.repo("acme/zero")
        self.assertEqual(z_detail["peak"], {"date": None, "gain": 0, "hn_nearby": []})
        cand0 = radar.candidates("ai-agent", min_gain_7d=0)
        self.assertIn("acme/zero", [c["repo"]["name"] for c in cand0["candidates"]])

        # 2. compare 大小写去重
        cmp_res = radar.compare(["acme/alpha", "ACME/ALPHA", "missing/x", "MISSING/X"])
        self.assertEqual([r["name"] for r in cmp_res["repos"]], ["acme/alpha"])
        self.assertEqual(cmp_res["missing"], ["missing/x"])

        # 3. mentions.json 损坏或超时时安全降级，不拖垮主查询
        (self.tmp / "mentions.json").write_text("{broken-json", encoding="utf-8")
        radar.clear_cache()
        self.assertEqual(radar.mentions()["repos"], {})
        self.assertGreaterEqual(len(radar.top("ai-agent")["repos"]), 1)

        # 4. fmt_pct 与网页口径一致
        self.assertEqual(radar.fmt_pct(15.2, 100), "×16")
        self.assertEqual(radar.fmt_pct(0.0, 0), "—")
        self.assertEqual(radar.fmt_pct(0.256, 50), "+26%")

        # 5. 远程 gzip 解压 + index 切换版本时联动失效旧缓存
        class FakeResp(io.BytesIO):
            def __init__(self, payload: bytes, headers: dict):
                super().__init__(payload)
                self.headers = headers

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        day1_idx = gzip.compress(json.dumps({"last_day": "2026-12-23", "updated": "t1", "repos": 1, "domains": []}).encode())
        day2_idx = gzip.compress(json.dumps({"last_day": "2026-12-24", "updated": "t2", "repos": 1, "domains": []}).encode())
        all_v1 = gzip.compress(json.dumps({"repos": [{"name": "a/v1"}]}).encode())
        all_v2 = gzip.compress(json.dumps({"repos": [{"name": "a/v2"}]}).encode())
        seq = [
            FakeResp(day1_idx, {"Content-Encoding": "gzip", "ETag": '"1"'}),
            FakeResp(all_v1, {"Content-Encoding": "gzip", "ETag": '"a1"'}),
            FakeResp(day2_idx, {"Content-Encoding": "gzip", "ETag": '"2"'}),
            FakeResp(all_v2, {"Content-Encoding": "gzip", "ETag": '"a2"'}),
        ]
        orig_data, orig_ttl = radar.DATA, radar.CACHE_TTL
        try:
            radar.DATA = "https://example.test/data"
            radar.CACHE_TTL = 100
            radar.clear_cache()
            now_box = [1000.0]
            with (
                mock.patch.object(radar.urllib.request, "urlopen", side_effect=seq) as m_open,
                mock.patch.object(radar.time, "monotonic", side_effect=lambda: now_box[0]),
            ):
                self.assertEqual(radar.index()["last_day"], "2026-12-23")
                self.assertEqual(radar._load("all")["repos"][0]["name"], "a/v1")
                # 确认发送了 Accept-Encoding: gzip
                self.assertEqual(m_open.call_args_list[0].args[0].get_header("Accept-encoding"), "gzip")
                # 仅过期 index，但模拟 all 尚未过期，index 换日后仍应联动失效 all
                radar._CACHE[(radar.DATA, "all")]["ts"] = 1090.0
                now_box[0] = 1105.0
                self.assertEqual(radar.index()["last_day"], "2026-12-24")
                self.assertEqual(radar._load("all")["repos"][0]["name"], "a/v2")
        finally:
            radar.DATA = orig_data
            radar.CACHE_TTL = orig_ttl
            radar.clear_cache()

    def test_hidden_counts_use_single_primary_flag(self):
        all_path = self.tmp / "all.json"
        data = json.loads(all_path.read_text(encoding="utf-8"))
        data["repos"].append({
            "name": "acme/multi-flag", "description": "multi", "language": "Python",
            "stars": 2000, "forks": 1, "created": "2024-01-01", "pushed": "2025-01-01",
            "topics": ["awesome"], "daily": [10] * 90,
            "flags": ["collection", "inactive", "anomaly"], "flag_notes": ["low fork"], "domains": ["ai-agent"],
        })
        all_path.write_text(json.dumps(data), encoding="utf-8")
        radar.clear_cache()

        res = radar.top("all", hide=("collection", "inactive", "anomaly"))
        self.assertEqual(res["matched"], 1)
        self.assertEqual(res["hidden"], {"inactive": 1, "collection": 1, "anomaly": 1})

        res2 = radar.top("all", hide=("collection", "inactive"))
        self.assertEqual(res2["matched"], 1)
        self.assertEqual(res2["hidden"], {"inactive": 1, "collection": 2})

    def test_js_helpers_and_storage_fail_closed(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        script = f"""
const assert = require("assert");
const app = require({json.dumps(str(ROOT / "site" / "app.js"))});

assert.strictEqual(app.safeHttps("https://news.ycombinator.com/item?id=1"), "https://news.ycombinator.com/item?id=1");
assert.strictEqual(app.safeHttps("http://news.ycombinator.com/item?id=1"), null);
assert.strictEqual(app.safeHttps("javascript:alert(1)"), null);
assert.strictEqual(app.safeHttps("data:text/html,1"), null);
assert.strictEqual(app.safeHttps(null), null);

assert.strictEqual(app.parseNum("0"), 0);
assert.strictEqual(app.parseNum("420"), 420);
assert.strictEqual(app.parseNum("abc"), null);
assert.strictEqual(app.parseNum("-5"), null);
assert.strictEqual(app.parseNum("Infinity"), null);
assert.strictEqual(app.parseNum(""), null);

assert.strictEqual(app.DOMAIN_ID_RE.test("ai-agent"), true);
assert.strictEqual(app.DOMAIN_ID_RE.test("../secret"), false);
assert.strictEqual(app.DOMAIN_ID_RE.test("a/b"), false);

// 2026-10-26 往前 90 天：k=0 为 7/29，k=3 为 8/1（太近应跳过），k=34 为 9/1，k=64 为 10/1
const last1 = Date.parse("2026-10-26T00:00:00Z");
const ticks1 = app.chartTickIndices(90, (k) => new Date(last1 - (89 - k) * 86400000).getUTCDate() === 1);
assert.deepStrictEqual(ticks1, [0, 34, 64]);

// 2026-10-01：k=89 为月初（贴近右边缘应跳过）
const last2 = Date.parse("2026-10-01T00:00:00Z");
const ticks2 = app.chartTickIndices(90, (k) => new Date(last2 - (89 - k) * 86400000).getUTCDate() === 1);
assert.strictEqual(ticks2.includes(89), false);

const nowMs = Date.parse("2026-12-19T02:00:00Z");
assert.strictEqual(app.staleDaysFrom("2026-10-26", nowMs), 53);
assert.strictEqual(app.staleDaysFrom("2026-12-17", nowMs), 1);
assert.strictEqual(app.staleDaysFrom("2026-12-18", nowMs), 0);

// 损坏的 localStorage 必须 fail-closed，禁止静默覆盖
let writes = 0;
const corruptStore = {{
  raw: "{{bad-json",
  getItem() {{ return this.raw; }},
  setItem(k, v) {{ writes++; this.raw = v; }},
}};
const loadedBad = app.loadFavsFrom(corruptStore);
assert.strictEqual(loadedBad.corrupt, true);
assert.strictEqual(loadedBad.favs.size, 0);
const saveBad = app.saveFavsTo(corruptStore, new Set(["a/b"]), loadedBad.corrupt);
assert.deepStrictEqual(saveBad, {{ ok: false, reason: "corrupt" }});
assert.strictEqual(writes, 0);
assert.strictEqual(corruptStore.raw, "{{bad-json");

const objStore = {{ getItem: () => '{{"a":1}}', setItem: () => {{ writes++; }} }};
assert.strictEqual(app.loadFavsFrom(objStore).corrupt, true);

// 兼容旧版数组与新版对象备份，且合并时不清空既有收藏
const cur = new Set(["a/b"]);
const rLegacy = app.mergeFavImport(cur, ["a/b", "invalid", " c/d "]);
assert.deepStrictEqual([...rLegacy.next], ["a/b", "c/d"]);
assert.strictEqual(rLegacy.valid, 2);
assert.strictEqual(rLegacy.added, 1);

const rObj = app.mergeFavImport(rLegacy.next, {{ exported: "2026-12-19", repos: ["c/d", "e/f"] }});
assert.deepStrictEqual([...rObj.next], ["a/b", "c/d", "e/f"]);
assert.strictEqual(rObj.added, 1);
assert.throws(() => app.mergeFavImport(cur, {{ foo: "bar" }}));

// 空 daily 不得产生 NaN
const mEmpty = app.metrics({{ stars: 100, daily: [] }}, 30, 0);
assert.strictEqual(Number.isNaN(mEmpty.rate), false);
assert.strictEqual(Number.isNaN(mEmpty.accel), false);

// URL hash 规范化：重复 flags 去重、倒置 min/max 交换、#c= 大小写去重与上限截断
const hs = app.parseHashState("#d=mcp&w=7&s=accel&f=ccii&min=50000&max=5000&c=owner/repo,OWNER/REPO,invalid,a/b,c/d,e/f,g/h");
assert.strictEqual(hs.d, "mcp");
assert.strictEqual(hs.w, 7);
assert.strictEqual(hs.s, "accel");
assert.strictEqual(hs.f, "ci");
assert.strictEqual(hs.min, 5000);
assert.strictEqual(hs.max, 50000);
assert.deepStrictEqual(hs.c, ["owner/repo", "a/b", "c/d", "e/f"]);
"""
        subprocess.run([node, "-e", script], check=True)
        html404 = (ROOT / "site" / "404.html").read_text(encoding="utf-8")
        self.assertIn("/xingshi-radar/", html404)
        self.assertIn('href="./"', html404)

    def test_update_workflow_fail_closed_guards(self):
        wf = (ROOT / ".github" / "workflows" / "update.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "23 8 * * *"', wf)
        self.assertIn("git ls-remote --exit-code --heads origin data", wf)
        self.assertIn('"$LS_RC" -eq 2', wf)
        self.assertIn("mentions.json", wf)
        self.assertIn("GIT_ASKPASS", wf)
        self.assertNotIn("extraheader=AUTHORIZATION", wf)

    def test_python_js_metrics_parity(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        samples = [
            {"stars": 1200, "daily": [2] * 83 + [30] * 7},
            {"stars": 500, "daily": [0] * 89 + [500]},
            {"stars": 100000, "daily": list(range(90))},
            {"stars": 50, "daily": [0] * 90},
            {"stars": 100, "daily": []},
            {"stars": 100, "daily": [5]},
        ]
        script = f"""
const app = require({json.dumps(str(ROOT / "site" / "app.js"))});
const samples = {json.dumps(samples)};
const out = [];
for (const r of samples) {{
  for (const w of [7, 30, 90]) {{
    for (const shift of [0, 1]) {{
      const m = app.metrics(r, w, shift);
      out.push({{ gain: m.gain, rate: m.rate, accel: m.accel, accelerating: m.hot && m.accel >= 2 }});
    }}
  }}
}}
console.log(JSON.stringify(out));
"""
        proc = subprocess.run([node, "-e", script], check=True, capture_output=True, text=True)
        js_results = json.loads(proc.stdout)
        py_results = []
        for r in samples:
            for w in (7, 30, 90):
                for shift in (0, 1):
                    py_results.append(radar.metrics(r, w, shift))

        self.assertEqual(len(js_results), len(py_results))
        for js_m, py_m in zip(js_results, py_results):
            self.assertEqual(js_m["gain"], py_m["gain"])
            self.assertAlmostEqual(js_m["rate"], py_m["rate"], places=12)
            self.assertAlmostEqual(js_m["accel"], py_m["accel"], places=12)
            self.assertEqual(js_m["accelerating"], py_m["accelerating"])


if __name__ == "__main__":
    unittest.main()
