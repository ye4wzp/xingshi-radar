"use strict";

const PAGE = 100;
const SLIDER_MAX = 1000;
const FAV_KEY = "radar.favs";
const MAX_CMP = 4;
const HN_TRIGGER = 20; // 峰值前后的 HN 帖子至少这么多分，才当作引爆点
const $ = (id) => document.getElementById(id);

const state = { d: "", w: 30, s: "gain", f: "c", min: null, max: null, l: "", q: "", c: [] };
const VIRTUAL = {
  all: { id: "all", name: "全部领域", description: "所有领域合并去重" },
  fav: { id: "fav", name: "我的关注", description: "收藏在本浏览器里的仓库" },
};
const KEYS = { gain: (m) => m.gain, rate: (m) => m.rate, accel: (m) => m.accel, stars: (m) => m.stars };
const cache = {};
let index = null;
let domainById = {};
let domain = null;   // 当前视图：某个领域，或 VIRTUAL 里的「全部」「关注」
let repos = [];      // 当前视图的仓库（已附带窗口指标）
let byName = new Map();
let bounds = [1, 10]; // 滑块的总星数上下界
let shown = PAGE;
let favs = loadFavs();
let mentions = { repos: {}, min_gain_90: null }; // scripts/mentions.py 生成的 Hacker News 讨论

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
const posToVal = (p) => nice(Math.exp(Math.log(bounds[0]) + (p / SLIDER_MAX) * (Math.log(bounds[1]) - Math.log(bounds[0]))));
const valToPos = (v) => Math.round(((Math.log(v) - Math.log(bounds[0])) / (Math.log(bounds[1]) - Math.log(bounds[0]))) * SLIDER_MAX);

function loadFavs() {
  try { return new Set(JSON.parse(localStorage.getItem(FAV_KEY) || "[]")); } catch { return new Set(); }
}
function saveFavs() {
  try { localStorage.setItem(FAV_KEY, JSON.stringify([...favs])); } catch { /* 隐私模式等情况下存不了，只在本次会话有效 */ }
}

// —— URL 状态 ——
function readHash() {
  const p = new URLSearchParams(location.hash.slice(1));
  if (p.get("d")) state.d = p.get("d");
  if ([7, 30, 90].includes(+p.get("w"))) state.w = +p.get("w");
  if (p.get("s") in KEYS) state.s = p.get("s");
  if (p.has("f")) state.f = [...p.get("f")].filter((c) => "cia".includes(c)).join("");
  state.min = p.get("min") ? +p.get("min") : null;
  state.max = p.get("max") ? +p.get("max") : null;
  state.l = p.get("l") || "";
  state.q = p.get("q") || "";
  state.c = (p.get("c") || "").split(",").filter(Boolean).slice(0, MAX_CMP);
}
function writeHash() {
  const p = new URLSearchParams();
  p.set("d", state.d); p.set("w", state.w); p.set("s", state.s); p.set("f", state.f || "-");
  if (state.min != null) p.set("min", state.min);
  if (state.max != null) p.set("max", state.max);
  if (state.l) p.set("l", state.l);
  if (state.q) p.set("q", state.q);
  if (state.c.length) p.set("c", state.c.join(","));
  history.replaceState(null, "", "#" + p.toString());
}

// —— 数据 ——
async function loadFile(name) {
  if (!cache[name]) {
    const res = await fetch(`data/${name}.json`, { cache: "no-cache" });
    if (!res.ok) throw new Error(`data/${name}.json ${res.status}`);
    cache[name] = (await res.json()).repos;
  }
  return cache[name];
}

