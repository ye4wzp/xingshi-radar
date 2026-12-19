#!/bin/zsh
# 每日增量更新，由 launchd 调用（配置见 launchd/com.github-trend-radar.daily.plist）。
# 成功不打扰；失败时弹 macOS 通知，日志在 logs/ 下保留 30 天。
set -uo pipefail
cd "${0:A:h}/.."
export PATH="/opt/homebrew/opt/python@3.12/libexec/bin:/opt/homebrew/bin:/usr/bin:/bin"
mkdir -p logs
log="logs/fetch-$(date +%F).log"

# 防止定时任务与手动执行并发覆写 state/repos.json
lock_dir="logs/.daily.lock"
if ! mkdir "$lock_dir" 2>/dev/null; then
  old_pid=$(cat "$lock_dir/pid" 2>/dev/null || true)
  if [[ -n "$old_pid" ]] && kill -0 "$old_pid" 2>/dev/null; then
    echo "$(date -Iseconds) skipped: another daily.sh (pid $old_pid) is running" >>"$log"
    exit 0
  fi
  rm -rf "$lock_dir"
  mkdir "$lock_dir"
fi
echo $$ >"$lock_dir/pid"
trap 'rm -rf "$lock_dir"' EXIT

notify() {
  osascript -e 'on run argv' -e 'display notification (item 1 of argv) with title "星势趋势榜"' -e 'end run' -- "$1"
}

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
