# /// script
# requires-python = ">=3.10"
# dependencies = ["mcp>=2.3,<3"]
# ///
"""星势 · GitHub 领域趋势榜的 MCP 服务器（stdio）。查询逻辑在 scripts/radar.py，与网页一致。

运行：uv run --script mcp-server/server.py
数据源：默认本项目 site/data/；设置 RADAR_DATA 可指向别的目录或部署后的 URL。
"""
import json
import sys
import urllib.error
from pathlib import Path
from typing import Annotated, Literal, TypedDict

from pydantic import Field

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import radar  # noqa: E402

Flag = Literal["collection", "inactive", "anomaly"]

mcp = MCPServer(
    "github-trend-radar",
    instructions=(
        "GitHub trending repositories grouped into curated domains (AI agents, MCP, quant finance, robotics, "
        "DevOps, security, ...), plus two radar domains that ignore topics: 'gh-trending' (GitHub's official "
        "Trending pages) and 'new-repos' (created in the last 90 days, >=500 stars). Daily star gains for the "
        "last 90 days, counted per UTC day up to `data_as_of`.\n"
        "Call list_domains first to get domain ids, then top_repos. Metrics: gain = stars gained in the window; "
        "growth_rate = gain / stars at window start; acceleration = stars this period vs the previous period of the "
        "same length (smoothed; >=2 with real volume means `accelerating`); rank_change = places moved vs one day "
        "earlier.\n"
        "Flags: anomaly = suspicious growth (one day >60% of 30-day gain, launch spikes in the first 14 days excluded; "
        "forks <1% of stars with >=500 90-day gain; 90-day gain exceeding current stars by >15%; or owner with >=3 "
        "anomalous repos), likely star farming — mention it when recommending. collection = awesome lists / tutorials "
        "/ books (hidden by default). inactive = no push in 180 days.\n"
        "To find projects that are taking off early: sort='accel', window=7, hide=['collection','anomaly'], "
        "optionally with max_stars=5000, max_age_days=180, or only_hn=True.\n"
        "Why is it growing: get_repo returns `peak` (biggest day in 90 days) with Hacker News stories (>=20 points) "
        "posted from one day before to two days after it, plus all HN stories linking to the repo in 90 days. Only "
        "stories whose link points at the repo are found, so no match does not rule out X/Reddit/blog coverage. "
        "compare_repos puts 2-6 repos side by side."
    ),
)
READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=radar.DATA.startswith(("http://", "https://")),
)


class Domain(TypedDict):
    id: str
    group: str
    name: str
    description: str
    min_stars: int
    count: int


class DomainList(TypedDict):
    data_as_of: str
    total_repos: int
    domains: list[Domain]


class Mention(TypedDict):
    date: str
    points: int
    comments: int
    title: str
    url: str
    hn: str


class Peak(TypedDict):
    date: str | None
    gain: int
    hn_nearby: list[Mention]


class RepoRow(TypedDict):
    rank: int
    rank_change: int | None
    name: str
    url: str
    description: str
    language: str | None
    stars: int
    forks: int
    gain: int
    growth_rate: float
    acceleration: float
    accelerating: bool
    flags: list[str]
    flag_notes: list[str]
    domains: list[str]
    created: str
    pushed: str
    hn_top_points: int


class TopResult(TypedDict):
    domain: str
    window_days: int
    sort: str
    data_as_of: str
    matched: int
    hidden: dict[str, int]
    repos: list[RepoRow]


class DomainRef(TypedDict):
    id: str
    name: str


class RepoDetail(TypedDict):
    name: str
    url: str
    description: str
    language: str | None
    stars: int
    forks: int
    created: str
    pushed: str
    topics: list[str]
    flags: list[str]
    flag_notes: list[str]
    domains: list[DomainRef]
    gain_7d: int
    gain_30d: int
    gain_90d: int
    acceleration_7d: float
    peak: Peak
    hn_mentions: list[Mention]
    data_as_of: str
    daily_stars_90d: list[int]


class CompareRepo(TypedDict):
    name: str
    url: str
    description: str
    stars: int
    forks: int
    created: str
    gain_7d: int
    gain_30d: int
    gain_90d: int
    growth_rate: float
    acceleration: float
    flags: list[str]
    flag_notes: list[str]
    hn_top_points: int
    peak: Peak
    daily_stars_90d: list[int]


