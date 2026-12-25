"use strict";

const PAGE = 100;
const SLIDER_MAX = 1000;
const FAV_KEY = "radar.favs";
const THEME_KEY = "color-scheme";
const MAX_CMP = 4;
const HN_TRIGGER = 20; // 峰值前后的 HN 帖子至少这么多分，才当作引爆点
const HN_BADGE = 30;   // 窗口期内达到该分数显示 HN 标记及命中「仅 HN」筛选
const NEW_DAYS = 180;
const DEFAULT_DOMAIN = "gh-trending";
const STALE_WARN_DAYS = 3;
const REPO_NAME_RE = /^[\w.-]+\/[\w.-]+$/;
const DOMAIN_ID_RE = /^[a-z0-9-]+$/i;
const SAFE_HTTPS_RE = /^https:\/\//i;
const $ = (id) => document.getElementById(id);

const state = { d: "", w: 30, s: "gain", f: "c", min: null, max: null, l: "", q: "", c: [] };
const VIRTUAL = {
  all: { id: "all", name: "全部领域", description: "所有领域合并去重" },
  fav: { id: "fav", name: "我的关注", description: "收藏在本浏览器里的仓库" },
};
const KEYS = { gain: (m) => m.gain, rate: (m) => m.rate, accel: (m) => m.accel, stars: (m) => m.stars };
const SORT_NAMES = { gain: "增星", rate: "增速", accel: "加速", stars: "总星" };
const cache = {};
const pending = {};
let index = null;
let domainById = {};
let domain = null;   // 当前视图：某个领域，或 VIRTUAL 里的「全部」「关注」
let repos = [];      // 当前视图的仓库（已附带窗口指标）
let byName = new Map();
let bounds = [1, 10]; // 滑块的总星数上下界
let shown = PAGE;
let favsCorrupt = false;
let favs = loadFavs();
let mentions = { repos: {}, min_gain_90: null }; // scripts/mentions.py 生成的 Hacker News 讨论
let loadSeq = 0;     // 防止快速切换领域时慢请求覆盖新视图
let trayTimer = null;
let favFeedbackTimer = null;
let toastTimer = null;
let rangeRaf = 0;
let activeDetailName = null;

// —— 工具 ——
function fmt(n) {
  if (n < 1000) return String(n);
  if (n < 10000) return (n / 1000).toFixed(1).replace(/\.0$/, "") + "k";
  if (n < 1e6) return Math.round(n / 1000) + "k";
  return (n / 1e6).toFixed(1).replace(/\.0$/, "") + "M";
}
function fmtPct(r) {
  if (r >= 10) return "×" + Math.round(r + 1);  // 起点基数太小时百分比没意义，改显示倍数
  const p = r * 100;
  return "+" + (p >= 100 ? Math.round(p) : p >= 10 ? p.toFixed(0) : p.toFixed(1)) + "%";
}
function nice(v) {
  if (v < 100) return Math.round(v);
  const mag = 10 ** (Math.floor(Math.log10(v)) - 1);
  return Math.round(v / mag) * mag;
}
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function sum(a, from, to) {
  let s = 0;
  for (let i = Math.max(from, 0); i < to; i++) s += a[i];
  return s;
}
const posToVal = (p) => {
  const lo = Math.log(Math.max(bounds[0], 1)), hi = Math.log(Math.max(bounds[1], 1));
  return hi <= lo ? Math.max(bounds[0], 1) : nice(Math.exp(lo + (p / SLIDER_MAX) * (hi - lo)));
};
const valToPos = (v) => {
  const lo = Math.log(Math.max(bounds[0], 1)), hi = Math.log(Math.max(bounds[1], 1));
  if (hi <= lo) return 0;
  const clamped = Math.max(lo, Math.min(hi, Math.log(Math.max(v, 1))));
  return Math.round(((clamped - lo) / (hi - lo)) * SLIDER_MAX);
};
const safeHttps = (u) => (typeof u === "string" && SAFE_HTTPS_RE.test(u.trim()) ? u.trim() : null);
const parseNum = (s) => {
  if (s == null || s === "") return null;
  const n = Number(s);
  return Number.isFinite(n) && n >= 0 ? n : null;
};
function staleDaysFrom(lastDayIso, nowMs = Date.now()) {
  if (!lastDayIso) return 0;
  const endMs = Date.parse(lastDayIso + "T23:59:59Z");
  if (!Number.isFinite(endMs)) return 0;
  return Math.max(0, Math.floor((nowMs - endMs) / 86400000));
}
function chartTickIndices(n, isFirstOfMonth, minGap = 7) {
  const out = [];
  let last = -Infinity;
  for (let k = 0; k < n; k++) {
    if (k === 0 || (isFirstOfMonth(k) && k - last >= minGap && k <= n - 5)) {
      out.push(k);
      last = k;
    }
  }
  return out;
}

function getStorage() {
  try { return typeof localStorage !== "undefined" ? localStorage : null; } catch { return null; }
}
function loadFavsFrom(storage) {
  if (!storage) return { favs: new Set(), corrupt: false };
  try {
    const raw = storage.getItem(FAV_KEY);
    if (raw == null || raw === "") return { favs: new Set(), corrupt: false };
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return { favs: new Set(), corrupt: true };
    return { favs: new Set(parsed.filter((x) => typeof x === "string" && REPO_NAME_RE.test(x))), corrupt: false };
  } catch {
    return { favs: new Set(), corrupt: true };
  }
}
function saveFavsTo(storage, set, corrupt) {
  if (corrupt) return { ok: false, reason: "corrupt" };
  if (!storage) return { ok: false, reason: "unavailable" };
  try {
    storage.setItem(FAV_KEY, JSON.stringify([...set]));
    return { ok: true };
  } catch {
    return { ok: false, reason: "quota" };
  }
}
function mergeFavImport(current, parsed) {
  const list = Array.isArray(parsed) ? parsed : parsed?.repos;
  if (!Array.isArray(list)) throw new Error("格式无效，需要仓库名数组或导出 JSON");
  const next = new Set(current);
  let valid = 0, added = 0;
  for (const item of list) {
    if (typeof item !== "string") continue;
    const name = item.trim();
    if (!REPO_NAME_RE.test(name)) continue;
    valid++;
    if (!next.has(name)) {
      next.add(name);
      added++;
    }
  }
  return { next, valid, added };
}
function loadFavs() {
  const res = loadFavsFrom(getStorage());
  favsCorrupt = res.corrupt;
  return res.favs;
}
function saveFavs() {
  return saveFavsTo(getStorage(), favs, favsCorrupt);
}
function announce(msg) {
  const el = $("status");
  if (el) el.textContent = msg;
}
function showBanner(msg) {
  const el = $("stale-banner");
  if (!el) return;
  el.textContent = msg;
  el.hidden = !msg;
}
function refreshBanner() {
  const banners = [];
  const staleDays = index ? staleDaysFrom(index.last_day) : 0;
  if (staleDays >= STALE_WARN_DAYS) banners.push(`当前数据截至 ${index.last_day}（已 ${staleDays} 天未更新），自动更新可能异常。`);
  if (favsCorrupt) banners.push("检测到本地关注数据（radar.favs）已损坏，已暂停自动保存与导入以免覆盖原记录，请在浏览器开发者工具中检查或清理该项。");
  showBanner(banners.length ? `提示：${banners.join(" ")}` : "");
}
function showToast(msg, isErr = false) {
  const el = $("toast");
  if (!el) return;
  el.textContent = msg;
  el.classList.toggle("is-err", isErr);
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, isErr ? 4500 : 2600);
}
function showFavFeedback(msg, isErr = false) {
  const el = $("fav-feedback");
  if (el) {
    el.textContent = msg;
    el.classList.toggle("is-err", isErr);
    clearTimeout(favFeedbackTimer);
    if (msg && !isErr) favFeedbackTimer = setTimeout(() => { el.textContent = ""; }, 4000);
  }
  announce(msg);
}