// shift=1 时整体往前挪一天，用来算昨天的排名
function metrics(r, w, shift) {
  const n = r.daily.length, end = n - shift;
  const gain = sum(r.daily, end - w, end);
  const starsEnd = r.stars - sum(r.daily, end, n);
  const half = Math.min(w, n / 2); // 90 天窗口只能拿近 45 天对比前 45 天
  const cur = sum(r.daily, end - half, end), prev = sum(r.daily, end - 2 * half, end - half);
  const k = 5 * half; // 平滑项：日均 5 星以下的波动不算加速
  return { gain, rate: gain / Math.max(starsEnd - gain, 1), accel: (cur + k) / (prev + k), hot: cur >= k };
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
  const n = r.daily.length, k = r.daily.indexOf(Math.max(...r.daily));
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
  const max = Math.max(...bars, 1);
  const W = 132, H = 30, bw = W / bars.length, gap = bars.length > 20 ? 1 : 2;
  const rects = bars.map((v, i) => {
    const h = v ? Math.max(1.5, (v / max) * (H - 2)) : 0;
    return `<rect x="${(i * bw).toFixed(2)}" y="${(H - h).toFixed(2)}" width="${Math.max(bw - gap, 1).toFixed(2)}" height="${h.toFixed(2)}"/>`;
  }).join("");
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="近 ${w} 天每日增星"><line class="base" x1="0" y1="${H - .5}" x2="${W}" y2="${H - .5}"/>${rects}</svg>`;
}

function badges(r, { notes = false } = {}) {
  const newCut = new Date(index.updated); newCut.setDate(newCut.getDate() - 180);
  const out = [];
  if (r.flags.includes("anomaly")) out.push(`<span class="badge badge-warn" title="${esc(r.flag_notes.join("；"))}">⚠ 异常增长${notes ? "：" + esc(r.flag_notes.join("；")) : ""}</span>`);
  const hn = hnTop(r, state.w);
  if (hn && hn.points >= 30) out.push(`<a class="badge badge-hn" href="${esc(hn.hn)}" target="_blank" rel="noopener" title="${esc(mdOf(hn.date) + " · " + hn.title)}">HN ${hn.points}</a>`);
  if (r.accel >= 2 && r.hot) out.push(`<span class="badge badge-hot" title="本期增星是上一期的 ${r.accel.toFixed(1)} 倍（已平滑）">加速 ×${r.accel.toFixed(1)}</span>`);
  if (new Date(r.created) >= newCut) out.push(`<span class="badge">新项目</span>`);
  if (r.flags.includes("collection")) out.push(`<span class="badge badge-dim">合集/教程</span>`);
  if (r.flags.includes("inactive")) out.push(`<span class="badge badge-dim">半年未更新</span>`);
  return out.join("");
}

function cmpBtn(name, text = false) {
  const on = state.c.includes(name);
  const label = text ? (on ? "移出对比" : "加入对比") : (on ? "⊖" : "⊕");
  return `<button class="cmp${text ? " cmp-text" : ""}" data-cmp="${esc(name)}" aria-pressed="${on}" title="${on ? "移出对比" : `加入对比（最多 ${MAX_CMP} 个）`}">${label}</button>`;
}

function favBtn(name) {
  const on = favs.has(name);
  return `<button class="fav" data-fav="${esc(name)}" aria-pressed="${on}" aria-label="${on ? "取消关注" : "关注"}" title="${on ? "取消关注" : "关注"}">${on ? "★" : "☆"}</button>`;
}

function filtered() {
  const q = state.q.trim().toLowerCase();
  const min = state.min ?? 0, max = state.max ?? Infinity;
  const hidden = { c: 0, i: 0, a: 0 };
  const list = [];
  for (const r of repos) {
    if (domain.id === "fav" && !favs.has(r.name)) continue;
    if (r.stars < min || r.stars > max) continue;
    if (state.l && r.language !== state.l) continue;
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
  return { list, hidden, prevRank };
}

function renderRows() {
  const { list, hidden, prevRank } = filtered();
  const total = list.reduce((a, r) => a + r.gain, 0);
  const hid = [["c", "合集"], ["i", "不活跃"], ["a", "异常"]].filter(([k]) => hidden[k]).map(([k, t]) => `${t} ${hidden[k]}`);
  $("summary").innerHTML = `<b class="sum-domain">${esc(domain.name)}</b> ${esc(domain.description)}` +
    (list.length ? ` · 共 <b>${list.length}</b> 个仓库 · 近 ${state.w} 天合计增星 <b>${fmt(total)}</b>` : "") +
    (hid.length ? ` · <span class="sum-hidden">已隐藏 ${hid.join(" · ")}</span>` : "");
  $("h-gain").textContent = `${state.w}天增星`;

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
        <a class="repo-name" href="https://github.com/${esc(r.name)}" target="_blank" rel="noopener"><span class="owner">${esc(owner)}/</span>${esc(name)}</a>
        ${r.description ? `<p class="repo-desc">${esc(r.description)}</p>` : ""}
        <div class="repo-meta">
          ${r.language ? `<span class="lang">${esc(r.language)}</span>` : ""}
          ${badges(r)}
          <span>更新 ${esc(r.pushed)}</span>
        </div>
      </div>
      <div class="nums">
        <span class="num stars" role="cell" title="${r.stars.toLocaleString()}">${fmt(r.stars)}</span>
        <span class="num gain${r.gain ? "" : " zero"}" role="cell" title="${r.gain.toLocaleString()}">${r.gain ? "+" + fmt(r.gain) : "0"}</span>
        <span class="num rate${r.gain ? "" : " zero"}" role="cell">${r.gain ? `<span class="${hot ? "rate-hot" : ""}">${fmtPct(r.rate)}</span>` : "—"}</span>
      </div>
      <span class="spark-cell" role="cell">${spark(r.daily, state.w)}</span>
    </div>`;
  }).join("");
  const empty = domain.id === "fav" && !favs.size
    ? "还没有关注的仓库。点每行排名旁边的 ☆ 就能收藏，收藏只存在这个浏览器里。"
    : "没有符合条件的仓库，放宽一下筛选试试。";
  $("rows").innerHTML = html || `<p class="empty">${empty}</p>`;
  $("more").hidden = list.length <= shown;
  $("more").textContent = `显示更多（还有 ${list.length - shown} 个）`;
}