class CompareResult(TypedDict):
    window_days: int
    data_as_of: str
    repos: list[CompareRepo]
    missing: list[str]


def _run_radar(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ValueError as e:
        raise ToolError(str(e)) from e
    except FileNotFoundError as e:
        raise ToolError(
            f"Radar data not found at {radar.DATA!r} ({e.filename}). "
            "Run scripts/fetch.py locally or set RADAR_DATA to the deployed Pages /data URL."
        ) from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ToolError(f"Failed to load radar data from {radar.DATA!r}: {e}") from e
    except json.JSONDecodeError as e:
        raise ToolError(f"Radar data JSON is corrupted: {e}") from e


@mcp.tool(title="List domains", annotations=READ_ONLY)
def list_domains() -> DomainList:
    """List all domains (id, group, Chinese name, description, star threshold, repo count)."""
    def _do():
        idx = radar.index()
        return {"data_as_of": idx["last_day"], "total_repos": idx["repos"], "domains": radar.domains()}
    return _run_radar(_do)


@mcp.tool(title="Top repositories", annotations=READ_ONLY)
def top_repos(
    domain: Annotated[str, Field(description="Domain id from list_domains, or 'all' for every domain merged.")] = "all",
    window: Annotated[Literal[7, 30, 90], Field(description="Trend window in days.")] = 30,
    sort: Annotated[Literal["gain", "rate", "accel", "stars"], Field(
        description="gain = stars gained in window; rate = growth relative to window start; "
                    "accel = this period vs previous period; stars = total stars.")] = "gain",
    min_stars: Annotated[int | None, Field(ge=0, description="Only repos with at least this many total stars.")] = None,
    max_stars: Annotated[int | None, Field(ge=0, description="Only repos with at most this many total stars.")] = None,
    language: Annotated[str | None, Field(description="Primary language, e.g. 'Python' (case-insensitive).")] = None,
    query: Annotated[str | None, Field(description="Substring match on name, description or topics.")] = None,
    hide: Annotated[tuple[Flag, ...], Field(description="Flags to exclude. Default hides collections only.")] = ("collection",),
    only_hn: Annotated[bool, Field(description="Only include repos with >=30-point Hacker News discussion in the window.")] = False,
    max_age_days: Annotated[int | None, Field(ge=0, description="Only repos created within the last N days relative to data_as_of.")] = None,
    active_within_days: Annotated[int | None, Field(ge=0, description="Only repos pushed within the last N days relative to data_as_of.")] = None,
    limit: Annotated[int, Field(ge=1, le=100, description="Maximum repos to return.")] = 20,
) -> TopResult:
    """Ranked repositories for a domain, with the same filters and metrics as the web page."""
    return _run_radar(
        radar.top,
        domain,
        window,
        sort,
        min_stars,
        max_stars,
        language,
        query,
        hide,
        limit,
        only_hn=only_hn,
        max_age_days=max_age_days,
        active_within_days=active_within_days,
    )


@mcp.tool(title="Repository detail", annotations=READ_ONLY)
def get_repo(
    name: Annotated[str, Field(description="owner/repo, case-insensitive.")],
) -> RepoDetail:
    """One repository: stats, flags with reasons, domains, star peak with nearby Hacker News stories (why it grew),
    all HN stories in 90 days, and daily star gains for 90 days (oldest first)."""
    res = _run_radar(radar.repo, name)
    if res is None:
        raise ToolError(f"{name} is not tracked by the radar; try top_repos with query= to search")
    return res


@mcp.tool(title="Compare repositories", annotations=READ_ONLY)
def compare_repos(
    names: Annotated[list[str], Field(min_length=2, max_length=6, description="2-6 repos as owner/repo.")],
    window: Annotated[Literal[7, 30, 90], Field(description="Window for growth_rate, acceleration and hn_top_points.")] = 30,
) -> CompareResult:
    """Side-by-side stats, peaks and 90-day daily star gains for several repositories. Unknown names go to `missing`."""
    return _run_radar(radar.compare, names, window)


if __name__ == "__main__":
    mcp.run()
