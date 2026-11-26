#!/bin/zsh
# 每日增量更新，由 launchd 调用（配置见 launchd/com.github-trend-radar.daily.plist）。
# 成功不打扰；失败时弹 macOS 通知，日志在 logs/ 下保留 30 天。
set -u
cd "${0:A:h}/.."
export PATH="/opt/homebrew/opt/python@3.12/libexec/bin:/opt/homebrew/bin:/usr/bin:/bin"
mkdir -p logs
log="logs/fetch-$(date +%F).log"

notify() { osascript -e "display notification \"$1\" with title \"星势趋势榜\""; }

token=$(gh auth token 2>>"$log")
if [[ -z "$token" ]]; then
  notify "更新失败：取不到 GitHub token（gh auth status 看看）"
  exit 1
fi
if ! GITHUB_TOKEN="$token" python3 -u scripts/fetch.py >>"$log" 2>&1; then
  notify "更新失败，日志：$log"
  exit 1
fi
# 解释「为什么在涨」的 HN 讨论；失败不影响当天的榜单数据
if ! python3 -u scripts/mentions.py >>"$log" 2>&1; then
  notify "Hacker News 讨论抓取失败，日志：$log"
fi
find logs -name 'fetch-*.log' -mtime +30 -delete
