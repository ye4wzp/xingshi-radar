#!/usr/bin/env bash
set -euo pipefail
cd /srv/xingshi-radar
mkdir -p logs site data-releases
chmod 755 data-releases
log="logs/sync-$(date -u +%F).log"

TAR_URL="${RADAR_TAR_URL:-https://raw.githubusercontent.com/ye4wzp/xingshi-radar/data/site-data.tar.gz}"
PAGES_BASE="${RADAR_PAGES_BASE:-https://ye4wzp.github.io/xingshi-radar/data}"
STALE_MAX_DAYS="${RADAR_STALE_MAX_DAYS:-3}"
ETAG_FILE="logs/.data.etag"
RELEASES_DIR="/srv/xingshi-radar/data-releases"

exec 9>logs/.update.lock
if ! flock -n 9; then
  echo "$(date -u -Iseconds) skipped: another sync is already running" >> "$log"
  exit 0
fi

tmp_dir=$(mktemp -d /srv/xingshi-radar/site/.data.tmp.XXXXXX)
trap 'rm -rf "$tmp_dir"' EXIT
stage="$tmp_dir/data"
mkdir -p "$stage"
hdr_file="$tmp_dir/headers.txt"
tar_file="$tmp_dir/site-data.tar.gz"

fetch_from_pages() {
  python3 - "$PAGES_BASE" "$stage" <<'PY'
import json, pathlib, re, sys, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor

base = sys.argv[1].rstrip("/")
dest = pathlib.Path(sys.argv[2])
ua = {"User-Agent": "xingshi-radar-sync/1.0"}

def fetch(name, optional=False):
    req = urllib.request.Request(f"{base}/{name}", headers=ua)
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            data = r.read()
        (dest / name).write_bytes(data)
        return len(data)
    except urllib.error.HTTPError as e:
        if optional and e.code == 404:
            return 0
        raise

fetch("index.json")
idx = json.loads((dest / "index.json").read_text(encoding="utf-8"))
files = ["all.json"] + [f"{d['id']}.json" for d in idx["domains"] if re.fullmatch(r"[a-z0-9-]+", d["id"])]
with ThreadPoolExecutor(6) as ex:
    list(ex.map(fetch, files))
fetch("mentions.json", optional=True)
print(f"fetched {len(files) + 2} file(s) from Pages mirror")
PY
}

validate_and_swap() {
  local preserve_etag="$1"
  python3 - "$stage" "/srv/xingshi-radar/site/data" "${FORCE_DOWNGRADE:-0}" <<'PY'
import json, pathlib, re, shutil, sys
from datetime import date

stage = pathlib.Path(sys.argv[1])
active = pathlib.Path(sys.argv[2])
force_down = sys.argv[3] == "1"

idx_path = stage / "index.json"
all_path = stage / "all.json"
if not idx_path.is_file() or not all_path.is_file():
    raise SystemExit("validation failed: missing index.json or all.json")

idx = json.loads(idx_path.read_text(encoding="utf-8"))
all_data = json.loads(all_path.read_text(encoding="utf-8"))
last_day = idx.get("last_day")
if not isinstance(last_day, str):
    raise SystemExit("validation failed: invalid last_day")
new_date = date.fromisoformat(last_day)

domains = idx.get("domains")
if not isinstance(domains, list) or len(domains) < 20:
    raise SystemExit(f"validation failed: unexpected domains count {len(domains) if isinstance(domains, list) else None}")

repos_list = all_data.get("repos")
if not isinstance(repos_list, list) or len(repos_list) < 1000:
    raise SystemExit("validation failed: all.json repos too small")
if idx.get("repos") != len(repos_list):
    raise SystemExit(f"validation failed: index.repos ({idx.get('repos')}) != all.json ({len(repos_list)})")

for d in domains:
    did = d.get("id", "")
    if not re.fullmatch(r"[a-z0-9-]+", did):
        raise SystemExit(f"validation failed: invalid domain id {did!r}")
    dp = stage / f"{did}.json"
    if not dp.is_file():
        raise SystemExit(f"validation failed: missing {did}.json")
    dd = json.loads(dp.read_text(encoding="utf-8"))
    if len(dd.get("repos", [])) != d.get("count"):
        raise SystemExit(f"validation failed: {did}.json count mismatch")

mentions_stage = stage / "mentions.json"
if mentions_stage.is_file():
    try:
        mdata = json.loads(mentions_stage.read_text(encoding="utf-8"))
        if not isinstance(mdata, dict) or not isinstance(mdata.get("repos"), dict):
            raise ValueError("mentions.json repos must be an object")
    except (OSError, json.JSONDecodeError, ValueError) as e:
        raise SystemExit(f"validation failed: invalid mentions.json ({e})")
elif (active / "mentions.json").is_file():
    shutil.copy2(active / "mentions.json", mentions_stage)

active_idx = active / "index.json"
if active_idx.is_file() and not force_down:
    try:
        old_date = date.fromisoformat(json.loads(active_idx.read_text(encoding="utf-8"))["last_day"])
        if new_date < old_date:
            raise SystemExit(f"validation failed: refusing downgrade {old_date} -> {new_date}")
    except (OSError, KeyError, ValueError, json.JSONDecodeError):
        pass

print(f"validated: last_day={last_day}, repos={len(repos_list)}, domains={len(domains)}")
PY

  local rel_name="rel-$(date -u +%Y%m%dT%H%M%SZ)-$$"
  local rel_dir="$RELEASES_DIR/$rel_name"
  mv "$stage" "$rel_dir"
  chmod -R a+rX "$rel_dir"
  chmod 755 "$rel_dir"

  # 首次从实体目录迁移到原子软链（后续更新全部为单次 rename 零空窗切换）
  if [ -d site/data ] && [ ! -L site/data ]; then
    local legacy_dir="$RELEASES_DIR/legacy-$(date -u +%Y%m%dT%H%M%SZ)-$$"
    mv site/data "$legacy_dir"
    ln -sfn "../data-releases/$(basename "$legacy_dir")" site/data
  fi

  ln -sfn "../data-releases/$rel_name" site/.data.next
  mv -Tf site/.data.next site/data

  # 仅保留当前与上一份发布目录，清理更早的历史快照
  local keep_cur="$rel_name"
  local kept=0
  for old in $(ls -1t "$RELEASES_DIR"); do
    if [ "$old" = "$keep_cur" ]; then
      continue
    fi
    kept=$((kept + 1))
    if [ "$kept" -gt 1 ]; then
      rm -rf "$RELEASES_DIR/$old"
    fi
  done

  if [ "$preserve_etag" = "1" ]; then
    etag=$(awk 'tolower($1)=="etag:" {sub(/\r$/,""); etag=$2} END {if (etag) print etag}' "$hdr_file" || true)
    if [ -n "$etag" ]; then
      printf '%s\n' "$etag" > "$ETAG_FILE"
    fi
  else
    rm -f "$ETAG_FILE"
  fi
}