function renderTicker() {
  const top = repos.filter((r) => r.gain > 0 && visible(r)).sort((a, b) => b.gain - a.gain).slice(0, 16);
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
  $("fav-count").textContent = favs.size;
}

function refresh({ ticker = false } = {}) {
  shown = PAGE;
  writeHash();
  renderControls();
  if (ticker) renderTicker();
  renderRows();
}

async function selectDomain(id, { keepFilters = false } = {}) {
  domain = VIRTUAL[id] || domainById[id] || index.domains[0];
  state.d = domain.id;
  repos = await loadFile(VIRTUAL[domain.id] ? "all" : domain.id);
  byName = new Map(repos.map((r) => [r.name, r]));
  const floor = VIRTUAL[domain.id] ? Math.min(...index.domains.map((d) => d.min_stars)) : domain.min_stars;
  bounds = [Math.max(floor, 1), nice(Math.max(...repos.map((r) => r.stars), floor * 10) * 1.05)];
  if (!keepFilters) { state.min = null; state.max = null; state.l = ""; state.q = ""; }

  const langs = {};
  for (const r of repos) if (r.language) langs[r.language] = (langs[r.language] || 0) + 1;
  $("lang").innerHTML = `<option value="">全部</option>` + Object.entries(langs).sort((a, b) => b[1] - a[1])
    .map(([l, n]) => `<option value="${esc(l)}">${esc(l)} (${n})</option>`).join("");
  if (state.l && !langs[state.l]) state.l = "";
  $("lang").value = state.l;

  computeWindow();
  refresh({ ticker: true });
}