// —— 明暗主题切换（遵循系统偏好 + 按需覆盖） ——
function setSchemeMeta(val) {
  const meta = document.querySelector('meta[name="color-scheme"]');
  if (meta) meta.content = val === "light" || val === "dark" ? val : "light dark";
}
function toggleTheme() {
  const meta = document.querySelector('meta[name="color-scheme"]');
  const sysDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
  const currentMeta = meta?.content;
  const rendered = (currentMeta === "light" || currentMeta === "dark") ? currentMeta : (sysDark ? "dark" : "light");
  const target = rendered === "dark" ? "light" : "dark";
  const matchesSys = target === (sysDark ? "dark" : "light");
  if (matchesSys) {
    try { localStorage.removeItem(THEME_KEY); } catch { /* ignore */ }
    setSchemeMeta("light dark");
  } else {
    try { localStorage.setItem(THEME_KEY, target); } catch { /* ignore */ }
    setSchemeMeta(target);
  }
}

// —— URL 状态 ——
function parseHashState(hashStr) {
  const p = new URLSearchParams((hashStr || "").replace(/^#/, ""));
  const rawD = p.get("d") || "";
  const d = DOMAIN_ID_RE.test(rawD) ? rawD : "";
  const w = [7, 30, 90].includes(+p.get("w")) ? +p.get("w") : 30;
  const s = (p.get("s") in KEYS) ? p.get("s") : "gain";
  const f = p.has("f") ? [...new Set([...p.get("f")].filter((c) => "cianh".includes(c)))].join("") : "c";
  let min = parseNum(p.get("min"));
  let max = parseNum(p.get("max"));
  if (min != null && max != null && min > max) [min, max] = [max, min];
  const l = p.get("l") || "";
  const q = p.get("q") || "";
  const seenC = new Set();
  const c = [];
  for (const raw of (p.get("c") || "").split(",")) {
    const item = raw.trim();
    if (!item || !REPO_NAME_RE.test(item)) continue;
    const low = item.toLowerCase();
    if (seenC.has(low)) continue;
    seenC.add(low);
    c.push(item);
    if (c.length >= MAX_CMP) break;
  }
  return { d, w, s, f, min, max, l, q, c };
}
function readHash() {
  Object.assign(state, parseHashState(location.hash));
}
function buildHash() {
  const p = new URLSearchParams();
  p.set("d", state.d); p.set("w", state.w); p.set("s", state.s); p.set("f", state.f || "-");
  if (state.min != null) p.set("min", state.min);
  if (state.max != null) p.set("max", state.max);
  if (state.l) p.set("l", state.l);
  if (state.q) p.set("q", state.q);
  if (state.c.length) p.set("c", state.c.join(","));
  return "#" + p.toString();
}
function writeHash({ push = false } = {}) {
  const next = buildHash();
  if (location.hash === next) return;
  if (push) history.pushState(null, "", next);
  else history.replaceState(null, "", next);
}

// —— 数据 ——
async function loadFile(name) {
  if (!DOMAIN_ID_RE.test(name)) throw new Error("无效的领域标识");
  if (cache[name]) return cache[name];
  if (!pending[name]) {
    pending[name] = fetch(`data/${name}.json`, { cache: "no-cache" })
      .then(async (res) => {
        if (!res.ok) throw new Error(`data/${name}.json ${res.status}`);
        const reposData = (await res.json()).repos;
        cache[name] = reposData;
        return reposData;
      })
      .finally(() => { delete pending[name]; });
  }
  return pending[name];
}

// shift=1 时整体往前挪一天，用来算昨天的排名
function metrics(r, w, shift) {
  const n = r.daily.length, end = Math.max(n - shift, 0);
  const gain = sum(r.daily, end - w, end);
  const starsEnd = r.stars - sum(r.daily, end, n);
  const half = Math.min(w, Math.floor(n / 2)); // 90 天窗口只能拿近 45 天对比前 45 天
  const cur = sum(r.daily, end - half, end), prev = sum(r.daily, end - 2 * half, end - half);
  const k = 5 * half; // 平滑项：日均 5 星以下的波动不算加速
  return { gain, rate: gain / Math.max(starsEnd - gain, 1), accel: k > 0 ? (cur + k) / (prev + k) : 1, hot: k > 0 && cur >= k };
}
function computeWindow() {
  for (const r of repos) {
    Object.assign(r, metrics(r, state.w, 0));
    r.prev = metrics(r, state.w, 1);
  }
}
function hiddenBy(r) {
  if (state.f.includes("a") && r.flags.includes("anomaly")) return "a";
  if (state.f.includes("c") && r.flags.includes("collection") && domain.id !== "learning") return "c";
  if (state.f.includes("i") && r.flags.includes("inactive")) return "i";
  return null;
}
function visible(r) {
  return (domain.id !== "fav" || favs.has(r.name)) && !hiddenBy(r);
}

// —— Hacker News 讨论与增星峰值 ——
// 日期都用 ISO 字符串（UTC），isoDaysAgo(n) 是数据截止日往前 n 天
function isoDaysAgo(n) {
  return new Date(Date.parse(index.last_day + "T00:00:00Z") - n * 86400000).toISOString().slice(0, 10);
}
const mdOf = (iso) => `${+iso.slice(5, 7)}/${+iso.slice(8, 10)}`;
function hnTop(r, w) {
  const cut = isoDaysAgo(w - 1);
  return (mentions.repos[r.name] || []).filter((s) => s.date >= cut).sort((a, b) => b.points - a.points)[0] || null;
}
// 90 天里增星最多的一天，以及前 1 天到后 2 天内的 HN 帖子：near 是够分量的（可能就是引爆点），weak 是分数太低的
function peakOf(r) {
  const n = r.daily.length;
  if (!n) return { k: -1, date: null, gain: 0, near: [], weak: [] };
  const max = Math.max(...r.daily);
  if (max <= 0) return { k: -1, date: null, gain: 0, near: [], weak: [] };
  const k = r.daily.indexOf(max);
  const lo = isoDaysAgo(n - k), hi = isoDaysAgo(n - 3 - k);
  const around = (mentions.repos[r.name] || []).filter((s) => s.date >= lo && s.date <= hi);
  return { k, date: isoDaysAgo(n - 1 - k), gain: r.daily[k], near: around.filter((s) => s.points >= HN_TRIGGER), weak: around.filter((s) => s.points < HN_TRIGGER) };
}

// —— 渲染 ——
function spark(daily, w) {
  const vals = daily.slice(-w);
  const bucket = w === 90 ? 3 : 1;
  const bars = [];
  for (let i = 0; i < vals.length; i += bucket) bars.push(vals.slice(i, i + bucket).reduce((a, b) => a + b, 0));
  const W = 132, H = 30;
  if (!bars.length) return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="暂无增星数据"><line class="base" x1="0" y1="${H - .5}" x2="${W}" y2="${H - .5}"/></svg>`;
  const max = Math.max(...bars, 1);
  const bw = W / bars.length, gap = bars.length > 20 ? 1 : 2;
  const rects = bars.map((v, i) => {
    const h = v ? Math.max(1.5, (v / max) * (H - 2)) : 0;
    return `<rect x="${(i * bw).toFixed(2)}" y="${(H - h).toFixed(2)}" width="${Math.max(bw - gap, 1).toFixed(2)}" height="${h.toFixed(2)}"/>`;
  }).join("");
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="近 ${w} 天每日增星"><line class="base" x1="0" y1="${H - .5}" x2="${W}" y2="${H - .5}"/>${rects}</svg>`;
}

function badges(r, { notes = false, newCutIso = isoDaysAgo(NEW_DAYS) } = {}) {
  const out = [];
  if (r.flags.includes("anomaly")) out.push(`<span class="badge badge-warn" title="${esc(r.flag_notes.join("；"))}">⚠ 异常增长${notes ? "：" + esc(r.flag_notes.join("；")) : ""}</span>`);
  const hn = hnTop(r, state.w);
  if (hn && hn.points >= HN_BADGE) {
    const hnUrl = safeHttps(hn.hn);
    const title = esc(mdOf(hn.date) + " · " + hn.title);
    out.push(hnUrl
      ? `<a class="badge badge-hn" href="${esc(hnUrl)}" target="_blank" rel="noopener noreferrer" title="${title}">HN ${hn.points}</a>`
      : `<span class="badge badge-hn" title="${title}">HN ${hn.points}</span>`);
  }
  if (r.accel >= 2 && r.hot) out.push(`<span class="badge badge-hot" title="本期增星是上一期的 ${r.accel.toFixed(1)} 倍（已平滑）">加速 ×${r.accel.toFixed(1)}</span>`);
  if (r.created >= newCutIso) out.push(`<span class="badge">新项目</span>`);
  if (r.flags.includes("collection")) out.push(`<span class="badge badge-dim">合集/教程</span>`);
  if (r.flags.includes("inactive")) out.push(`<span class="badge badge-dim">半年未更新</span>`);
  return out.join("");
}

function hasCmp(name) {
  const low = name.toLowerCase();
  return state.c.some((n) => n.toLowerCase() === low);
}
function cmpBtn(name, text = false) {
  const on = hasCmp(name);
  const label = text ? (on ? "移出对比" : "加入对比") : (on ? "⊖" : "⊕");
  return `<button type="button" class="cmp${text ? " cmp-text" : ""}" data-cmp="${esc(name)}" aria-pressed="${on}" title="${on ? "移出对比" : `加入对比（最多 ${MAX_CMP} 个）`}">${label}</button>`;
}

function syncCmpBtn(b, name) {
  const on = hasCmp(name);
  const text = b.classList.contains("cmp-text");
  b.setAttribute("aria-pressed", String(on));
  b.title = on ? "移出对比" : `加入对比（最多 ${MAX_CMP} 个）`;
  b.textContent = text ? (on ? "移出对比" : "加入对比") : (on ? "⊖" : "⊕");
}
function favBtn(name) {
  const on = favs.has(name);
  return `<button type="button" class="fav" data-fav="${esc(name)}" aria-pressed="${on}" aria-label="${on ? "取消关注" : "关注"}" title="${on ? "取消关注" : "关注"}">${on ? "★" : "☆"}</button>`;
}
function syncFavBtn(b, name) {
  const on = favs.has(name);
  const label = on ? "取消关注" : "关注";
  b.setAttribute("aria-pressed", String(on));
  b.setAttribute("aria-label", label);
  b.title = label;
  b.textContent = on ? "★" : "☆";
}

function filtered() {
  const q = state.q.trim().toLowerCase();
  const min = state.min ?? 0, max = state.max ?? Infinity;
  const onlyNew = state.f.includes("n");
  const onlyHn = state.f.includes("h");
  const newCutIso = isoDaysAgo(NEW_DAYS);
  const hidden = { c: 0, i: 0, a: 0 };
  const list = [];
  for (const r of repos) {
    if (domain.id === "fav" && !favs.has(r.name)) continue;
    if (r.stars < min || r.stars > max) continue;
    if (state.l && r.language !== state.l) continue;
    if (onlyNew && r.created < newCutIso) continue;
    if (onlyHn) {
      const hn = hnTop(r, state.w);
      if (!hn || hn.points < HN_BADGE) continue;
    }
    if (q && !(r.name.toLowerCase().includes(q) || r.description.toLowerCase().includes(q) || r.topics.some((t) => t.includes(q)))) continue;
    const h = hiddenBy(r);
    if (h) { hidden[h]++; continue; }
    list.push(r);
  }
  const key = KEYS[state.s];
  list.sort((a, b) => key(b) - key(a) || b.stars - a.stars);
  let prevRank = null;
  if (state.s !== "stars") {
    prevRank = new Map([...list].sort((a, b) => key(b.prev) - key(a.prev) || b.stars - a.stars).map((r, i) => [r.name, i]));
  }
  return { list, hidden, prevRank, newCutIso };
}

function renderRows() {
  const { list, hidden, prevRank, newCutIso } = filtered();
  const total = list.reduce((a, r) => a + r.gain, 0);
  const hid = [["c", "合集"], ["i", "不活跃"], ["a", "异常"]].filter(([k]) => hidden[k]).map(([k, t]) => `${t} ${hidden[k]}`);
  const missingFavs = domain.id === "fav" && byName.size ? [...favs].filter((n) => !byName.has(n)) : [];
  $("summary").innerHTML = `<b class="sum-domain">${esc(domain.name)}</b> ${esc(domain.description)}` +
    (list.length ? ` · 共 <b>${list.length}</b> 个仓库 · 近 ${state.w} 天合计增星 <b>${fmt(total)}</b>` : "") +
    (hid.length ? ` · <span class="sum-hidden">已隐藏 ${hid.join(" · ")}</span>` : "") +
    (missingFavs.length ? ` · <span class="sum-hidden">另有 ${missingFavs.length} 个已不在当前榜单</span>` : "");
  $("h-gain").textContent = `${state.w}天增星`;
  $("fav-tools").hidden = domain.id !== "fav";
  const pruneBtn = $("fav-prune");
  if (pruneBtn) {
    pruneBtn.hidden = !missingFavs.length;
    if (missingFavs.length) pruneBtn.textContent = `清理已下榜 (${missingFavs.length})`;
  }

  const html = list.slice(0, shown).map((r, i) => {
    const [owner, name] = r.name.split("/");
    const hot = r.rate >= 0.2;
    let move = "";
    if (prevRank) {
      const d = prevRank.get(r.name) - i;
      if (d > 0) move = `<span class="mv mv-up" title="比昨天上升 ${d} 名">▲${d}</span>`;
      else if (d < 0) move = `<span class="mv mv-down" title="比昨天下降 ${-d} 名">▼${-d}</span>`;
    }
    return `<div class="row${i < 30 ? " reveal" : ""}" role="row" tabindex="0" data-name="${esc(r.name)}" style="${i < 30 ? `animation-delay:${i * 18}ms` : ""}">
      <span class="rank" role="cell"><span class="rank-n">${i + 1}</span>${move}${favBtn(r.name)}${cmpBtn(r.name)}</span>
      <div class="repo" role="cell">
        <a class="repo-name" href="https://github.com/${esc(r.name)}" target="_blank" rel="noopener noreferrer"><span class="owner">${esc(owner)}/</span>${esc(name)}</a>
        ${r.description ? `<p class="repo-desc">${esc(r.description)}</p>` : ""}
        <div class="repo-meta">
          ${r.language ? `<span class="lang">${esc(r.language)}</span>` : ""}
          ${badges(r, { newCutIso })}
          <span>更新 ${esc(r.pushed)}</span>
        </div>
      </div>
      <div class="nums" role="none">
        <span class="num stars" role="cell" title="${r.stars.toLocaleString()}">${fmt(r.stars)}</span>
        <span class="num gain${r.gain ? "" : " zero"}" role="cell" title="${r.gain.toLocaleString()}">${r.gain ? "+" + fmt(r.gain) : "0"}</span>
        <span class="num rate${r.gain ? "" : " zero"}" role="cell">${r.gain ? `<span class="${hot ? "rate-hot" : ""}">${fmtPct(r.rate)}</span>` : "—"}</span>
      </div>
      <span class="spark-cell" role="cell">${spark(r.daily, state.w)}</span>
    </div>`;
  }).join("");
  let empty;
  if (domain.id === "fav" && !favs.size) {
    empty = "还没有关注的仓库。点每行排名旁边的 ☆ 就能收藏，收藏只存在这个浏览器里，也可点击右上角导入备份。";
  } else if (domain.id === "fav" && missingFavs.length === favs.size && missingFavs.length > 0) {
    const sample = missingFavs.slice(0, 5).map(esc).join("、") + (missingFavs.length > 5 ? " 等" : "");
    empty = `已关注的 ${favs.size} 个仓库目前均不在当前榜单中（可能已掉出收录门槛或已归档）：${sample}。可点击右上角「清理已下榜」移除。`;
  } else {
    empty = "没有符合条件的仓库，放宽一下筛选试试。";
  }
  $("rows").innerHTML = html || `<p class="empty">${empty}</p>`;
  $("more").hidden = list.length <= shown;
  $("more").textContent = `显示更多（还有 ${list.length - shown} 个）`;
  return list.length;
}

function renderTicker() {
  const top = repos.filter((r) => r.gain > 0 && visible(r)).sort((a, b) => b.gain - a.gain).slice(0, 16);
  const wrap = $("ticker")?.parentElement;
  if (!top.length) {
    $("ticker").innerHTML = "";
    if (wrap) wrap.hidden = true;
    return;
  }
  if (wrap) wrap.hidden = false;
  const items = top.map((r) => `<span class="ticker-item"><b>${esc(r.name)}</b><span class="up">▲ +${fmt(r.gain)} ${fmtPct(r.rate)}</span></span>`).join("");
  $("ticker").innerHTML = items + items;
}

function renderRange() {
  const lo = state.min ?? bounds[0], hi = state.max ?? bounds[1];
  const a = valToPos(Math.max(lo, bounds[0])), b = state.max == null ? SLIDER_MAX : valToPos(Math.min(hi, bounds[1]));
  $("range-min").value = a; $("range-max").value = b;
  // 两个滑块叠在一起时，让下限滑块浮在上面，否则拖到右端后被上限滑块盖住拖不回来
  $("range-min").style.zIndex = a > SLIDER_MAX / 2 ? 2 : "";
  $("range-fill").style.left = (a / SLIDER_MAX) * 100 + "%";
  $("range-fill").style.right = (100 - (b / SLIDER_MAX) * 100) + "%";
  $("range-out").textContent = `${fmt(Math.max(lo, bounds[0]))} – ${state.max == null ? "不限" : fmt(hi)}`;
}

function renderControls() {
  for (const b of document.querySelectorAll("#domains button")) b.setAttribute("aria-pressed", b.dataset.v === state.d);
  for (const b of document.querySelectorAll("#window button")) b.setAttribute("aria-pressed", +b.dataset.v === state.w);
  for (const b of document.querySelectorAll("#sort button")) b.setAttribute("aria-pressed", b.dataset.v === state.s);
  for (const col of document.querySelectorAll("#board [data-sort-col]")) {
    if (col.dataset.sortCol === state.s) col.setAttribute("aria-sort", "descending");
    else col.removeAttribute("aria-sort");
  }
  for (const b of document.querySelectorAll("#flags button")) {
    b.setAttribute("aria-pressed", state.f.includes(b.dataset.v));
    const off = b.dataset.v === "c" && domain.id === "learning";
    b.disabled = off;
    b.title = off ? "学习资源领域本身就是教程合集，不做隐藏" : b.dataset.title;
  }
  $("q").value = state.q;
  renderRange();
}

function renderFavCount() {
  const el = $("fav-count");
  if (el) el.textContent = favs.size;
}

function refresh({ ticker = false, push = false, announceText = "" } = {}) {
  shown = PAGE;
  writeHash({ push });
  renderControls();
  if (ticker) renderTicker();
  const count = renderRows();
  if (announceText) announce(`${announceText}，共 ${count} 个仓库`);
}

function applySort(nextSort) {
  if (!(nextSort in KEYS) || state.s === nextSort) return;
  state.s = nextSort;
  refresh({ announceText: `已按${SORT_NAMES[nextSort]}降序排列` });
}

function syncScopeMeta() {
  const scope = domain.id === "fav" ? repos.filter((r) => favs.has(r.name)) : repos;
  if (domain.id === "fav" && !scope.length) {
    bounds = [1, 10];
  } else {
    let minStars = Infinity, maxStars = 0;
    for (const r of scope) {
      if (r.stars < minStars) minStars = r.stars;
      if (r.stars > maxStars) maxStars = r.stars;
    }
    const floor = domain.id === "fav"
      ? minStars
      : (VIRTUAL[domain.id] ? Math.min(...index.domains.map((d) => d.min_stars)) : domain.min_stars);
    const lo = Math.max(floor, 1);
    const hiBase = scope.length ? maxStars : lo * 10;
    bounds = [lo, Math.max(nice(hiBase * 1.05), lo)];
  }
  const langs = {};
  for (const r of scope) if (r.language) langs[r.language] = (langs[r.language] || 0) + 1;
  $("lang").innerHTML = `<option value="">全部</option>` + Object.entries(langs).sort((a, b) => b[1] - a[1])
    .map(([l, n]) => `<option value="${esc(l)}">${esc(l)} (${n})</option>`).join("");
  if (state.l && !langs[state.l]) state.l = "";
  $("lang").value = state.l;
}

async function selectDomain(id, { keepFilters = false, push = false } = {}) {
  const nextDomain = VIRTUAL[id] || domainById[id] || index.domains[0];
  const fileKey = VIRTUAL[nextDomain.id] ? "all" : nextDomain.id;
  const seq = ++loadSeq;
  const board = $("board");

  // 立即更新选中态并给出加载提示，防止 6MB all.json 加载期间界面假死
  for (const b of document.querySelectorAll("#domains button")) b.setAttribute("aria-pressed", b.dataset.v === nextDomain.id);
  if (!cache[fileKey]) {
    board.setAttribute("aria-busy", "true");
    $("summary").innerHTML = `<b class="sum-domain">${esc(nextDomain.name)}</b> 正在载入数据…`;
  }

  let loaded;
  try {
    loaded = await loadFile(fileKey);
  } catch (err) {
    if (seq === loadSeq) {
      board.removeAttribute("aria-busy");
      $("rows").innerHTML = `<p class="empty">加载 ${esc(nextDomain.name)} 失败：${esc(err.message)}</p>`;
    }
    return;
  }
  if (seq !== loadSeq) return; // 已有更新的切换请求，丢弃过时结果
  board.removeAttribute("aria-busy");

  domain = nextDomain;
  state.d = domain.id;
  repos = loaded;
  byName = new Map(repos.map((r) => [r.name, r]));
  if (!keepFilters) { state.min = null; state.max = null; state.l = ""; state.q = ""; }
  syncScopeMeta();

  computeWindow();
  refresh({ ticker: true, push, announceText: `已切换到${domain.name}` });
}

// —— 详情面板与交互式图表 ——
function attachChartHover(box, { count, leftPad, rightPad, viewW, xOf, renderTip }) {
  const svg = box.querySelector("svg");
  const tip = box.querySelector(".chart-tip");
  const line = box.querySelector(".crosshair");
  if (!svg || !tip || !line || count < 1) return;

  const showAt = (clientX) => {
    const rect = svg.getBoundingClientRect();
    if (!rect.width) return;
    const vx = ((clientX - rect.left) / rect.width) * viewW;
    const clamped = Math.max(leftPad, Math.min(viewW - rightPad, vx));
    const span = Math.max(viewW - leftPad - rightPad, 1);
    const ratio = (clamped - leftPad) / span;
    const k = Math.max(0, Math.min(count - 1, Math.round(ratio * (count - 1))));
    const cx = xOf(k);
    line.setAttribute("x1", cx.toFixed(1));
    line.setAttribute("x2", cx.toFixed(1));
    line.removeAttribute("hidden");
    tip.innerHTML = renderTip(k);
    tip.hidden = false;
    // 贴近右半边时翻到左侧显示，避免遮挡或溢出
    const flipLeft = ratio > 0.55;
    tip.style.left = flipLeft ? "8px" : "auto";
    tip.style.right = flipLeft ? "auto" : "8px";
  };
  const hide = () => {
    tip.hidden = true;
    line.setAttribute("hidden", "");
  };

  box.addEventListener("pointermove", (e) => showAt(e.clientX));
  box.addEventListener("pointerdown", (e) => showAt(e.clientX));
  box.addEventListener("pointerleave", hide);
}

function bigChart(r) {
  const W = 720, H = 168, top = 14, bottom = 22, ch = H - top - bottom;
  const n = r.daily.length;
  if (!n) return `<div class="chart-box" id="dt-chart-box"><svg class="dt-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="暂无增星数据"><line class="axis" x1="0" y1="${top + ch + .5}" x2="${W}" y2="${top + ch + .5}"/><text x="${W / 2}" y="${top + ch / 2}" text-anchor="middle">暂无每日增星数据</text></svg><div class="chart-tip" hidden></div></div>`;
  const bw = W / n, max = Math.max(...r.daily, 1);
  const last = new Date(index.last_day + "T00:00:00Z");
  const dayOf = (k) => new Date(last.getTime() - (n - 1 - k) * 86400000);
  const md = (d) => `${d.getUTCMonth() + 1}/${d.getUTCDate()}`;
  const tickSet = new Set(chartTickIndices(n, (k) => dayOf(k).getUTCDate() === 1));
  let ticks = "";
  const bars = r.daily.map((v, k) => {
    const d = dayOf(k);
    if (tickSet.has(k)) {
      ticks += `<line class="tick" x1="${k * bw}" y1="${top}" x2="${k * bw}" y2="${H - bottom + 4}"/><text x="${k * bw + 3}" y="${H - 6}">${md(d)}</text>`;
    }
    const h = v ? Math.max(1.5, (v / max) * ch) : 0;
    return `<rect x="${(k * bw + .5).toFixed(2)}" y="${(top + ch - h).toFixed(2)}" width="${Math.max(bw - 1, 1).toFixed(2)}" height="${h.toFixed(2)}"><title>${md(d)} · +${v.toLocaleString()}</title></rect>`;
  }).join("");
  const winX = Math.max(0, n - state.w) * bw;
  const marks = (mentions.repos[r.name] || []).filter((s) => s.points >= 10).map((s) => {
    const k = n - 1 - Math.round((Date.parse(index.last_day) - Date.parse(s.date)) / 86400000);
    if (k < 0 || k >= n) return "";
    return `<g class="hn-mark"><circle cx="${(k * bw + bw / 2).toFixed(1)}" cy="${top + 6}" r="${Math.min(3 + Math.sqrt(s.points) / 3, 8).toFixed(1)}"/><title>HN ${s.points} 分 · ${mdOf(s.date)} · ${esc(s.title)}</title></g>`;
  }).join("");
  return `<div class="chart-box" id="dt-chart-box"><svg class="dt-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="近 90 天每日增星">
    <rect class="win" x="${winX}" y="${top}" width="${W - winX}" height="${ch}"/>
    ${ticks}<line class="axis" x1="0" y1="${top + ch + .5}" x2="${W}" y2="${top + ch + .5}"/>
    <text class="ymax" x="${W - 2}" y="${top - 3}" text-anchor="end">峰值 +${max.toLocaleString()}/天</text>${bars}${marks}
    <line class="crosshair" x1="0" y1="${top}" x2="0" y2="${top + ch}" hidden/>
  </svg><div class="chart-tip" hidden></div></div>`;
}

function whyHtml(r) {
  const p = peakOf(r);
  const ms = mentions.repos[r.name] || [];
  const top = [...p.near].sort((a, b) => b.points - a.points)[0];
  const head = p.gain > 0 && p.date ? `峰值在 <b>${mdOf(p.date)}</b>，单日 +${p.gain.toLocaleString()}。` : "";
  let line;
  const topUrl = top ? safeHttps(top.hn) : null;
  const topTitle = top ? (topUrl ? `<a href="${esc(topUrl)}" target="_blank" rel="noopener noreferrer">「${esc(top.title)}」</a>` : `「${esc(top.title)}」`) : "";
  if (!p.gain) line = "近 90 天没有新增星标。";
  else if (top) line = `${head}前后几天上了 Hacker News：${topTitle}，${top.points} 分 · ${top.comments} 条评论。`;
  else if (p.weak.length) line = `${head}前后几天 HN 上只有低分帖子（最高 ${Math.max(...p.weak.map((x) => x.points))} 分），不太像是引爆点，热度可能来自 X、Reddit、公众号等其他渠道。`;
  else if (mentions.min_gain_90 == null) line = `${head}还没有抓取 Hacker News 数据（运行 scripts/mentions.py）。`;
  else if (mentions.min_gain_90 > 0 && sum(r.daily, 0, r.daily.length) < mentions.min_gain_90) line = `${head}90 天增星不到 ${mentions.min_gain_90}，没有查询 Hacker News。`;
  else line = `${head}前后几天 Hacker News 上没有直接链接到这个仓库的帖子，热度可能来自 X、Reddit、公众号等其他渠道。`;
  const list = ms.slice(0, 6).map((s) => {
    const u = safeHttps(s.hn);
    const title = u ? `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">${esc(s.title)}</a>` : `<span>${esc(s.title)}</span>`;
    return `<li><span class="hn-date">${mdOf(s.date)}</span>${title}<span class="hn-pts">${s.points} 分 · ${s.comments} 评论</span></li>`;
  }).join("");
  return `<section class="dt-why"><h3>为什么在涨</h3><p>${line}</p>${list ? `<ul class="hn-list">${list}</ul><p class="hn-note">只收录链接直接指向这个仓库的 HN 帖子（近 90 天）。</p>` : ""}</section>`;
}

function openDetail(name, { reopen = true } = {}) {
  const r = byName.get(name);
  if (!r) return;
  activeDetailName = r.name;
  const [owner, repo] = r.name.split("/");
  const g = (w) => sum(r.daily, r.daily.length - w, r.daily.length);
  const stat = (k, v) => `<div><dt>${k}</dt><dd>${v}</dd></div>`;
  $("detail").innerHTML = `
    <div class="dt-head">
      <div class="dt-title"><span class="dt-owner">${esc(owner)}/</span><h2 id="detail-title">${esc(repo)}</h2></div>
      <div class="dt-actions">${cmpBtn(r.name, true)}${favBtn(r.name)}<button type="button" class="dt-close" aria-label="关闭">✕</button></div>
    </div>
    ${r.description ? `<p class="dt-desc">${esc(r.description)}</p>` : ""}
    <div class="repo-meta dt-badges">${r.language ? `<span class="lang">${esc(r.language)}</span>` : ""}${badges(r, { notes: true })}</div>
    <dl class="dt-stats">
      ${stat("总星", r.stars.toLocaleString())}${stat("Fork", r.forks.toLocaleString())}
      ${stat("7 天增星", "+" + g(7).toLocaleString())}${stat("30 天增星", "+" + g(30).toLocaleString())}${stat("90 天增星", "+" + g(90).toLocaleString())}
      ${stat("创建", esc(r.created))}${stat("最近推送", esc(r.pushed))}
    </dl>
    <figure class="dt-chart">${bigChart(r)}<figcaption>近 90 天每日增星，浅色区域是当前 ${state.w} 天窗口，数据截至 ${esc(index.last_day)}（UTC）；鼠标悬停或轻触查看单日明细</figcaption></figure>
    ${whyHtml(r)}
    <div class="dt-row"><span class="dt-label">所属领域</span><div class="dt-chips">${
      r.domains.map((id) => `<button type="button" data-goto="${esc(id)}">${esc(domainById[id]?.name ?? id)}</button>`).join("")}</div></div>
    ${r.topics.length ? `<div class="dt-row"><span class="dt-label">Topics</span><div class="dt-topics">${r.topics.map((t) => `<span>${esc(t)}</span>`).join("")}</div></div>` : ""}
    <a class="dt-link" href="https://github.com/${esc(r.name)}" target="_blank" rel="noopener noreferrer">在 GitHub 上打开 ↗</a>`;

  const n = r.daily.length;
  if (n > 0) {
    const bw = 720 / n;
    const hnByDate = new Map();
    for (const s of mentions.repos[r.name] || []) {
      if (!hnByDate.has(s.date) || s.points > hnByDate.get(s.date).points) hnByDate.set(s.date, s);
    }
    attachChartHover($("dt-chart-box"), {
      count: n, leftPad: 0, rightPad: 0, viewW: 720,
      xOf: (k) => k * bw + bw / 2,
      renderTip: (k) => {
        const iso = isoDaysAgo(n - 1 - k);
        const hn = hnByDate.get(iso);
        return `<div class="tip-d">${esc(iso)} · +${r.daily[k].toLocaleString()} ★</div>` +
          (hn ? `<div class="tip-hn">HN ${hn.points} 分：${esc(hn.title)}</div>` : "");
      },
    });
  }
  if (reopen && !$("detail").open) $("detail").showModal();
}

// —— 多仓库对比 ——
let cmpMode = "cum";
let cmpList = [];
let cmpMissing = [];

function renderTray() {
  clearTimeout(trayTimer);
  $("tray").hidden = !state.c.length;
  $("tray-items").innerHTML = state.c.map((n, i) =>
    `<span class="tray-item"><i style="background:var(--s${i + 1})"></i>${esc(n)}<button type="button" data-uncmp="${esc(n)}" aria-label="移出对比">×</button></span>`).join("");
  $("tray-open").disabled = state.c.length < 2;
  $("tray-open").textContent = state.c.length < 2 ? "再选 1 个" : `对比 ${state.c.length} 个`;
}

function toggleCmp(name) {
  const low = name.toLowerCase();
  if (hasCmp(name)) state.c = state.c.filter((n) => n.toLowerCase() !== low);
  else if (state.c.length >= MAX_CMP) {
    $("tray-open").textContent = `最多 ${MAX_CMP} 个`;
    clearTimeout(trayTimer);
    trayTimer = setTimeout(() => { $("tray-open").textContent = `对比 ${state.c.length} 个`; }, 1500);
    return;
  } else state.c = [...state.c, name];
  writeHash();
  for (const b of document.querySelectorAll(".cmp[data-cmp]")) {
    if (b.dataset.cmp.toLowerCase() === low) syncCmpBtn(b, b.dataset.cmp);
  }
  renderTray();
}

function compareSeries(list) {
  return list.map((r) => cmpMode === "cum"
    ? r.daily.map((_, k) => sum(r.daily, 0, k + 1))
    : r.daily.map((_, k) => sum(r.daily, k - 6, k + 1) / Math.min(k + 1, 7)));
}

function compareChart(list, series) {
  const W = 720, H = 240, L = 46, R = 10, T = 12, B = 24, cw = W - L - R, ch = H - T - B;
  const n = list[0].daily.length;
  if (!n) return `<div class="chart-box" id="cmp-chart-box"><svg class="dt-svg cmp-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="暂无对比数据"><text x="${W / 2}" y="${H / 2}" text-anchor="middle">暂无对比数据</text></svg><div class="chart-tip" hidden></div></div>`;
  const max = Math.max(1, ...series.flat());
  const denom = Math.max(n - 1, 1);
  const x = (k) => L + (k / denom) * cw, y = (v) => T + ch - (v / max) * ch;
  let grid = "";
  for (let i = 0; i <= 4; i++) {
    const v = (max * i) / 4;
    grid += `<line class="grid" x1="${L}" y1="${y(v)}" x2="${W - R}" y2="${y(v)}"/><text x="${L - 6}" y="${y(v) + 3}" text-anchor="end">${fmt(Math.round(v))}</text>`;
  }
  const tickIndices = chartTickIndices(n, (k) => isoDaysAgo(n - 1 - k).endsWith("-01"));
  const ticks = tickIndices.map((k) => `<text x="${x(k)}" y="${H - 6}">${mdOf(isoDaysAgo(n - 1 - k))}</text>`).join("");
  const lines = series.map((sr, i) => `<polyline class="ln" style="stroke:var(--s${i + 1})" points="${sr.map((v, k) => `${x(k).toFixed(1)},${y(v).toFixed(1)}`).join(" ")}"/>`).join("");
  return `<div class="chart-box" id="cmp-chart-box"><svg class="dt-svg cmp-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="对比曲线">${grid}${ticks}${lines}<line class="crosshair" x1="${L}" y1="${T}" x2="${L}" y2="${T + ch}" hidden/></svg><div class="chart-tip" hidden></div></div>`;
}

function renderCompare() {
  const series = compareSeries(cmpList);
  const hasAnomaly = cmpList.some((r) => r.flags.includes("anomaly"));
  const rows = cmpList.map((r, i) => {
    const m = metrics(r, state.w, 0), p = peakOf(r), hn = hnTop(r, state.w);
    const hnUrl = hn ? safeHttps(hn.hn) : null;
    const g = (w) => "+" + sum(r.daily, r.daily.length - w, r.daily.length).toLocaleString();
    return `<tr>
      <th scope="row"><i style="background:var(--s${i + 1})"></i><a href="https://github.com/${esc(r.name)}" target="_blank" rel="noopener noreferrer">${esc(r.name)}</a></th>
      <td>${r.stars.toLocaleString()}</td><td>${g(7)}</td><td>${g(30)}</td><td>${g(90)}</td>
      <td>${m.gain > 0 ? fmtPct(m.rate) : "—"}</td><td>×${m.accel.toFixed(1)}</td>
      <td>${p.gain > 0 && p.date ? `${mdOf(p.date)} +${p.gain.toLocaleString()}${p.near.length ? " · HN" : ""}` : "—"}</td>
      <td>${hn ? (hnUrl ? `<a href="${esc(hnUrl)}" target="_blank" rel="noopener noreferrer">${hn.points}</a>` : `${hn.points}`) : "—"}</td>
      ${hasAnomaly ? `<td>${r.flags.includes("anomaly") ? `<span class="badge badge-warn" title="${esc(r.flag_notes.join("；"))}">⚠ 异常</span>` : ""}</td>` : ""}
    </tr>`;
  }).join("");
  $("compare").innerHTML = `
    <div class="dt-head">
      <div class="dt-title"><h2 id="compare-title">对比 ${cmpList.length} 个仓库</h2></div>
      <div class="dt-actions">
        <div class="seg" id="cmp-mode"><button type="button" data-v="cum" aria-pressed="${cmpMode === "cum"}">累计增星</button><button type="button" data-v="ma" aria-pressed="${cmpMode === "ma"}">每日增星（7 日均）</button></div>
        <button type="button" class="btn-ghost" id="cmp-share">复制链接</button>
        <button type="button" class="dt-close" aria-label="关闭">✕</button>
      </div>
    </div>
    <figure class="dt-chart">${compareChart(cmpList, series)}<figcaption>近 90 天，数据截至 ${esc(index.last_day)}（UTC）；鼠标悬停或轻触查看当天各仓库数值</figcaption></figure>
    <div class="cmp-wrap"><table class="cmp-table">
      <thead><tr><th>仓库</th><th>总星</th><th>7 天</th><th>30 天</th><th>90 天</th><th>增速（${state.w} 天）</th><th>加速</th><th>单日峰值</th><th>HN 最高分</th>${hasAnomaly ? "<th></th>" : ""}</tr></thead>
      <tbody>${rows}</tbody>
    </table></div>
    ${cmpMissing.length ? `<p class="cmp-missing">未在当前数据中找到：${esc(cmpMissing.join("、"))}</p>` : ""}`;

  const n = cmpList[0].daily.length;
  const denom = Math.max(n - 1, 1);
  if (n > 0) {
    attachChartHover($("cmp-chart-box"), {
      count: n, leftPad: 46, rightPad: 10, viewW: 720,
      xOf: (k) => 46 + (k / denom) * (720 - 46 - 10),
      renderTip: (k) => {
        const iso = isoDaysAgo(n - 1 - k);
        const lines = cmpList.map((r, i) => {
          const val = cmpMode === "cum" ? "+" + series[i][k].toLocaleString() : "+" + series[i][k].toFixed(0) + "/天";
          return `<div class="tip-row"><i style="background:var(--s${i + 1})"></i><span>${esc(r.name)}</span><b>${val}</b></div>`;
        }).join("");
        return `<div class="tip-d">${esc(iso)}</div>${lines}`;
      },
    });
  }
}

async function openCompare() {
  const byLowCur = new Map();
  for (const [k, v] of byName) byLowCur.set(k.toLowerCase(), v);
  let byLowAll = null;
  if (!state.c.every((n) => byLowCur.has(n.toLowerCase()))) {
    try {
      byLowAll = new Map((await loadFile("all")).map((r) => [r.name.toLowerCase(), r]));
    } catch (err) {
      const msg = `加载对比数据失败：${err.message}`;
      showToast(msg, true);
      announce(msg);
      return;
    }
  }
  cmpList = [];
  cmpMissing = [];
  const seen = new Set();
  for (const n of state.c) {
    const low = n.toLowerCase();
    if (seen.has(low)) continue;
    seen.add(low);
    const item = byLowCur.get(low) || byLowAll?.get(low);
    if (item) cmpList.push(item);
    else cmpMissing.push(n);
  }
  if (cmpList.length < 2) {
    showToast("有效对比仓库不足 2 个", true);
    announce("有效对比仓库不足 2 个");
    return;
  }
  renderCompare();
  if (!$("compare").open) $("compare").showModal();
}

// —— 关注导入导出 ——
function exportFavs() {
  const blob = new Blob([JSON.stringify({ exported: new Date().toISOString(), repos: [...favs] }, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `xingshi-favs-${index?.last_day || "backup"}.json`;
  a.click();
  URL.revokeObjectURL(url);
}
async function importFavs(file) {
  if (!file) return;
  if (favsCorrupt) {
    showFavFeedback("本地关注数据已损坏，已暂停导入覆写；请先清理浏览器存储中的 radar.favs。", true);
    return;
  }
  try {
    const parsed = JSON.parse(await file.text());
    const { next, valid, added } = mergeFavImport(favs, parsed);
    favs = next;
    const saved = saveFavs();
    renderFavCount();
    if (domain?.id === "fav") { syncScopeMeta(); renderRange(); renderTicker(); }
    renderRows();
    if (!valid) showFavFeedback("未找到有效的仓库名（格式需为 owner/repo）", true);
    else if (!added) showFavFeedback("未新增（所选仓库均已在关注列表中）");
    else if (!saved.ok) showFavFeedback(`已载入 ${added} 个（浏览器限制无法持久化，仅本次有效）`, true);
    else showFavFeedback(`已新增 ${added} 个关注仓库`);
  } catch (e) {
    showFavFeedback(`导入失败：${e.message}`, true);
  }
}
function pruneMissingFavs() {
  if (favsCorrupt) {
    showFavFeedback("本地关注数据已损坏，已暂停清理操作以免覆盖原记录。", true);
    return;
  }
  if (!byName.size) {
    showFavFeedback("当前榜单数据尚未加载完成，已中止清理。", true);
    return;
  }
  const missing = [...favs].filter((n) => !byName.has(n));
  if (!missing.length) return;
  for (const n of missing) favs.delete(n);
  const saved = saveFavs();
  renderFavCount();
  if (domain?.id === "fav") { syncScopeMeta(); renderRange(); renderTicker(); renderRows(); }
  if (!saved.ok) showFavFeedback(`已从当前视图移除 ${missing.length} 个（浏览器存储受限，刷新后可能恢复）`, true);
  else showFavFeedback(`已清理 ${missing.length} 个已下榜关注`);
}

// —— 对话框 light-dismiss 兜底（仅在浏览器不支持 closedby 属性时启用） ——
function installDialogLightDismissFallback(dialog) {
  if ("closedBy" in HTMLDialogElement.prototype) return;
  dialog.addEventListener("click", (e) => {
    if (e.target !== dialog) return;
    const rect = dialog.getBoundingClientRect();
    const inside = rect.top <= e.clientY && e.clientY <= rect.bottom && rect.left <= e.clientX && e.clientX <= rect.right;
    if (!inside) dialog.close();
  });
}

// —— 事件 ——
function bindSeg(id, apply) {
  $(id).addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (b && !b.disabled) apply(b.dataset.v);
  });
}
function toggleFav(name) {
  if (favsCorrupt) {
    const msg = "本地关注数据（radar.favs）已损坏，已暂停自动保存以免覆盖原记录。";
    showToast(msg, true);
    announce(msg);
    return;
  }
  if (favs.has(name)) favs.delete(name); else favs.add(name);
  const saved = saveFavs();
  if (!saved.ok) {
    const msg = saved.reason === "quota"
      ? "浏览器存储空间已满，本次关注变更仅在当前页面有效（刷新后不保留）。"
      : "浏览器限制本地存储，本次关注变更仅在当前页面有效（刷新后不保留）。";
    showToast(msg, true);
    announce(msg);
  }
  for (const b of document.querySelectorAll(`.fav[data-fav="${CSS.escape(name)}"]`)) syncFavBtn(b, name);
  renderFavCount();
  if (domain?.id === "fav" && !$("detail").open) { syncScopeMeta(); renderRange(); renderTicker(); renderRows(); }
}
function bind() {
  $("theme-toggle").addEventListener("click", toggleTheme);
  window.addEventListener("storage", (e) => {
    if (e.key === THEME_KEY) setSchemeMeta(e.newValue);
    if (e.key === FAV_KEY) {
      favs = loadFavs();
      renderFavCount();
      for (const b of document.querySelectorAll(".fav[data-fav]")) syncFavBtn(b, b.dataset.fav);
      if (domain?.id === "fav") { syncScopeMeta(); renderRange(); renderTicker(); renderRows(); }
      refreshBanner();
    }
  });

  bindSeg("domains", (v) => v !== state.d && selectDomain(v, { push: true }));
  bindSeg("window", (v) => { state.w = +v; computeWindow(); refresh({ ticker: true, announceText: `窗口已切换为近 ${state.w} 天` }); });
  bindSeg("sort", (v) => applySort(v));
  bindSeg("flags", (v) => { state.f = state.f.includes(v) ? state.f.replaceAll(v, "") : state.f + v; refresh({ ticker: true }); });
  for (const b of document.querySelectorAll("#flags button")) b.dataset.title = b.title;
  $("lang").addEventListener("change", (e) => { state.l = e.target.value; refresh(); });
  let t;
  $("q").addEventListener("input", (e) => { clearTimeout(t); t = setTimeout(() => { state.q = e.target.value; refresh(); }, 150); });

  // 表头排序：优先使用标准 Invoker Commands，缺失时降级为 click 监听
  const board = $("board");
  board.addEventListener("command", (e) => {
    if (e.command === "--sort" && e.source?.dataset.sort) applySort(e.source.dataset.sort);
  });
  if (!("commandForElement" in HTMLButtonElement.prototype)) {
    for (const btn of board.querySelectorAll('button[command="--sort"]')) {
      btn.addEventListener("click", () => applySort(btn.dataset.sort));
    }
  }

  const onRange = (which) => () => {
    let a = +$("range-min").value, b = +$("range-max").value;
    if (a > b) { if (which === "min") a = b; else b = a; }
    state.min = a === 0 ? null : posToVal(a);
    state.max = b === SLIDER_MAX ? null : posToVal(b);
    shown = PAGE;
    renderRange();
    if (!rangeRaf) {
      rangeRaf = requestAnimationFrame(() => { rangeRaf = 0; renderRows(); });
    }
  };
  $("range-min").addEventListener("input", onRange("min"));
  $("range-max").addEventListener("input", onRange("max"));
  for (const id of ["range-min", "range-max"]) $(id).addEventListener("change", () => writeHash());
  $("more").addEventListener("click", () => { shown += PAGE; renderRows(); });

  $("fav-prune")?.addEventListener("click", pruneMissingFavs);
  $("fav-export").addEventListener("click", exportFavs);
  $("fav-import").addEventListener("click", () => $("fav-file").click());
  $("fav-file").addEventListener("change", (e) => { importFavs(e.target.files?.[0]); e.target.value = ""; });

  document.addEventListener("click", (e) => {
    const f = e.target.closest(".fav");
    if (f) toggleFav(f.dataset.fav);
    const c = e.target.closest(".cmp");
    if (c) toggleCmp(c.dataset.cmp);
    const u = e.target.closest("[data-uncmp]");
    if (u) toggleCmp(u.dataset.uncmp);
  });
  $("tray-open").addEventListener("click", openCompare);
  $("tray-clear").addEventListener("click", () => {
    const old = state.c;
    state.c = [];
    writeHash();
    for (const n of old) for (const b of document.querySelectorAll(`.cmp[data-cmp="${CSS.escape(n)}"]`)) syncCmpBtn(b, n);
    renderTray();
  });

  const cmpDlg = $("compare");
  installDialogLightDismissFallback(cmpDlg);
  cmpDlg.addEventListener("click", async (e) => {
    if (e.target.closest(".dt-close")) { cmpDlg.close(); return; }
    const m = e.target.closest("#cmp-mode button");
    if (m) { cmpMode = m.dataset.v; renderCompare(); return; }
    const share = e.target.closest("#cmp-share");
    if (share) {
      try {
        await navigator.clipboard.writeText(location.href);
        share.textContent = "已复制 ✓";
        setTimeout(() => { if (share.isConnected) share.textContent = "复制链接"; }, 1500);
      } catch {
        prompt("复制下方对比链接：", location.href);
      }
    }
  });

  $("rows").addEventListener("click", (e) => {
    if (e.target.closest("a, button")) return;
    const row = e.target.closest(".row[data-name]");
    if (row) openDetail(row.dataset.name);
  });
  $("rows").addEventListener("keydown", (e) => {
    if ((e.key === "Enter" || e.key === " ") && e.target.matches(".row[data-name]")) {
      e.preventDefault();
      openDetail(e.target.dataset.name);
    }
  });

  const dl = $("detail");
  installDialogLightDismissFallback(dl);
  dl.addEventListener("click", (e) => {
    if (e.target.closest(".dt-close")) { dl.close(); return; }
    const go = e.target.closest("[data-goto]");
    if (go) { dl.close(); selectDomain(go.dataset.goto, { push: true }); window.scrollTo({ top: 0, behavior: "smooth" }); }
  });
  dl.addEventListener("close", () => {
    activeDetailName = null;
    if (domain?.id === "fav") { syncScopeMeta(); renderRange(); renderTicker(); renderRows(); }
  });

  // 支持浏览器前进/后退或直接修改 URL hash
  window.addEventListener("popstate", () => {
    if ($("detail").open) $("detail").close();
    if ($("compare").open) $("compare").close();
    const prevDomain = state.d;
    readHash();
    renderTray();
    if (state.d !== prevDomain) {
      selectDomain(state.d, { keepFilters: true, push: false });
    } else {
      computeWindow();
      refresh({ ticker: true, push: false });
    }
  });
}

async function main() {
  readHash();
  // 并行拉取 index.json 与首屏领域 JSON（默认首页预拉 gh-trending），不让 mentions.json 阻塞首屏渲染
  const prefetchFile = state.d && DOMAIN_ID_RE.test(state.d) ? (VIRTUAL[state.d] ? "all" : state.d) : DEFAULT_DOMAIN;
  const mentionsPromise = fetch("data/mentions.json", { cache: "no-cache" })
    .then(async (res) => (res.ok ? await res.json() : null))
    .catch(() => null);
  const [idxRes] = await Promise.all([
    fetch("data/index.json", { cache: "no-cache" }),
    loadFile(prefetchFile).catch(() => null),
  ]);
  if (!idxRes.ok) throw new Error(`data/index.json ${idxRes.status}`);
  index = await idxRes.json();
  domainById = Object.fromEntries(index.domains.map((d) => [d.id, d]));
  if (state.f.includes("h")) {
    const m = await mentionsPromise;
    if (m && m.repos) mentions = m;
  } else {
    mentionsPromise.then((m) => {
      if (!m || !m.repos) return;
      mentions = m;
      if (domain) renderRows();
      if ($("detail").open && activeDetailName) openDetail(activeDetailName, { reopen: false });
      if ($("compare").open && cmpList.length >= 2) renderCompare();
    });
  }
  const up = new Date(index.updated);
  const asOf = index.last_day ? ` · 数据截至 ${index.last_day}` : "";
  $("updated").textContent = `更新于 ${up.toLocaleString("zh-CN", { hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })}${asOf}`;
  refreshBanner();

  const groups = new Map([["总览", [
    `<button type="button" data-v="all" title="${esc(VIRTUAL.all.description)}">全部领域<span class="d-count">${index.repos}</span></button>`,
    `<button type="button" data-v="fav" title="${esc(VIRTUAL.fav.description)}">★ 我的关注<span class="d-count" id="fav-count">${favs.size}</span></button>`,
  ]]]);
  for (const d of index.domains) {
    if (!groups.has(d.group)) groups.set(d.group, []);
    groups.get(d.group).push(`<button type="button" data-v="${esc(d.id)}" title="${esc(d.description)} · ≥${fmt(d.min_stars)}★">${esc(d.name)}<span class="d-count">${d.count}</span></button>`);
  }
  $("domains").innerHTML = [...groups].map(([g, chips]) => `<div class="grp"><span class="grp-name">${esc(g)}</span><div class="chips">${chips.join("")}</div></div>`).join("");
  $("stat").innerHTML = `<span><b>${index.domains.length}</b>个领域</span><span><b>${index.repos.toLocaleString()}</b>个仓库</span>`;
  bind();
  await selectDomain(state.d, { keepFilters: true, push: false });
  renderTray();
  document.querySelector("#domains button[aria-pressed='true']")?.scrollIntoView({ block: "nearest", inline: "center" });
  if (state.c.length >= 2) {
    await openCompare();
  }
}

if (typeof window !== "undefined") {
  main().catch((e) => {
    $("rows").innerHTML = `<p class="empty">数据加载失败：${esc(e.message)}</p>`;
  });
} else if (typeof module !== "undefined") {
  module.exports = {
    metrics, fmt, fmtPct, sum, nice,
    safeHttps, parseNum, staleDaysFrom, chartTickIndices, parseHashState,
    loadFavsFrom, saveFavsTo, mergeFavImport, DOMAIN_ID_RE,
  };
}