check_freshness() {
  python3 - "/srv/xingshi-radar/site/data/index.json" "$STALE_MAX_DAYS" <<'PY'
import json, pathlib, sys
from datetime import datetime, timezone

p = pathlib.Path(sys.argv[1])
max_days = int(sys.argv[2])
if not p.is_file():
    raise SystemExit("freshness check failed: missing site/data/index.json")
idx = json.loads(p.read_text(encoding="utf-8"))
last_day = idx["last_day"]
end_dt = datetime.fromisoformat(last_day + "T23:59:59+00:00")
age = max(0, int((datetime.now(timezone.utc) - end_dt).total_seconds() // 86400))
print(f"active data: last_day={last_day}, updated={idx.get('updated')}, repos={idx.get('repos')}, age_days={age}")
if age > max_days:
    raise SystemExit(f"freshness check failed: data is {age} days old (limit {max_days})")
PY
}

echo "=== $(date -u -Iseconds) start sync ===" >> "$log"
curl_args=( -sS -L --retry 3 --retry-delay 3 --connect-timeout 20 --max-time 180 -A "xingshi-radar-sync/1.0" -D "$hdr_file" -o "$tar_file" -w "%{http_code}" )
if [ -s "$ETAG_FILE" ]; then
  curl_args+=( -H "If-None-Match: $(cat "$ETAG_FILE")" )
fi

set +e
http_code=$(curl "${curl_args[@]}" "$TAR_URL" 2>>"$log")
curl_rc=$?
set -e

if [ "$curl_rc" -eq 0 ] && [ "$http_code" = "304" ]; then
  echo "$(date -u -Iseconds) unchanged (HTTP 304 from data branch)" >> "$log"
elif [ "$curl_rc" -eq 0 ] && [ "$http_code" = "200" ]; then
  python3 - "$tar_file" "$stage" <<'PY' >> "$log" 2>&1
import pathlib, re, shutil, sys, tarfile

tar_path = pathlib.Path(sys.argv[1])
dest = pathlib.Path(sys.argv[2]).resolve()
count = 0
with tarfile.open(tar_path, "r:gz") as tf:
    for m in tf.getmembers():
        if m.isdir():
            continue
        if not m.isfile():
            raise SystemExit(f"unsafe tar entry (not regular file): {m.name}")
        rel = m.name[2:] if m.name.startswith("./") else m.name
        if not re.fullmatch(r"[A-Za-z0-9_.-]+\.json", rel):
            raise SystemExit(f"unexpected tar entry: {m.name}")
        target = (dest / rel).resolve()
        if target.parent != dest:
            raise SystemExit(f"tar slip blocked: {m.name}")
        with tf.extractfile(m) as src, open(target, "wb") as out:
            shutil.copyfileobj(src, out)
        count += 1
print(f"extracted {count} json file(s) from site-data.tar.gz")
PY
  validate_and_swap 1 >> "$log" 2>&1
else
  echo "$(date -u -Iseconds) warning: tarball fetch failed (curl_rc=$curl_rc, http=$http_code); falling back to Pages mirror" >> "$log"
  fetch_from_pages >> "$log" 2>&1
  validate_and_swap 0 >> "$log" 2>&1
fi

check_freshness >> "$log" 2>&1
find logs -name "sync-*.log" -mtime +30 -delete
find logs -name "fetch-*.log" -mtime +30 -delete
echo "=== $(date -u -Iseconds) done ===" >> "$log"