// —— 详情面板 ——
function bigChart(r) {
  const W = 720, H = 168, top = 14, bottom = 22, ch = H - top - bottom;
  const n = r.daily.length, bw = W / n, max = Math.max(...r.daily, 1);
  const last = new Date(index.last_day + "T00:00:00Z");
  const dayOf = (k) => new Date(last.getTime() - (n - 1 - k) * 86400000);
  const md = (d) => `${d.getUTCMonth() + 1}/${d.getUTCDate()}`;
  let ticks = "";
  const bars = r.daily.map((v, k) => {
    const d = dayOf(k);
    if (d.getUTCDate() === 1 || k === 0) {
      ticks += `<line class="tick" x1="${k * bw}" y1="${top}" x2="${k * bw}" y2="${H - bottom + 4}"/><text x="${k * bw + 3}" y="${H - 6}">${md(d)}</text>`;
    }
    const h = v ? Math.max(1.5, (v / max) * ch) : 0;
    return `<rect x="${(k * bw + .5).toFixed(2)}" y="${(top + ch - h).toFixed(2)}" width="${(bw - 1).toFixed(2)}" height="${h.toFixed(2)}"><title>${md(d)} · +${v.toLocaleString()}</title></rect>`;
  }).join("");
  const winX = (n - state.w) * bw;
  // HN 发帖日期标在图顶部，圆点大小随分数变化
  const marks = (mentions.repos[r.name] || []).filter((s) => s.points >= 10).map((s) => {
    const k = n - 1 - Math.round((Date.parse(index.last_day) - Date.parse(s.date)) / 86400000);
    if (k < 0 || k >= n) return "";
    return `<g class="hn-mark"><circle cx="${(k * bw + bw / 2).toFixed(1)}" cy="${top + 6}" r="${Math.min(3 + Math.sqrt(s.points) / 3, 8).toFixed(1)}"/><title>HN ${s.points} 分 · ${mdOf(s.date)} · ${esc(s.title)}</title></g>`;
  }).join("");
  return `<svg class="dt-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="近 90 天每日增星">
    <rect class="win" x="${winX}" y="${top}" width="${W - winX}" height="${ch}"/>
    ${ticks}<line class="axis" x1="0" y1="${top + ch + .5}" x2="${W}" y2="${top + ch + .5}"/>
    <text class="ymax" x="${W - 2}" y="${top - 3}" text-anchor="end">峰值 +${max.toLocaleString()}/天</text>${bars}${marks}</svg>`;
}

function whyHtml(r) {
  const p = peakOf(r);
  const ms = mentions.repos[r.name] || [];
  const top = [...p.near].sort((a, b) => b.points - a.points)[0];
  const head = `峰值在 <b>${mdOf(p.date)}</b>，单日 +${p.gain.toLocaleString()}。`;
  let line;
  if (!p.gain) line = "近 90 天没有新增星标。";
  else if (top) line = `${head}前后几天上了 Hacker News：<a href="${esc(top.hn)}" target="_blank" rel="noopener">「${esc(top.title)}」</a>，${top.points} 分 · ${top.comments} 条评论。`;
  else if (p.weak.length) line = `${head}前后几天 HN 上只有低分帖子（最高 ${Math.max(...p.weak.map((x) => x.points))} 分），不太像是引爆点，热度可能来自 X、Reddit、公众号等其他渠道。`;
  else if (mentions.min_gain_90 == null) line = `${head}还没有抓取 Hacker News 数据（运行 scripts/mentions.py）。`;
  else if (sum(r.daily, 0, r.daily.length) < mentions.min_gain_90) line = `${head}90 天增星不到 ${mentions.min_gain_90}，没有查询 Hacker News。`;
  else line = `${head}前后几天 Hacker News 上没有直接链接到这个仓库的帖子，热度可能来自 X、Reddit、公众号等其他渠道。`;
  const list = ms.slice(0, 6).map((s) => `<li><span class="hn-date">${mdOf(s.date)}</span><a href="${esc(s.hn)}" target="_blank" rel="noopener">${esc(s.title)}</a><span class="hn-pts">${s.points} 分 · ${s.comments} 评论</span></li>`).join("");
  return `<section class="dt-why"><h3>为什么在涨</h3><p>${line}</p>${list ? `<ul class="hn-list">${list}</ul><p class="hn-note">只收录链接直接指向这个仓库的 HN 帖子（近 90 天）。</p>` : ""}</section>`;
}

function openDetail(name) {
  const r = byName.get(name);
  if (!r) return;
  const [owner, repo] = r.name.split("/");
  const g = (w) => sum(r.daily, r.daily.length - w, r.daily.length);
  const stat = (k, v) => `<div><dt>${k}</dt><dd>${v}</dd></div>`;
  $("detail").innerHTML = `
    <div class="dt-head">
      <div class="dt-title"><span class="dt-owner">${esc(owner)}/</span><h2 id="detail-title">${esc(repo)}</h2></div>
      <div class="dt-actions">${cmpBtn(r.name, true)}${favBtn(r.name)}<button class="dt-close" aria-label="关闭">✕</button></div>
    </div>
    ${r.description ? `<p class="dt-desc">${esc(r.description)}</p>` : ""}
    <div class="repo-meta dt-badges">${r.language ? `<span class="lang">${esc(r.language)}</span>` : ""}${badges(r, { notes: true })}</div>
    <dl class="dt-stats">
      ${stat("总星", r.stars.toLocaleString())}${stat("Fork", r.forks.toLocaleString())}
      ${stat("7 天增星", "+" + g(7).toLocaleString())}${stat("30 天增星", "+" + g(30).toLocaleString())}${stat("90 天增星", "+" + g(90).toLocaleString())}
      ${stat("创建", esc(r.created))}${stat("最近推送", esc(r.pushed))}
    </dl>
    <figure class="dt-chart">${bigChart(r)}<figcaption>近 90 天每日增星，浅色区域是当前 ${state.w} 天窗口，数据截至 ${esc(index.last_day)}（UTC）；顶部圆点是 Hacker News 发帖日期</figcaption></figure>
    ${whyHtml(r)}
    <div class="dt-row"><span class="dt-label">所属领域</span><div class="dt-chips">${
      r.domains.map((id) => `<button data-goto="${esc(id)}">${esc(domainById[id]?.name ?? id)}</button>`).join("")}</div></div>
    ${r.topics.length ? `<div class="dt-row"><span class="dt-label">Topics</span><div class="dt-topics">${r.topics.map((t) => `<span>${esc(t)}</span>`).join("")}</div></div>` : ""}
    <a class="dt-link" href="https://github.com/${esc(r.name)}" target="_blank" rel="noopener">在 GitHub 上打开 ↗</a>`;
  $("detail").showModal();
}

// —— 多仓库对比 ——
let cmpMode = "cum";
let cmpList = [];

function renderTray() {
  $("tray").hidden = !state.c.length;
  $("tray-items").innerHTML = state.c.map((n, i) =>
    `<span class="tray-item"><i style="background:var(--s${i + 1})"></i>${esc(n)}<button data-uncmp="${esc(n)}" aria-label="移出对比">×</button></span>`).join("");
  $("tray-open").disabled = state.c.length < 2;
  $("tray-open").textContent = state.c.length < 2 ? "再选 1 个" : `对比 ${state.c.length} 个`;
}

function toggleCmp(name) {
  if (state.c.includes(name)) state.c = state.c.filter((n) => n !== name);
  else if (state.c.length >= MAX_CMP) { $("tray-open").textContent = `最多 ${MAX_CMP} 个`; return; }
  else state.c = [...state.c, name];
  writeHash();
  for (const b of document.querySelectorAll(`.cmp[data-cmp="${CSS.escape(name)}"]`)) b.outerHTML = cmpBtn(name, b.classList.contains("cmp-text"));
  renderTray();
}

function compareChart(list) {
  const W = 720, H = 240, L = 46, R = 10, T = 12, B = 24, cw = W - L - R, ch = H - T - B;
  const n = list[0].daily.length;
  const series = list.map((r) => cmpMode === "cum"
    ? r.daily.map((_, k) => sum(r.daily, 0, k + 1))
    : r.daily.map((_, k) => sum(r.daily, k - 6, k + 1) / Math.min(k + 1, 7)));
  const max = Math.max(1, ...series.flat());
  const x = (k) => L + (k / (n - 1)) * cw, y = (v) => T + ch - (v / max) * ch;
  let grid = "";
  for (let i = 0; i <= 4; i++) {
    const v = (max * i) / 4;
    grid += `<line class="grid" x1="${L}" y1="${y(v)}" x2="${W - R}" y2="${y(v)}"/><text x="${L - 6}" y="${y(v) + 3}" text-anchor="end">${fmt(Math.round(v))}</text>`;
  }
  let ticks = "", hover = "";
  const step = cw / (n - 1);
  for (let k = 0; k < n; k++) {
    const iso = isoDaysAgo(n - 1 - k);
    if (iso.endsWith("-01") || k === 0) ticks += `<text x="${x(k)}" y="${H - 6}">${mdOf(iso)}</text>`;
    const tip = list.map((r, i) => `${r.name}：${cmpMode === "cum" ? "+" + series[i][k].toLocaleString() : "+" + series[i][k].toFixed(0) + "/天"}`).join("\n");
    hover += `<rect class="hov" x="${x(k) - step / 2}" y="${T}" width="${step}" height="${ch}"><title>${mdOf(iso)}\n${esc(tip)}</title></rect>`;
  }
  const lines = series.map((sr, i) => `<polyline class="ln" style="stroke:var(--s${i + 1})" points="${sr.map((v, k) => `${x(k).toFixed(1)},${y(v).toFixed(1)}`).join(" ")}"/>`).join("");
  return `<svg class="dt-svg cmp-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="对比曲线">${grid}${ticks}${lines}${hover}</svg>`;
}

function renderCompare() {
  const rows = cmpList.map((r, i) => {
    const m = metrics(r, state.w, 0), p = peakOf(r), hn = hnTop(r, state.w);
    const g = (w) => "+" + sum(r.daily, r.daily.length - w, r.daily.length).toLocaleString();
    return `<tr>
      <th scope="row"><i style="background:var(--s${i + 1})"></i><a href="https://github.com/${esc(r.name)}" target="_blank" rel="noopener">${esc(r.name)}</a></th>
      <td>${r.stars.toLocaleString()}</td><td>${g(7)}</td><td>${g(30)}</td><td>${g(90)}</td>
      <td>${fmtPct(m.rate)}</td><td>×${m.accel.toFixed(1)}</td>
      <td>${mdOf(p.date)} +${p.gain.toLocaleString()}${p.near.length ? " · HN" : ""}</td>
      <td>${hn ? `<a href="${esc(hn.hn)}" target="_blank" rel="noopener">${hn.points}</a>` : "—"}</td>
      <td>${r.flags.includes("anomaly") ? `<span class="badge badge-warn" title="${esc(r.flag_notes.join("；"))}">⚠ 异常</span>` : ""}</td>
    </tr>`;
  }).join("");
  $("compare").innerHTML = `
    <div class="dt-head">
      <div class="dt-title"><h2 id="compare-title">对比 ${cmpList.length} 个仓库</h2></div>
      <div class="dt-actions">
        <div class="seg" id="cmp-mode"><button data-v="cum" aria-pressed="${cmpMode === "cum"}">累计增星</button><button data-v="ma" aria-pressed="${cmpMode === "ma"}">每日增星（7 日均）</button></div>
        <button class="dt-close" aria-label="关闭">✕</button>
      </div>
    </div>
    <figure class="dt-chart">${compareChart(cmpList)}<figcaption>近 90 天，数据截至 ${esc(index.last_day)}（UTC）；鼠标悬停可以看当天每个仓库的数值</figcaption></figure>
    <div class="cmp-wrap"><table class="cmp-table">
      <thead><tr><th>仓库</th><th>总星</th><th>7 天</th><th>30 天</th><th>90 天</th><th>增速（${state.w} 天）</th><th>加速</th><th>单日峰值</th><th>HN 最高分</th><th></th></tr></thead>
      <tbody>${rows}</tbody>
    </table></div>`;
}

async function openCompare() {
  const all = state.c.every((n) => byName.has(n)) ? null : new Map((await loadFile("all")).map((r) => [r.name, r]));
  cmpList = state.c.map((n) => byName.get(n) || all.get(n)).filter(Boolean);
  if (cmpList.length < 2) return;
  renderCompare();
  if (!$("compare").open) $("compare").showModal();
}

// —— 事件 ——
function bindSeg(id, apply) {
  $(id).addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (b && !b.disabled) apply(b.dataset.v);
  });
}
function toggleFav(name) {
  if (favs.has(name)) favs.delete(name); else favs.add(name);
  saveFavs();
  for (const b of document.querySelectorAll(`.fav[data-fav="${CSS.escape(name)}"]`)) b.outerHTML = favBtn(name);
  renderFavCount();
  if (domain.id === "fav" && !$("detail").open) renderRows();
}
function bind() {
  bindSeg("domains", (v) => v !== state.d && selectDomain(v));
  bindSeg("window", (v) => { state.w = +v; computeWindow(); refresh({ ticker: true }); });
  bindSeg("sort", (v) => { state.s = v; refresh(); });
  bindSeg("flags", (v) => { state.f = state.f.includes(v) ? state.f.replace(v, "") : state.f + v; refresh({ ticker: true }); });
  for (const b of document.querySelectorAll("#flags button")) b.dataset.title = b.title;
  $("lang").addEventListener("change", (e) => { state.l = e.target.value; refresh(); });
  let t;
  $("q").addEventListener("input", (e) => { clearTimeout(t); t = setTimeout(() => { state.q = e.target.value; refresh(); }, 150); });

  const onRange = (which) => () => {
    let a = +$("range-min").value, b = +$("range-max").value;
    if (a > b) { if (which === "min") a = b; else b = a; }
    state.min = a === 0 ? null : posToVal(a);
    state.max = b === SLIDER_MAX ? null : posToVal(b);
    shown = PAGE;
    renderRange();
    renderRows();
  };
  $("range-min").addEventListener("input", onRange("min"));
  $("range-max").addEventListener("input", onRange("max"));
  for (const id of ["range-min", "range-max"]) $(id).addEventListener("change", writeHash);
  $("more").addEventListener("click", () => { shown += PAGE; renderRows(); });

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
    for (const n of old) for (const b of document.querySelectorAll(`.cmp[data-cmp="${CSS.escape(n)}"]`)) b.outerHTML = cmpBtn(n, b.classList.contains("cmp-text"));
    renderTray();
  });
  $("compare").addEventListener("click", (e) => {
    if (e.target === $("compare") || e.target.closest(".dt-close")) $("compare").close();
    const m = e.target.closest("#cmp-mode button");
    if (m) { cmpMode = m.dataset.v; renderCompare(); }
  });
  $("rows").addEventListener("click", (e) => {
    if (e.target.closest("a, button")) return;
    const row = e.target.closest(".row[data-name]");
    if (row) openDetail(row.dataset.name);
  });
  $("rows").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.matches(".row[data-name]")) openDetail(e.target.dataset.name);
  });
  const dl = $("detail");
  dl.addEventListener("click", (e) => {
    if (e.target === dl || e.target.closest(".dt-close")) dl.close();
    const go = e.target.closest("[data-goto]");
    if (go) { dl.close(); selectDomain(go.dataset.goto); window.scrollTo({ top: 0, behavior: "smooth" }); }
  });
  dl.addEventListener("close", () => { if (domain.id === "fav") renderRows(); });
}

async function main() {
  readHash();
  index = await (await fetch("data/index.json", { cache: "no-cache" })).json();
  domainById = Object.fromEntries(index.domains.map((d) => [d.id, d]));
  try {
    const res = await fetch("data/mentions.json", { cache: "no-cache" });
    if (res.ok) mentions = await res.json();
  } catch { /* 没有 HN 数据时页面照常工作，详情里会提示 */ }
  const up = new Date(index.updated);
  const asOf = index.last_day ? ` · 数据截至 ${index.last_day.slice(5).replace("-", "/")}` : "";
  $("updated").textContent = `更新于 ${up.toLocaleString("zh-CN", { hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })}${asOf}`;

  const groups = new Map([["总览", [
    `<button data-v="all" title="${esc(VIRTUAL.all.description)}">全部领域<span class="d-count">${index.repos}</span></button>`,
    `<button data-v="fav" title="${esc(VIRTUAL.fav.description)}">★ 我的关注<span class="d-count" id="fav-count">${favs.size}</span></button>`,
  ]]]);
  for (const d of index.domains) {
    if (!groups.has(d.group)) groups.set(d.group, []);
    groups.get(d.group).push(`<button data-v="${esc(d.id)}" title="${esc(d.description)} · ≥${fmt(d.min_stars)}★">${esc(d.name)}<span class="d-count">${d.count}</span></button>`);
  }
  $("domains").innerHTML = [...groups].map(([g, chips]) => `<div class="grp"><span class="grp-name">${esc(g)}</span><div class="chips">${chips.join("")}</div></div>`).join("");
  $("stat").innerHTML = `<span><b>${index.domains.length}</b>个领域</span><span><b>${index.repos.toLocaleString()}</b>个仓库</span>`;
  bind();
  await selectDomain(state.d, { keepFilters: true });
  renderTray();
  document.querySelector("#domains button[aria-pressed='true']")?.scrollIntoView({ block: "nearest", inline: "center" });
}

main().catch((e) => {
  $("rows").innerHTML = `<p class="empty">数据加载失败：${esc(e.message)}</p>`;
});
