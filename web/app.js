const $ = s => document.querySelector(s);
const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;   // textContent only: names come from users, never innerHTML
  return e;
};
const img = (src, cls = "") => { const i = el("img", "i " + cls); i.src = src; i.alt = ""; return i; };

const ROLES = { TOP: "Top", JUNGLE: "Jungle", MIDDLE: "Mid", BOTTOM: "Bot", UTILITY: "Support" };
const TIERS = ["IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM", "EMERALD", "DIAMOND", "MASTER", "GRANDMASTER", "CHALLENGER"];
const TIER_COLOR = { iron: "#8a8f98", bronze: "#c0733f", silver: "#8e9bab", gold: "#d4a017", platinum: "#1fa7a0", emerald: "#1faa59",
  diamond: "#4f7df3", master: "#a855f7", grandmaster: "#ef4444", challenger: "#f5b83d", unranked: "#94a3b8" };
const DIV = { IV: 0, III: 1, II: 2, I: 3 };
const title = s => s[0].toUpperCase() + s.slice(1).toLowerCase();
const riotId = p => `${p.game_name}#${p.tag_line}`;
const pct = v => v == null ? "–" : Math.round(v * 100) + "%";
const num = (v, d = 1) => v == null ? "–" : Number(v).toFixed(d);
const games = p => p.wins + p.losses;
const QUEUE = { solo: "ranked solo", flex: "ranked flex", normal: "normal" };
const QUEUE_SHORT = { solo: "Solo", flex: "Flex", normal: "Normals" };
const rankQueue = p => p.rank_queue || (p.tier ? "solo" : null);     // which queue the rank came from; older rows have none: that rank was Solo/Duo
// What the KDA / CS / vision / role numbers are based on. The background sync analyses a long history over time, so say how far it is.
function statsBasis(p) {
  const q = QUEUE[p.stats_queue || "solo"], n = p.recent_games;
  if (p.stats_total == null) return `last ${n} ${q} games`;           // saved before whole-history stats existed
  if (p.stats_synced != null && p.stats_synced < p.stats_total) return `${p.stats_synced} of ${p.stats_total} ${q} games analysed so far, still syncing`;
  return `all ${n} ${q} games`;
}
function ago(iso) {
  const m = Math.round((Date.now() - new Date(iso)) / 60000);
  return m < 1 ? "just now" : m < 60 ? `${m}m ago` : m < 1440 ? `${Math.round(m / 60)}h ago` : `${Math.round(m / 1440)}d ago`;
}
const tierKey = t => t ? t.toLowerCase() : "unranked";
const rankIcon = t => `/assets/ranks/${tierKey(t)}.png`;
let champIds = {};   // champion display name -> Data Dragon file name ("Wukong" -> "MonkeyKing"), from /assets/champions/index.json
const champIcon = name => champIds[name] ? `/assets/champions/${champIds[name]}.png` : null;
function champStrip(p) {                      // the player's top 3 champions as small round icons
  const w = el("div", "cstrip");
  for (const c of p.top_champions.slice(0, 3)) {
    const src = champIcon(c.name), i = src ? img(src, "cs") : el("span", "cs ph", c.name[0]);
    if (src) i.alt = c.name;
    i.title = c.games ? `${c.name} · ${c.games} ranked games` : c.name;
    w.append(i);
  }
  return w;
}
// A small check mark for accounts whose owner passed the icon challenge (/verify in Discord).
function vbadge() {
  return sv("svg", { viewBox: "0 0 16 16", class: "vbadge", role: "img", "aria-label": "Verified account" },
    sv("title", {}, "Verified: the owner proved this Riot account is theirs"), sv("circle", { cx: 8, cy: 8, r: 8 }), sv("path", { d: "M4.6 8.3l2.3 2.3 4.5-5" }));
}
const roleIcon = r => `/assets/roles/${r}.svg`;
const roleImg = r => { const i = img(roleIcon(r)); i.alt = i.title = ROLES[r]; return i; };   // icon only; name on hover / for screen readers

function rankValue(t, d, lp) {                    // sortable: tier, then division, then LP (Master+ has no divisions)
  if (!t) return null;
  const i = TIERS.indexOf(t);
  return i * 400 + (i >= 7 ? 0 : (DIV[d] ?? 0) * 100) + (lp ?? 0);
}
const rankText = (t, d, lp) => !t ? "Unranked" : TIERS.indexOf(t) >= 7 ? `${title(t)} · ${lp} LP` : `${title(t)} ${d} · ${lp} LP`;
const tierGroup = t => !t ? "UNRANKED" : TIERS.indexOf(t) >= 7 ? "MASTER" : t;   // Master/GM/Challenger share one filter
const kdaText = p => p.avg_kills == null ? "–" : `${num(p.avg_kills)} / ${num(p.avg_deaths)} / ${num(p.avg_assists)}`;
const ratioText = p => p.avg_kda == null ? "" : `${num(p.avg_kda)}:1`;

// Profile icon. Only accept our own Data Dragon URLs; fall back to the name's initial.
function avatar(p) {
  const ok = p.icon_url && p.icon_url.startsWith("https://ddragon.leagueoflegends.com/");
  const a = ok ? img(p.icon_url, "avatar") : el("span", "avatar", p.game_name[0].toUpperCase());
  if (ok) a.loading = "lazy";
  return a;
}

// OP.GG region slugs by Riot platform id. Players saved before `platform` was stored fall back to OP.GG's search.
const OPGG = { na1: "na", euw1: "euw", eun1: "eune", kr: "kr", br1: "br", la1: "lan", la2: "las", jp1: "jp", oc1: "oce",
  tr1: "tr", ru: "ru", me1: "me", ph2: "ph", sg2: "sg", th2: "th", tw2: "tw", vn2: "vn" };
function opggLink(p, cls, label = "OP.GG ↗") {
  const slug = OPGG[p.platform];
  const a = el("a", "ext " + cls, label);
  a.href = slug
    ? `https://www.op.gg/summoners/${slug}/${encodeURIComponent(p.game_name)}-${encodeURIComponent(p.tag_line)}`
    : `https://www.op.gg/summoners/search?q=${encodeURIComponent(riotId(p))}`;
  a.target = "_blank"; a.rel = "noopener noreferrer";
  a.onclick = e => e.stopPropagation();   // don't also open the detail panel
  return a;
}

/* ---------- custom dropdown with icons ---------- */
function closeMenus() {
  document.querySelectorAll(".dd").forEach(d => { d.classList.remove("open"); if (d.children[0]) d.children[0].setAttribute("aria-expanded", "false"); });
}
const menuOpen = () => [...document.querySelectorAll(".dd")].some(d => d.classList.contains("open"));
function dropdown(root, options, { prefix = "", onChange }) {
  let value = options[0].value;
  const btn = el("button", "dd-btn"), menu = el("div", "dd-menu");
  root.append(btn, menu);
  const items = options.map(o => {
    const it = el("button", "dd-item");
    if (o.icon) it.append(img(o.icon));
    it.append(el("span", "", o.label));
    it.onclick = () => { api.set(o.value); closeMenus(); onChange(); };
    menu.append(it);
    return it;
  });
  const api = {
    get value() { return value; },
    set(v) {
      value = v;
      const cur = options.find(o => o.value === v);
      btn.replaceChildren();
      if (cur.icon) btn.append(img(cur.icon));
      btn.append(el("span", "", prefix + cur.label), el("span", "chev", "▾"));
      items.forEach((it, n) => { it.className = "dd-item" + (options[n].value === v ? " sel" : ""); });
    },
  };
  btn.setAttribute("aria-haspopup", "listbox"); btn.setAttribute("aria-expanded", "false");
  btn.onclick = e => {
    e.stopPropagation();
    const open = !root.classList.contains("open");
    closeMenus();
    if (open) { root.classList.add("open"); btn.setAttribute("aria-expanded", "true"); }
  };
  api.set(value);
  return api;
}

const SORTS = [
  { value: "rank", label: "Rank", val: p => rankValue(p.tier, p.division, p.lp), dir: -1 },
  { value: "wr", label: "Win rate", val: p => p.win_rate, dir: -1 },
  { value: "kda", label: "KDA", val: p => p.avg_kda, dir: -1 },
  { value: "cs", label: "CS / min", val: p => p.avg_cs_per_min, dir: -1 },
  { value: "vis", label: "Vision / min", val: p => p.avg_vision_per_min, dir: -1 },
  { value: "name", label: "Name", val: p => p.game_name.toLowerCase(), dir: 1 },
  { value: "role", label: "Role", val: p => p.main_role, dir: 1 },
];
const PAGE = 50;                                   // rows drawn at a time: the table stays fast with a few thousand players
const TIER_FILTERS = ["IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM", "EMERALD", "DIAMOND", "MASTER", "UNRANKED"];

let players = [], sortDir = -1, selected = -1, shown = PAGE, roleVal = "";
const sortDef = () => SORTS.find(s => s.value === sortDD.value);

// Role filter: one tap per role, tap again to clear.
const roleSeg = $("#roleseg");
function roleSet(v) {
  roleVal = v;
  [...roleSeg.children].forEach(b => { const on = b.dataset.v === v; b.classList.toggle("on", on); b.setAttribute("aria-pressed", String(on)); });
}
for (const [v, label] of [["", "All"], ...Object.entries(ROLES)]) {
  const b = el("button"); b.dataset.v = v; b.title = v ? label : "All roles";
  if (v) { const i = img(roleIcon(v)); i.alt = label; b.append(i); } else b.textContent = label;
  b.onclick = () => { roleSet(roleVal === v ? "" : v); changed(); };
  roleSeg.append(b);
}
const tierDD = dropdown($("#tier"), [{ value: "", label: "All ranks" },
  ...TIER_FILTERS.map(t => ({ value: t, label: t === "MASTER" ? "Master+" : title(t), icon: rankIcon(t) }))], { onChange: () => changed() });
const sortDD = dropdown($("#sortdd"), SORTS.map(s => ({ value: s.value, label: s.label })),
  { prefix: "Sort: ", onChange: () => { sortDir = sortDef().dir; changed(); } });
roleSet("");
document.addEventListener("click", closeMenus);

// Filters live in the address (#players?role=TOP&tier=GOLD&q=...) so a view can be bookmarked or shared.
function stateToHash() {
  const p = new URLSearchParams(), q = $("#q").value.trim();
  if (q) p.set("q", q);
  if (roleVal) p.set("role", roleVal);
  if (tierDD.value) p.set("tier", tierDD.value);
  if (sortDD.value !== "rank") p.set("sort", sortDD.value);
  if (sortDir !== sortDef().dir) p.set("dir", sortDir > 0 ? "asc" : "desc");
  const s = p.toString(); syncHash("#players" + (s ? "?" + s : ""));
}
function stateFromHash() {
  const p = new URLSearchParams(location.hash.split("?")[1] || "");
  $("#q").value = p.get("q") || "";
  roleSet(ROLES[p.get("role")] ? p.get("role") : "");
  tierDD.set(TIER_FILTERS.includes(p.get("tier")) ? p.get("tier") : "");
  sortDD.set(SORTS.some(s => s.value === p.get("sort")) ? p.get("sort") : "rank");
  sortDir = p.get("dir") === "asc" ? 1 : p.get("dir") === "desc" ? -1 : sortDef().dir;
  shown = PAGE;
}
function changed() { shown = PAGE; stateToHash(); render(); }

// The owner's Discord name and avatar (served by us, so no Discord id reaches the page). null until the bot has saved them.
function discordTag(p, cls = "") {
  if (!p.discord_name) return null;
  const s = el("span", "disc " + cls);
  if (p.discord_avatar && p.discord_avatar.startsWith("/avatar/")) { const i = img(p.discord_avatar); i.loading = "lazy"; s.append(i); }
  s.append(el("span", "", p.discord_name)); s.title = `Discord: ${p.discord_name}`;
  return s;
}

const haystack = p => [riotId(p), p.discord_name, ROLES[p.main_role], ROLES[p.secondary_role], p.tier, ...p.top_champions.map(c => c.name)].filter(Boolean).join(" ").toLowerCase();
const filtering = () => !!($("#q").value.trim() || roleVal || tierDD.value);

function visible() {
  const q = $("#q").value.trim().toLowerCase(), role = roleVal, tier = tierDD.value, s = sortDef();
  return players
    .filter(p => (!role || p.main_role === role || p.secondary_role === role) && (!tier || tierGroup(p.tier) === tier))
    .filter(p => !q || haystack(p).includes(q))
    .sort((a, b) => {
      const x = s.val(a), y = s.val(b);
      if (x == null || y == null) return (x == null) - (y == null);   // empty values always last
      return (x < y ? -1 : x > y ? 1 : 0) * sortDir;
    });
}

/* ---------- players table ---------- */
const COLS = [
  { label: "#", cls: "pos r" },
  { label: "Player", key: "name" },
  { label: "Rank", key: "rank" },
  { label: "Win rate", key: "wr" },
  { label: "KDA", key: "kda", cls: "r" },
  { label: "CS/min", key: "cs", cls: "r hide-md" },
  { label: "Vis/min", key: "vis", cls: "r hide-md" },
  { label: "Roles", key: "role" },
  { label: "Champions", cls: "hide-md" },
  { label: "" },
];

function playerRow(p, i) {
  const tr = el("tr"); tr.tabIndex = 0;
  const cell = (cls, ...n) => { const td = el("td", cls); td.append(...n); return td; };
  const nm = el("div", "name", p.game_name); nm.append(el("span", "tag", "#" + p.tag_line));
  if (p.verified) nm.append(vbadge());
  const av = avatar(p), who = el("div", "who"), col = el("div");
  col.append(nm, discordTag(p, "lvl") || el("div", "lvl", `Level ${p.summoner_level ?? "–"}`)); who.append(av, col);

  const rk = el("div", "rk"), rcol = el("div");
  rcol.append(el("div", "t" + (p.tier ? "" : " muted"), rankText(p.tier, p.division, p.lp)));
  rk.append(img(rankIcon(p.tier)), rcol);

  const wr = el("div", "wr");
  if (games(p)) {
    const bar = el("div", "mini"), fill = el("div"); fill.style.width = pct(p.win_rate); bar.append(fill);
    const rq = rankQueue(p) || (games(p) ? p.stats_queue : null), rec = el("span", "sub2", `${rq && rq !== "solo" ? `${QUEUE_SHORT[rq]} · ` : ""}${p.wins}W ${p.losses}L`);
    wr.append(el("span", "v", pct(p.win_rate)), bar, rec); wr.title = `${games(p)} ${QUEUE[rq || "solo"]} games`;
  } else wr.append(el("span", "muted", "–"));

  const ro = el("div", "ro");
  ro.append(p.main_role ? roleImg(p.main_role) : el("span", "muted", "–"));
  if (p.secondary_role) { const s = el("span", "ro2"); s.append(roleImg(p.secondary_role)); ro.append(s); }

  const kc = el("div"); kc.append(el("div", "", num(p.avg_kda)));
  if (p.avg_kills != null) kc.append(el("div", "lvl", kdaText(p)));
  tr.append(cell("pos", String(i + 1)), cell("", who), cell("", rk), cell("", wr), cell("r", kc),
    el("td", "r hide-md", num(p.avg_cs_per_min)), el("td", "r hide-md", num(p.avg_vision_per_min)), cell("", ro),
    cell("hide-md", champStrip(p)), cell("", opggLink(p, "")));
  if (p.rank_updated) tr.title = `Stats updated ${ago(p.rank_updated)}`;
  tr.onclick = () => openDrawer(p);
  tr.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openDrawer(p); } };
  return tr;
}

function table(list) {
  const t = el("table"), head = el("tr");
  for (const c of COLS) {
    const on = c.key && c.key === sortDD.value, th = el("th", [c.cls, c.key ? "sortable" : "", on ? "on" : ""].filter(Boolean).join(" "), c.label);
    if (c.key) {
      if (on) th.append(el("span", "arr", sortDir < 0 ? "↓" : "↑"));
      th.onclick = () => { sortDir = on ? -sortDir : SORTS.find(s => s.value === c.key).dir; sortDD.set(c.key); changed(); };
      th.tabIndex = 0; th.setAttribute("aria-sort", on ? (sortDir < 0 ? "descending" : "ascending") : "none");
      th.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); th.onclick(); } };
    }
    head.append(th);
  }
  const thead = el("thead"), body = el("tbody"); thead.append(head);
  list.slice(0, shown).forEach((p, i) => body.append(playerRow(p, i)));
  t.append(thead, body);
  const box = el("div", "box"), sc = el("div", "scroll"); sc.append(t); box.append(sc);
  if (list.length > PAGE) {
    const more = el("div", "more"), left = Math.min(PAGE, list.length - shown);
    more.append(el("span", "", `Showing ${Math.min(shown, list.length)} of ${list.length}`));
    if (left > 0) { const b = el("button", "", `Show ${left} more`); b.onclick = () => { shown += PAGE; render(); }; more.append(b); }
    box.append(more);
  }
  return box;
}

$("#clear").onclick = () => { $("#q").value = ""; roleSet(""); tierDD.set(""); changed(); };

function render() {
  const list = visible(), out = $("#out"); out.replaceChildren();
  $("#clear").hidden = !filtering();
  $("#count").textContent = players.length ? `${filtering() ? `${list.length} of ${players.length}` : players.length} ${players.length === 1 ? "player" : "players"}` : "";
  if (list.length) return out.append(table(list));
  const e = el("div", "empty");
  e.append(...(players.length ? [el("b", "", "No players match"), "Try a different search or clear the filters."]
                              : [el("b", "", "No players yet"), "Players appear here after they run /register in Discord."]));
  out.append(e);
}

/* ---------- search autocomplete ---------- */
function suggestions() {
  const q = $("#q").value.trim().toLowerCase();
  if (!q) return [];
  return players.map(p => ({ p, i: riotId(p).toLowerCase().indexOf(q) })).filter(x => x.i >= 0)
    .sort((a, b) => a.i - b.i || riotId(a.p).localeCompare(riotId(b.p))).slice(0, 6);
}
function renderSuggest() {
  const ul = $("#suggest"), items = suggestions(), q = $("#q").value.trim();
  ul.replaceChildren();
  ul.style.display = items.length ? "block" : "none";
  selected = items.length ? Math.min(selected, items.length - 1) : -1;
  items.forEach(({ p, i }, n) => {
    const id = riotId(p), li = el("li", n === selected ? "on" : ""), grow = el("span", "grow");
    li.setAttribute("role", "option");
    grow.append(id.slice(0, i), el("mark", "", id.slice(i, i + q.length)), id.slice(i + q.length));
    li.append(img(rankIcon(p.tier)), grow, el("span", "muted", rankText(p.tier, p.division, p.lp)));
    li.onmousedown = e => { e.preventDefault(); pick(p); };
    ul.append(li);
  });
}
function pick(p) { $("#q").value = riotId(p); $("#suggest").style.display = "none"; selected = -1; changed(); openDrawer(p); }
let typing = 0;
$("#q").addEventListener("input", () => { selected = -1; renderSuggest(); clearTimeout(typing); typing = setTimeout(changed, 120); });   // debounced: big rosters re-filter once per pause
$("#q").addEventListener("focus", renderSuggest);
$("#q").addEventListener("blur", () => { $("#suggest").style.display = "none"; });
$("#q").addEventListener("keydown", e => {
  const items = suggestions();
  if (e.key === "ArrowDown") { e.preventDefault(); selected = Math.min(selected + 1, items.length - 1); renderSuggest(); }
  else if (e.key === "ArrowUp") { e.preventDefault(); selected = Math.max(selected - 1, -1); renderSuggest(); }
  else if (e.key === "Enter" && selected >= 0) { e.preventDefault(); pick(items[selected].p); }
  else if (e.key === "Escape") { $("#suggest").style.display = "none"; }
});

/* ---------- detail drawer ---------- */
const row = (k, v) => { const r = el("div", "row"), s = el("span"); s.append(v); r.append(el("span", "", k), s); return r; };   // v: text or node

function openDrawer(p) {
  const d = $("#drawer"); d.replaceChildren(); d.classList.remove("wide");
  const close = closeButton();
  const head = el("div", "head"), name = el("div"), h = el("h2", "", p.game_name);
  h.append(el("span", "muted", "#" + p.tag_line)); if (p.verified) h.append(vbadge());
  name.append(h, el("div", "muted", `Level ${p.summoner_level ?? "–"}`));
  head.append(avatar(p), name, img(rankIcon(p.tier), "emblem"));
  const dc = discordTag(p);
  d.append(close, head, ...(dc ? [dc] : []), opggLink(p, "wide", "View on OP.GG ↗"));

  d.append(el("h3", "", "Ranked"),
    row("Solo/Duo", rankQueue(p) === "solo" ? `${rankText(p.tier, p.division, p.lp)}${games(p) ? `  ·  ${p.wins}W ${p.losses}L` : ""}` : "Unranked"),
    row("Flex", `${rankText(p.flex_tier, p.flex_division, p.flex_lp)}${p.flex_wins + p.flex_losses ? `  ·  ${p.flex_wins}W ${p.flex_losses}L` : ""}${rankQueue(p) === "flex" ? "  ·  the rank shown" : ""}`),
    row(rankQueue(p) ? `Overall win rate (${QUEUE[rankQueue(p)]})` : `Win rate (${QUEUE[p.stats_queue || "normal"]} games)`,
      games(p) ? `${pct(p.win_rate)}  ·  ${games(p)} games` : "–"));
  if (games(p)) {
    const bar = el("div", "bar"), fill = el("div");
    fill.style.width = pct(p.win_rate); bar.append(fill); d.append(bar);
  }
  d.append(el("h3", "", "Game stats"),
    row("KDA", p.avg_kills == null ? ratioText(p) || "–" : `${kdaText(p)}  ·  ${ratioText(p)}`),
    row("CS / min", num(p.avg_cs_per_min)),
    row("Vision / min", num(p.avg_vision_per_min)),
    row("Primary role", p.main_role ? roleImg(p.main_role) : "–"),
    row("Secondary role", p.secondary_role ? roleImg(p.secondary_role) : "–"),
    ...(p.recent_games ? [row("Based on", statsBasis(p))] : []));
  d.append(el("h3", "", "Most played in ranked"));
  if (!p.top_champions.length) d.append(row("None", ""));
  else {
    const grid = el("div", "champs");
    for (const c of p.top_champions.slice(0, 3)) {
      const tile = el("div", "champ"), src = champIcon(c.name);
      let ic;
      if (src) { ic = img(src, "ci"); ic.alt = c.name; } else ic = el("div", "ci ph", c.name[0]);   // unknown/new champion: initial
      tile.append(ic, el("div", "cn", c.name), el("div", "cm", `${c.games} games · ${pct(c.wins / c.games)}`));
      tile.title = `${c.name}: ${c.wins} wins in ${c.games} ranked games`;
      grid.append(tile);
    }
    d.append(grid);
  }
  d.append(row("Mastery score", p.mastery_score == null ? "–" : p.mastery_score.toLocaleString()));
  d.append(el("h3", "", "Account"), row("Verified", p.verified ? `Yes${p.verified_at ? " · " + new Date(p.verified_at).toLocaleDateString() : ""}` : "No"),
    row("Registered", p.created_at ?? "–"),
    row("Last updated", p.rank_updated ? `${ago(p.rank_updated)} · ${new Date(p.rank_updated).toLocaleString()}` : "–"));

  showDrawer(d, close);
}
let lastFocus = null;                              // where the reader was before the panel opened
function closeButton() {
  const b = el("button", "close", "✕"); b.setAttribute("aria-label", "Close"); b.onclick = closeDrawer; return b;
}
function showDrawer(d, closeBtn) {
  if (!d.classList.contains("open")) lastFocus = document.activeElement;
  d.classList.add("open"); $("#overlay").classList.add("open"); d.setAttribute("aria-hidden", "false");
  if (closeBtn && closeBtn.focus) closeBtn.focus();
}
function closeDrawer() {
  if (/^#(bracket|swiss)\//.test(location.hash)) syncHash("#tournament");
  $("#drawer").classList.remove("open"); $("#overlay").classList.remove("open");
  $("#drawer").setAttribute("aria-hidden", "true");
  if (lastFocus && lastFocus.focus) lastFocus.focus();
  lastFocus = null;
}
$("#overlay").onclick = closeDrawer;
document.addEventListener("keydown", e => {
  if (e.key === "Escape") { if (menuOpen()) closeMenus(); else closeDrawer(); }
  if (e.key === "/" && !["INPUT", "TEXTAREA"].includes(document.activeElement?.tagName)) {   // "/" jumps to search, like most sites
    e.preventDefault(); ($("#teams-view").hidden ? $("#q") : $("#tq")).focus();
  }
});

$("#theme").onclick = () => {
  const t = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = t; localStorage.setItem("theme", t);
};

/* ---------- teams ---------- */
let teams = [];
const LANES = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"];
const laneOf = m => m.slot || m.main_role;                                   // an assigned lane wins over the player's usual role
const laneIdx = m => { const i = LANES.indexOf(laneOf(m)); return i < 0 ? LANES.length : i; };   // unknown lane sorts last
const byLane = ms => [...ms].sort((a, b) => laneIdx(a) - laneIdx(b));
const sum = xs => xs.reduce((s, x) => s + x, 0);
const mean = xs => xs.length ? sum(xs) / xs.length : null;
const rankFromValue = v => {                                                 // an average rank number back to a tier + division
  const i = Math.min(Math.floor(v / 400), TIERS.length - 1);
  return { tier: TIERS[i], division: i >= 7 ? null : ["IV", "III", "II", "I"][Math.floor(v % 400 / 100)] };
};
const avgText = a => { if (a == null) return "–"; const r = rankFromValue(a); return r.division ? `${title(r.tier)} ${r.division}` : title(r.tier); };
const rankShort = (t, d) => !t ? "Unranked" : TIERS.indexOf(t) >= 7 ? title(t) : `${title(t)} ${d}`;

// Average rank of the whole player pool. An unranked player has no rank of their own, so a team counts them at this value.
const poolAvg = () => mean(players.map(p => rankValue(p.tier, p.division, p.lp)).filter(v => v != null));
function teamStats(t, fill) {
  const vals = t.members.map(m => rankValue(m.tier, m.division, m.lp));
  return { n: t.members.length, unranked: vals.filter(v => v == null).length, avg: mean(vals.map(v => v ?? fill).filter(v => v != null)) };
}
const avgTier = s => s.avg == null ? null : rankFromValue(s.avg).tier;
const tsortDD = dropdown($("#tsort"), [{ value: "name", label: "Name" }, { value: "rank", label: "Average rank" }],
  { prefix: "Sort: ", onChange: () => renderTeams() });

function visibleTeams(fill) {
  const q = $("#tq").value.trim().toLowerCase();
  const list = teams.filter(t => !q || t.name.toLowerCase().includes(q) || t.members.some(m => riotId(m).toLowerCase().includes(q)));
  if (tsortDD.value === "rank") {
    const avg = t => teamStats(t, fill).avg;
    return list.sort((a, b) => (avg(a) == null) - (avg(b) == null) || avg(b) - avg(a) || a.name.localeCompare(b.name));
  }
  return list.sort((a, b) => a.name.localeCompare(b.name));
}

function openTeam(t) {
  const d = $("#drawer"), fill = poolAvg(), s = teamStats(t, fill); d.replaceChildren(); d.classList.remove("wide");
  const close = closeButton();
  const head = el("div", "head"), name = el("div"), h = el("h2", "", t.name);
  name.append(h, el("div", "muted", `${s.n} ${s.n === 1 ? "player" : "players"}`));
  head.append(name, img(rankIcon(avgTier(s)), "emblem"));
  d.append(close, head);

  const wr = mean(t.members.filter(m => games(m)).map(m => m.win_rate)), kda = mean(t.members.filter(m => m.avg_kda != null).map(m => m.avg_kda));
  d.append(el("h3", "", "Team"), row("Average rank", avgText(s.avg)), row("Average win rate", pct(wr)), row("Average KDA", kda == null ? "–" : `${num(kda)}:1`));
  if (s.unranked) d.append(el("p", "note", `${s.unranked} unranked ${s.unranked === 1 ? "player is" : "players are"} counted at the pool average (${avgText(fill)}).`));

  d.append(el("h3", "", "Roster"));
  for (const m of byLane(t.members)) {
    const r = el("button", "mrow"), grow = el("div", "grow"), nm = el("div", "nm", m.game_name), ro = el("div", "ro");
    nm.append(el("span", "tag muted", "#" + m.tag_line)); if (m.verified) nm.append(vbadge()); if (m.id === t.captain) nm.append(el("span", "tag muted", " · Captain"));
    grow.append(nm, el("div", "lvl muted", rankText(m.tier, m.division, m.lp)));
    const dt = discordTag(m, "lvl"); if (dt) grow.append(dt);
    if (m.top_champions.length) grow.append(champStrip(m));
    ro.append(laneOf(m) ? roleImg(laneOf(m)) : el("span", "muted", "–"));
    if (m.secondary_role && m.secondary_role !== laneOf(m)) { const s2 = el("span", "ro2"); s2.append(roleImg(m.secondary_role)); ro.append(s2); }
    r.append(avatar(m), grow, ro, img(rankIcon(m.tier), "em"));
    r.onclick = () => openDrawer(m);
    d.append(r);
  }
  showDrawer(d, close);
}

function renderTeams() {
  $("#tcount").textContent = `${teams.length} ${teams.length === 1 ? "team" : "teams"}`;
  $("#tv").hidden = !teams.length; $("#teams-empty").hidden = !!teams.length;
  if (!teams.length) {
    return $("#teams-empty").replaceChildren(el("b", "", "No teams yet"), "Teams and their rosters will appear here once they're created.");
  }
  const fill = poolAvg(), list = visibleTeams(fill), board = $("#board"); board.replaceChildren();
  if (!list.length) return board.append(el("div", "empty", "No teams match."));

  // One row per team, one column per lane: a roster reads left to right as top, jungle, mid, bot, support.
  const extra = list.some(t => t.members.some(m => !LANES.includes(laneOf(m))));
  const tb = el("table"), hr = el("tr");
  for (const [label, cls] of [["Team", ""], ["Avg rank", ""], ...LANES.map(l => [l, "hide-sm"]), ...(extra ? [["Other", "hide-sm"]] : [])]) {
    const th = el("th", cls), w = el("div", "th-role");
    if (ROLES[label]) { w.append(roleImg(label), el("span", "", ROLES[label])); th.append(w); } else th.textContent = label;
    hr.append(th);
  }
  const thead = el("thead"), body = el("tbody"); thead.append(hr);
  const slotCell = (m, hide = true) => {
    const td = el("td", hide ? "hide-sm" : ""), c = el("div", "slotc" + (m ? "" : " none"));
    if (!m) { c.textContent = "–"; td.append(c); return td; }
    const col = el("div"), nm = el("div", "pnm", m.game_name);
    col.append(nm, el("div", "lvl muted", rankShort(m.tier, m.division)));
    c.append(img(rankIcon(m.tier), "em"), col); td.append(c); td.title = riotId(m);
    td.onclick = e => { e.stopPropagation(); openDrawer(m); };
    return td;
  };
  for (const t of list) {
    const s = teamStats(t, fill), tr = el("tr"); tr.tabIndex = 0;
    const name = el("td", "tn2"); name.append(el("div", "", t.name), el("div", "sub2", `${s.n} ${s.n === 1 ? "player" : "players"}`));
    const avg = el("td"), rk = el("div", "rk"); rk.append(img(rankIcon(avgTier(s))), el("span", "", avgText(s.avg))); avg.append(rk);
    tr.append(name, avg);
    const taken = new Set();
    for (const l of LANES) { const m = t.members.find(x => laneOf(x) === l && !taken.has(x)); if (m) taken.add(m); tr.append(slotCell(m)); }
    if (extra) {
      const rest = t.members.filter(m => !taken.has(m)), td = el("td", "hide-sm");
      rest.forEach(m => td.append(el("div", "pnm", m.game_name))); tr.append(td);
    }
    tr.onclick = () => openTeam(t);
    tr.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openTeam(t); } };
    body.append(tr);
  }
  tb.append(thead, body);
  const box = el("div", "box"), sc = el("div", "scroll"); sc.append(tb); box.append(sc); board.append(box);
}
$("#tq").addEventListener("input", renderTeams);

/* ---------- bracket ---------- */
let bracket = [], swiss = [];                                                            // matches, each with its games (from /api/bracket)
const teamById = id => teams.find(t => t.id === id);
const playerById = id => players.find(p => p.id === id);
const roundLabel = (r, R) => r === R ? "Final" : r === R - 1 ? "Semifinals" : r === R - 2 ? "Quarterfinals" : `Round of ${2 ** (R - r + 1)}`;
const roundOf = (m, R) => m.stage === "swiss" ? `Swiss round ${m.round}` : roundLabel(m.round, R);
const hashOf = m => `#${m.stage === "swiss" ? "swiss" : "bracket"}/${m.round}-${m.slot}`;
const mmss = secs => `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
const fmtWhen = iso => new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
const kfmt = v => Math.abs(v) >= 1000 ? `${(v / 1000).toFixed(1).replace(/\.0$/, "")}k` : String(v);
const seriesScore = m => [m.team_a, m.team_b].map(id => id == null ? 0 : m.games.filter(g => g.winner === id).length);
const totalRounds = () => Math.max(...bracket.map(m => m.round));

const TROPHY = ["M6 9H4.5a2.5 2.5 0 0 1 0-5H6", "M18 9h1.5a2.5 2.5 0 0 0 0-5H18", "M4 22h16", "M10 14.66V17c0 .55-.47.98-.97 1.21C7.85 18.75 7 20.24 7 22",
  "M14 14.66V17c0 .55.47.98.97 1.21C16.15 18.75 17 20.24 17 22", "M18 2H6v7a6 6 0 0 0 12 0V2Z"];
const trophy = () => sv("svg", { viewBox: "0 0 24 24", class: "trophy", "aria-hidden": "true" }, ...TROPHY.map(d => sv("path", { d })));
const teamHue = name => [...name].reduce((h, c) => (h * 31 + c.charCodeAt(0)) % 360, 7);
function mono(t) {                                               // a coloured square with the team's initial: gives every team an identity
  const m = el("span", "t-sq" + (t ? "" : " tbd"), t ? t.name[0].toUpperCase() : "?");
  if (t) m.style.background = `hsl(${teamHue(t.name)} 45% 40%)`;
  return m;
}

let rowsByTeam = {};
function track(id) {                                              // hovering a team lights up its whole path through the bracket
  $("#btree").classList.toggle("tracking", id != null);
  for (const [tid, rows] of Object.entries(rowsByTeam)) rows.forEach(r => r.classList.toggle("hl", id != null && tid === String(id)));
}

function matchCard(m, isFinal) {
  const card = el("div", "bmatch" + (isFinal ? " final" : "")), score = seriesScore(m);
  card.tabIndex = 0; card.setAttribute("role", "button");
  ["a", "b"].forEach((side, i) => {
    const id = m["team_" + side], t = id == null ? null : teamById(id);
    const row = el("div", "bteam" + (m.winner == null ? "" : m.winner === id ? " win" : " lose"));
    row.append(el("span", "seed", m["seed_" + side] == null ? "" : String(m["seed_" + side])), mono(t), el("span", "tn", t ? t.name : "TBD"),
      el("span", "sc", m.games.length ? String(score[i]) : ""));
    if (id != null) { (rowsByTeam[id] ??= []).push(row); row.onmouseenter = () => track(id); row.onmouseleave = () => track(null); }
    card.append(row);
  });
  if (m.status === "live") card.append(el("div", "bstatus live", "LIVE"));
  else if (m.winner == null && m.scheduled_at && m.team_a != null && m.team_b != null) card.append(el("div", "bstatus", fmtWhen(m.scheduled_at)));
  const ta = teamById(m.team_a), tb = teamById(m.team_b);
  card.title = `${ta ? ta.name : "TBD"} vs ${tb ? tb.name : "TBD"}`;
  card.onclick = () => openMatch(m);
  card.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openMatch(m); } };
  return card;
}

// The bracket is a tree: a match's node holds the two matches that feed it (on its left) and its own card.
function bracketNode(pos, r, slot, R) {
  const node = el("div", "bnode");
  if (r > 1) {
    const feeders = el("div", "bfeeders");
    for (const k of [0, 1]) { const w = el("div", "bfeeder"); w.append(bracketNode(pos, r - 1, 2 * slot + k, R)); feeders.append(w); }
    node.append(feeders);
  }
  node.append(matchCard(pos[`${r}-${slot}`], r === R));
  return node;
}

function champTile(final) {
  const t = final.winner == null ? null : teamById(final.winner), box = el("div", "bchamp" + (t ? "" : " tbd")), c = el("div");
  c.append(el("div", "k", "Champion"), el("div", "nm", t ? t.name : "To be decided"));
  box.append(trophy(), c);
  return box;
}

// How a team got to where it is: its opponent and series score in each round it played.
const road = t => bracket.filter(m => m.winner != null && (m.team_a === t.id || m.team_b === t.id)).sort((a, b) => a.round - b.round).map(m => {
  const mine = m.team_a === t.id, [a, b] = seriesScore(m);
  return { round: m.round, opp: teamById(mine ? m.team_b : m.team_a), won: m.winner === t.id, mine: mine ? a : b, theirs: mine ? b : a };
});

function renderBracket() {
  const has = bracket.length > 0;
  $("#bracket-body").hidden = !has; $("#bracket-empty").hidden = has;
  const nTeams = new Set(bracket.flatMap(m => [m.team_a, m.team_b]).filter(x => x != null)).size;
  $("#bcount").textContent = `${nTeams} ${nTeams === 1 ? "team" : "teams"}`;
  if (!has) return $("#bracket-empty").replaceChildren(el("b", "", "No bracket yet"), "The tournament bracket will appear here once it's set up.");

  const R = totalRounds(), pos = {};
  bracket.forEach(m => { pos[`${m.round}-${m.slot}`] = m; });
  const head = $("#bhead"); head.replaceChildren();
  head.style.gridTemplateColumns = `${R > 1 ? `repeat(${R - 1}, 260px) ` : ""}246px 180px`;     // card 220 + connectors 40; final + champion tile
  for (let r = 1; r <= R; r++) {
    const first = pos[`${r}-0`], c = el("div");
    c.append(el("b", "", roundLabel(r, R)), el("span", "", `Best of ${first.best_of}${first.scheduled_at ? " · " + new Date(first.scheduled_at).toLocaleDateString([], { month: "short", day: "numeric" }) : ""}`));
    head.append(c);
  }
  const cc = el("div"); cc.append(el("b", "", "Champion"), el("span", "", "")); head.append(cc);

  rowsByTeam = {};
  const final = pos[`${R}-0`], root = bracketNode(pos, R, 0, R);
  root.append(champTile(final));
  $("#btree").classList.remove("tracking"); $("#btree").replaceChildren(root);

  const champ = final.winner == null ? null : teamById(final.winner), banner = $("#champ-banner");
  banner.hidden = !champ; banner.replaceChildren();
  if (champ) {
    const other = teamById(final.winner === final.team_a ? final.team_b : final.team_a), [a, b] = seriesScore(final);
    const info = el("div"), steps = el("div", "road");
    for (const st of road(champ)) {
      const s2 = el("span", "step"); s2.append(el("span", "rd", roundLabel(st.round, R)), el("b", "", st.opp ? st.opp.name : "–"), el("span", "", `${st.mine}–${st.theirs}`));
      steps.append(s2);
    }
    info.append(el("div", "k", "Champions"), el("div", "cname", champ.name),
      el("div", "muted", `Won the final ${Math.max(a, b)}–${Math.min(a, b)}${other ? ` against ${other.name}` : ""}`),
      el("div", "muted", byLane(champ.members).map(m => m.game_name).join(" · ")), steps);
    banner.append(trophy(), info);
  }
}

/* ---- match detail ---- */
const SVG_NS = "http://www.w3.org/2000/svg";
const sv = (tag, attrs = {}, ...kids) => {
  const e = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  e.append(...kids); return e;
};

const CH = { W: 620, H: 200, L: 46, R: 12, T: 10, B: 22 };

// Line chart of per-minute values. signed: centred on zero with the area above/below shaded per team (gold lead).
function chart(label, minutes, series, { signed = false } = {}) {
  const { W, H, L, R: RT, T, B } = CH, w = W - L - RT, h = H - T - B;
  const all = series.flatMap(x => x.v);
  const hi = signed ? Math.max(1, ...all.map(Math.abs)) : Math.max(1, ...all), lo = signed ? -hi : 0;
  const X = i => L + (i / minutes) * w, Y = v => T + (1 - (v - lo) / (hi - lo)) * h, f = v => v.toFixed(1);
  const svg = sv("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart", role: "img", "aria-label": label });
  for (const t of signed ? [lo, lo / 2, 0, hi / 2, hi] : [0, hi / 2, hi]) {
    svg.append(sv("line", { x1: L, x2: W - RT, y1: f(Y(t)), y2: f(Y(t)), class: "gl" + (signed && t === 0 ? " zero" : "") }),
      sv("text", { x: L - 6, y: f(Y(t) + 3), class: "ax", "text-anchor": "end" }, (signed && t > 0 ? "+" : "") + kfmt(Math.round(t))));
  }
  for (let m = 0; m <= minutes; m += 5) svg.append(sv("text", { x: f(X(m)), y: H - 6, class: "ax", "text-anchor": "middle" }, `${m}m`));
  if (signed) {
    for (const sign of [1, -1]) {
      const pts = series[0].v.map((v, i) => `L${f(X(i))},${f(Y(sign > 0 ? Math.max(v, 0) : Math.min(v, 0)))}`).join(" ");
      svg.append(sv("path", { d: `M${f(X(0))},${f(Y(0))} ${pts} L${f(X(minutes))},${f(Y(0))} Z`, class: sign > 0 ? "f-a" : "f-b" }));
    }
  }
  for (const x of series) svg.append(sv("path", { d: x.v.map((v, i) => `${i ? "L" : "M"}${f(X(i))},${f(Y(v))}`).join(" "), class: "line " + x.cls }));
  return svg;
}

function statRow(label, a, b, fmt = String) {
  const r = el("div", "srow"), tot = a + b || 1, left = el("div", "sl"), right = el("div", "sr");
  const bar = (v, side) => { const t = el("div", "track"), b2 = el("div", "bar2 " + side); b2.style.width = `${v / tot * 100}%`; t.append(b2); return t; };
  left.append(el("span", "val" + (a > b ? " hi" : ""), fmt(a)), bar(a, "a"));
  right.append(bar(b, "b"), el("span", "val" + (b > a ? " hi" : ""), fmt(b)));
  r.append(left, el("div", "lab", label), right);
  return r;
}

const SIDES = ["a", "b"];
const sideTeam = (m, side) => teamById(m["team_" + side]);
const sideName = (m, side) => { const t = sideTeam(m, side); return t ? t.name : "TBD"; };
const winnerSide = (m, g) => g.winner === m.team_a ? "a" : "b";
const sumBy = (xs, f) => xs.reduce((n, x) => n + f(x), 0);
const dot = side => el("span", "dot " + side);

function champImg(name, cls = "cico") {                                   // champion icon, or its initial if we have no icon
  const src = champIcon(name), i = src ? img(src, cls) : el("span", cls + " ph", name[0]);
  if (src) i.alt = name;
  i.title = name; return i;
}

/* ---- series overview ---- */
function spark(vals, minutes) {                                           // tiny gold-lead graph: above the line = team a ahead
  const W = 240, H = 46, hi = Math.max(1, ...vals.map(Math.abs)), X = i => i / minutes * W, Y = v => H / 2 - v / hi * (H / 2 - 3), f = v => v.toFixed(1);
  const svg = sv("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart spark", role: "img", "aria-label": "Gold lead over time" });
  svg.append(sv("line", { x1: 0, x2: W, y1: H / 2, y2: H / 2, class: "gl" }));
  for (const sign of [1, -1]) {
    const pts = vals.map((v, i) => `L${f(X(i))},${f(Y(sign > 0 ? Math.max(v, 0) : Math.min(v, 0)))}`).join(" ");
    svg.append(sv("path", { d: `M0,${f(H / 2)} ${pts} L${W},${f(H / 2)} Z`, class: sign > 0 ? "f-a" : "f-b" }));
  }
  svg.append(sv("path", { d: vals.map((v, i) => `${i ? "L" : "M"}${f(X(i))},${f(Y(v))}`).join(" "), class: "line s-n" }));
  return svg;
}

// Every player's totals across the games of a series.
function seriesLeaders(m) {
  const by = {};
  for (const g of m.games.filter(x => x.data)) for (const p of g.data.players) {
    const r = by[p.id] ??= { id: p.id, side: p.side, lane: p.lane, k: 0, d: 0, a: 0, games: 0, dmg: 0, champs: {} };
    r.k += p.k; r.d += p.d; r.a += p.a; r.games++; r.dmg += p.damage; r.champs[p.champion] = (r.champs[p.champion] || 0) + 1;
  }
  return Object.values(by).map(r => ({ ...r, kda: (r.k + r.a) / Math.max(r.d, 1) })).sort((x, y) => y.kda - x.kda);
}

function overview(m, show) {
  const box = el("div", "ov");
  if (!m.games.length) { box.append(el("p", "muted", "This match hasn't been played yet.")); return box; }
  const [sa, sb] = seriesScore(m), played = m.games.filter(g => g.data), winSide = m.winner === m.team_a ? "a" : m.winner === m.team_b ? "b" : null;

  // result: who won, the game-by-game strip, total time
  const res = el("div", "ovres"), line = el("div", "ovline");
  if (winSide) { line.append(dot(winSide), el("b", "", sideName(m, winSide)), ` won the series ${Math.max(sa, sb)}–${Math.min(sa, sb)}`); }
  else line.append(`Series tied ${sa}–${sb}`);
  const strip = el("div", "gstrip");
  for (const g of m.games) {
    const side = winnerSide(m, g), b = el("button", "gchip " + side, `G${g.game_no}`);
    b.title = `Game ${g.game_no}: ${sideName(m, side)} won`; b.onclick = () => show(g.game_no); strip.append(b);
  }
  const secs = sumBy(m.games, g => g.duration_s || 0);
  res.append(line, strip, el("div", "muted", `${m.games.length} ${m.games.length === 1 ? "game" : "games"} · ${Math.floor(secs / 3600) ? Math.floor(secs / 3600) + "h " : ""}${Math.floor(secs % 3600 / 60)}m of play`));
  box.append(res);

  const leaders = seriesLeaders(m);
  const mvp = leaders.find(r => r.side === winSide);                       // best KDA on the winning team
  if (mvp) {
    const pr = playerById(mvp.id), top = Object.entries(mvp.champs).sort((x, y) => y[1] - x[1])[0][0], c = el("div", "mvpcard");
    c.append(champImg(top, "cico lg"), el("div", "", ""));
    const t = c.children[1]; t.append(el("div", "k", "Series MVP"), el("b", "", pr ? pr.game_name : "Unknown"),
      el("div", "muted", `${mvp.k} / ${mvp.d} / ${mvp.a} over ${mvp.games} games · ${mvp.kda.toFixed(1)} KDA`));
    box.append(c);
  }

  // one card per game, with a mini gold graph
  box.append(el("h3", "", "Games"));
  const grid = el("div", "gcards");
  for (const g of m.games) {
    const side = winnerSide(m, g), card = el("button", "gcard"), top = el("div", "gtop"), d = g.data;
    top.append(el("b", "", `Game ${g.game_no}`), el("span", "muted", mmss(g.duration_s || 0)));
    card.append(top, (() => { const w = el("div", "gwin"); w.append(dot(side), `${sideName(m, side)} won`); return w; })());
    if (d) {
      card.append(spark(d.gold_diff, d.minutes), el("div", "muted gfoot", `${d.a.kills}–${d.b.kills} kills · ${kfmt(Math.abs(d.gold_diff.at(-1)))} gold lead`));
    }
    card.onclick = () => show(g.game_no);
    grid.append(card);
  }
  box.append(grid);

  if (played.length) {
    // totals across the whole series
    box.append(el("h3", "", "Series totals"));
    const legend = el("div", "legend"), la = el("span"), lb = el("span");
    la.append(dot("a"), sideName(m, "a")); lb.append(dot("b"), sideName(m, "b")); legend.append(la, lb); box.append(legend);
    const tot = (side, f) => sumBy(played, g => f(g.data, side));
    box.append(statRow("Games won", sa, sb), statRow("Kills", tot("a", (d, s) => d[s].kills), tot("b", (d, s) => d[s].kills)),
      statRow("Towers", tot("a", (d, s) => d[s].towers), tot("b", (d, s) => d[s].towers)),
      statRow("Dragons", tot("a", (d, s) => d[s].dragons), tot("b", (d, s) => d[s].dragons)),
      statRow("Barons", tot("a", (d, s) => d[s].barons), tot("b", (d, s) => d[s].barons)),
      statRow("Gold", tot("a", (d, s) => d[s].gold), tot("b", (d, s) => d[s].gold), kfmt));

    // every player's series line
    box.append(el("h3", "", "Series leaders"));
    const hdr = el("div", "ld-row hdr"); ["", "Player", "Games", "K / D / A", "KDA"].forEach(t => hdr.append(el("span", "", t))); box.append(hdr);
    for (const r of leaders) {
      const pr = playerById(r.id), row = el("div", "ld-row"), cs = el("span", "lch");
      Object.keys(r.champs).sort((x, y) => r.champs[y] - r.champs[x]).slice(0, 3).forEach(c => cs.append(champImg(c, "cico sm")));
      const name = el("button", "pn-btn", pr ? pr.game_name : "Unknown"); name.onclick = () => pr && openDrawer(pr);
      if (r === mvp) name.append(el("span", "mvp", "MVP"));
      const who = el("span", "ldwho"); who.append(dot(r.side), cs, name);
      row.append(roleImg(r.lane), who, el("span", "", String(r.games)), el("span", "", `${r.k} / ${r.d} / ${r.a}`), el("span", "ldk", r.kda.toFixed(1)));
      box.append(row);
    }
  }
  return box;
}

/* ---- one game ---- */
const EVENT_LABEL = { firstblood: "First blood", tower: "Tower", dragon: "Dragon", baron: "Baron", inhibitor: "Inhibitor", nexus: "Nexus" };

function markerShape(type, x, y) {                                        // a distinct shape per objective type
  const f = v => v.toFixed(1);
  if (type === "tower") return sv("rect", { x: f(x - 4), y: f(y - 4), width: 8, height: 8, rx: 1.5 });
  if (type === "dragon") return sv("circle", { cx: f(x), cy: f(y), r: 4.6 });
  if (type === "baron") return sv("polygon", { points: `${f(x)},${f(y - 6.5)} ${f(x + 6.5)},${f(y)} ${f(x)},${f(y + 6.5)} ${f(x - 6.5)},${f(y)}` });
  if (type === "inhibitor") return sv("polygon", { points: `${f(x)},${f(y - 6)} ${f(x + 6)},${f(y + 5)} ${f(x - 6)},${f(y + 5)}` });
  return sv("circle", { cx: f(x), cy: f(y), r: 3.4, class: "hollow" });   // first blood
}

// Objectives along the same time axis as the gold chart: team a's on the top lane, team b's on the bottom.
function objectiveTrack(m, d) {
  const { W, L, R } = CH, w = W - L - R, H = 54, X = t => L + Math.min(t / 60 / d.minutes, 1) * w;
  const svg = sv("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart track", role: "img", "aria-label": "Objective timeline" });
  for (const [side, y] of [["a", 14], ["b", H - 14]]) {
    svg.append(sv("line", { x1: L, x2: W - R, y1: y, y2: y, class: "gl" }), sv("circle", { cx: L - 14, cy: y, r: 4, class: "k-" + side }));
  }
  for (const e of d.events.filter(x => x.type !== "nexus")) {
    const y = e.side === "a" ? 14 : H - 14;
    svg.append(sv("g", { class: "mk m-" + e.side }, sv("title", {}, `${mmss(e.t)} · ${sideName(m, e.side)} · ${EVENT_LABEL[e.type]}`), markerShape(e.type, X(e.t), y)));
  }
  return svg;
}

function highlights(m, d, g) {
  const out = [], win = winnerSide(m, g), lose = win === "a" ? "b" : "a", diff = d.gold_diff, sgn = win === "a" ? 1 : -1;
  const peak = diff.reduce((best, v, i) => Math.abs(v) > Math.abs(best[0]) ? [v, i] : best, [0, 0]);
  if (Math.abs(peak[0]) >= 1000) out.push(`Largest gold lead: ${sideName(m, peak[0] > 0 ? "a" : "b")} by ${kfmt(Math.abs(peak[0]))} at ${peak[1]}:00`);
  const deficit = Math.max(0, ...diff.map(v => -v * sgn));                          // how far the winner was ever behind
  if (deficit >= 2500) out.push(`Comeback: ${sideName(m, win)} won after trailing by ${kfmt(deficit)}`);
  const by = f => d.players.reduce((best, x) => f(x) > f(best) ? x : best);
  const who = x => { const pr = playerById(x.id); return `${pr ? pr.game_name : "Unknown"} (${x.champion})`; };
  const k = by(x => x.k), dm = by(x => x.damage);
  out.push(`Most kills: ${who(k)}, ${k.k}`, `Most damage: ${who(dm)}, ${kfmt(dm.damage)}`);
  const long = g.duration_s >= 38 * 60, short = g.duration_s <= 26 * 60;
  if (long || short) out.push(long ? `A long one: ${mmss(g.duration_s)}` : `Quick game: ${sideName(m, win)} closed it out in ${mmss(g.duration_s)}`);
  void lose; return out;
}

function draftRows(m, d) {
  const box = el("div", "draft");
  for (const side of SIDES) {
    const row = el("div", "drow"), name = el("span", "dn"), picks = el("span", "dg"), bans = el("span", "dg");
    name.append(dot(side), el("b", "", sideName(m, side)));
    d.players.filter(p => p.side === side).forEach(p => picks.append(champImg(p.champion)));
    (d.bans ? d.bans[side] : []).forEach(c => { const w = el("span", "banw"); w.append(champImg(c, "cico")); bans.append(w); });
    row.append(name, el("span", "dl", "Picks"), picks, el("span", "dl", "Bans"), bans);
    box.append(row);
  }
  return box;
}

function scoreboard(m, side, g) {
  const d = g.data, team = sideTeam(m, side), box = el("div", "sb"), head = el("div", "sb-head");
  head.append(dot(side), el("b", "", team ? team.name : "TBD"), el("span", "muted", g.winner === (team && team.id) ? "  Victory" : "  Defeat"));
  const hdr = el("div", "sb-row hdr");
  ["", "", "Player", "K / D / A", "KP", "CS", "Gold", "Damage", "Vis"].forEach(t => hdr.append(el("span", "", t)));
  box.append(head, hdr);
  const mine = d.players.filter(x => x.side === side), kdaOf = x => (x.k + x.a) / Math.max(x.d, 1);
  const mvp = g.winner === (team && team.id) ? mine.reduce((best, x) => kdaOf(x) > kdaOf(best) ? x : best) : null;   // best KDA on the winning team
  const maxDmg = Math.max(1, ...d.players.map(x => x.damage)), teamKills = d[side].kills;
  for (const pl of mine) {
    const pr = playerById(pl.id), row = el("div", "sb-row"), rl = el("span", "rl");
    rl.append(roleImg(pl.lane));
    const name = el("button", "pn-btn", pr ? pr.game_name : "Unknown"); name.onclick = () => pr && openDrawer(pr);
    if (pl === mvp) name.append(el("span", "mvp", "MVP"));
    const dmg = el("span", "dmg", kfmt(pl.damage)), w = Math.round(pl.damage / maxDmg * 100);
    dmg.style.background = `linear-gradient(90deg, color-mix(in srgb, var(--c${side}) 32%, transparent) ${w}%, transparent ${w}%)`;
    row.append(rl, champImg(pl.champion), name, el("span", "", `${pl.k} / ${pl.d} / ${pl.a}`),
      el("span", "", teamKills ? `${Math.round((pl.k + pl.a) / teamKills * 100)}%` : "–"), el("span", "", String(pl.cs)), el("span", "", kfmt(pl.gold)), dmg,
      el("span", "", pl.vision == null ? "–" : String(pl.vision)));
    if (pl.items && d.version) {                                           // item icons come from Data Dragon (the page's CSP allows that host)
      const bag = el("span", "sb-items");
      pl.items.forEach(id => { if (id) { const i = img(`https://ddragon.leagueoflegends.com/cdn/${d.version}/img/item/${id}.png`, "ico"); i.alt = ""; bag.append(i); } });
      if (bag.children.length) row.append(bag);
    }
    box.append(row);
  }
  return box;
}

function gameView(m, g) {
  if (!g.data) return el("p", "muted", "No detailed stats were recorded for this game.");
  const d = g.data, box = el("div"), win = winnerSide(m, g);
  const legend = el("div", "legend"), la = el("span"), lb = el("span");
  la.append(dot("a"), sideName(m, "a")); lb.append(dot("b"), sideName(m, "b")); legend.append(la, lb);
  box.append(el("div", "gline", `${sideName(m, win)} won in ${mmss(g.duration_s)}`));

  // who got the early objectives
  const firsts = el("div", "firsts"), seen = new Set();
  for (const e of d.events || []) {
    if (e.type === "nexus" || e.type === "inhibitor" || seen.has(e.type)) continue;
    seen.add(e.type);
    const c = el("span", "fchip"); c.append(dot(e.side), `First ${EVENT_LABEL[e.type].toLowerCase().replace("first ", "")} · ${mmss(e.t)}`); c.title = sideName(m, e.side); firsts.append(c);
  }
  if (firsts.children.length) box.append(firsts);
  box.append(legend);

  if (d.bans || d.players.length) box.append(el("h3", "", "Draft"), draftRows(m, d));

  box.append(el("h3", "", "Team stats"));
  const tot = (side, key) => sumBy(d.players.filter(p => p.side === side), p => p[key] || 0);
  const rows = [["Kills", "kills"], ["Gold", "gold", kfmt], ["Towers", "towers"], ["Dragons", "dragons"], ["Barons", "barons"], ["Inhibitors", "inhibitors"]];
  for (const [label, key, fmt] of rows) if (d.a[key] != null) box.append(statRow(label, d.a[key], d.b[key], fmt));
  box.append(statRow("Damage", tot("a", "damage"), tot("b", "damage"), kfmt), statRow("CS", tot("a", "cs"), tot("b", "cs")));
  if (d.players.every(p => p.vision != null)) box.append(statRow("Vision score", tot("a", "vision"), tot("b", "vision")));

  box.append(el("h3", "", "Gold difference"), chart("Gold difference over time", d.minutes, [{ v: d.gold_diff, cls: "s-n" }], { signed: true }));
  if (d.events && d.events.length) {
    box.append(objectiveTrack(m, d));
    const key = el("div", "muted trackkey");
    key.append("Objectives:  ■ tower   ● dragon   ◆ baron   ▲ inhibitor   ○ first blood");
    box.append(key);
  }
  box.append(el("div", "muted", `Above the line: ${sideName(m, "a")} ahead. Below: ${sideName(m, "b")} ahead.`),
    el("h3", "", "Kills over time"), chart("Kills over time", d.minutes, [{ v: d.kills_a, cls: "s-a" }, { v: d.kills_b, cls: "s-b" }]));

  const notes = highlights(m, d, g);
  box.append(el("h3", "", "Highlights"));
  const ul = el("ul", "notes"); notes.forEach(t => ul.append(el("li", "", t))); box.append(ul);

  box.append(el("h3", "", "Scoreboard"), scoreboard(m, "a", g), scoreboard(m, "b", g));
  return box;
}

function openMatch(m, startTab = 0) {
  const d = $("#drawer"); d.replaceChildren(); d.classList.add("wide");
  const R = totalRounds(), ta = teamById(m.team_a), tb = teamById(m.team_b), [sa, sb] = seriesScore(m);
  const close = closeButton();
  const head = el("div", "mhead muted", `${roundOf(m, R)} · Best of ${m.best_of}${m.scheduled_at ? " · " + fmtWhen(m.scheduled_at) : ""}`);
  if (m.status === "live") head.append(" · ", el("b", "live", "LIVE"));
  const line = el("div", "mscore"), side = (t, seed, cls, won) => {
    const s = el("div", `mt ${cls}${won ? " win" : ""}`), n = el("div", "mn"); n.append(el("span", `dot ${cls}`), t ? t.name : "TBD");
    s.append(n, el("div", "muted", seed == null ? "" : `Seed ${seed}`)); return s;
  };
  line.append(side(ta, m.seed_a, "a", m.winner != null && m.winner === m.team_a), el("div", "mnum", m.games.length ? `${sa} – ${sb}` : "vs"),
    side(tb, m.seed_b, "b", m.winner != null && m.winner === m.team_b));

  const tabs = el("div", "tabs2"), body = el("div");
  const show = i => {
    syncHash(`${hashOf(m)}${i ? "/" + i : ""}`);
    [...tabs.children].forEach((b, k) => { b.className = k === i ? "on" : ""; });
    body.replaceChildren(i === 0 ? overview(m, show) : gameView(m, m.games[i - 1]));
  };
  ["Overview", ...m.games.map(g => `Game ${g.game_no}`)].forEach((label, i) => { const b = el("button", "", label); b.onclick = () => show(i); tabs.append(b); });
  d.append(close, head, line, tabs, body);
  show(startTab);
  showDrawer(d, close);
}

/* ---------- overview ---------- */
let siteName = "Tournament", siteInfo = {}, lastLoad = 0;
const goto = h => { location.hash = h; };

function box(...kids) { const b = el("div", "box"); b.append(...kids); return b; }
function section(title, node, linkText, href) {
  const s = el("section"), h = el("h2", "sec", title);
  if (href) { const a = el("a", "", linkText); a.href = href; h.append(a); }
  s.append(h, node); return s;
}
function matchRow(m, R) {
  const b = el("button", "mrow2"), done = m.winner != null, [sa, sb] = seriesScore(m), ta = teamById(m.team_a), tb = teamById(m.team_b);
  const side = (t, id, cls) => { const d = el("span", `tm ${cls}${done ? (m.winner === id ? " win" : " lose") : ""}`); d.append(...(cls === "a" ? [mono(t), el("span", "nm", t ? t.name : "TBD")] : [el("span", "nm", t ? t.name : "TBD"), mono(t)])); return d; };
  b.append(el("span", "rd" + (m.status === "live" ? " live" : ""), m.status === "live" ? "LIVE" : roundOf(m, R)), side(ta, m.team_a, "a"), el("span", "sc" + (m.games.length ? "" : " tbp"), m.games.length ? `${sa} – ${sb}` : "vs"), side(tb, m.team_b, "b"));
  b.onclick = () => goto(hashOf(m));
  return b;
}
function leadRow(i, name, rank, icon, onclick) {
  const b = el("button", "lead"), r = el("span", "rt");
  r.append(el("span", "", rank), img(icon));
  b.append(el("span", "ix", String(i + 1)), el("span", "nm", name), r); b.onclick = onclick; return b;
}
function distRow(label, icon, n, max, color) {
  const r = el("div", "drow2"), lb = el("span", "lb"), bar = el("div", "bar3"), fill = el("div");
  if (icon) lb.append(img(icon)); lb.append(el("span", "", label));
  fill.style.width = `${n / (max || 1) * 100}%`; fill.style.background = color; bar.append(fill);
  r.append(lb, bar, el("span", "ct", String(n))); return r;
}

const stageFirst = ms => [...ms].sort((a, b) => (a.stage === "swiss" ? 0 : 1) - (b.stage === "swiss" ? 0 : 1) || a.round - b.round || a.slot - b.slot);   // Swiss before knockout, then in order

function renderOverview() {
  const v = $("#overview-view"); v.replaceChildren();
  const R = bracket.length ? totalRounds() : 0, every = [...swiss, ...bracket].filter(m => m.team_b != null || m.stage !== "swiss");   // (a bye isn't a match)
  const played = every.filter(m => m.winner != null);
  const final = R ? bracket.find(m => m.round === R && m.slot === 0) : null, champ = final && final.winner != null ? teamById(final.winner) : null;
  const next = every.filter(m => m.winner == null && m.team_a != null && m.team_b != null);
  const fill = poolAvg();

  const head = el("div", "page-head"); head.append(el("h1", "", siteName), el("p", "sub", [siteInfo.date, siteInfo.format].filter(Boolean).join(" · "))); v.append(head);
  const st = el("p", "status"), pill = el("span", "pill", !every.length ? "Registration" : champ ? "Complete" : "In progress");
  if (champ) pill.classList.add("done");
  st.append(pill, el("span", "muted", !every.length ? "No bracket yet. Players and teams are still signing up."
    : champ ? `${champ.name} won the tournament.`
    : `${next.length ? roundOf(stageFirst(next)[0], R) : "Waiting for the next round"} · ${played.length} of ${every.length} matches played`));
  v.append(st);

  const stats = el("div", "stats"), stat = (k, val, icon) => {
    const s = el("div", "stat"), n = el("div", "v"); if (icon) n.append(img(icon)); n.append(el("span", "", val)); s.append(el("div", "k", k), n); stats.append(s);
  };
  stat("Players", String(players.length)); stat("Teams", String(teams.length));
  if (every.length) stat("Matches played", `${played.length} / ${every.length}`);
  const pa = fill == null ? null : rankFromValue(fill).tier;
  stat("Average rank", avgText(fill), pa ? rankIcon(pa) : null);
  v.append(stats);

  if (!every.length) {
    const ol = el("ol", "box join");
    ["In our Discord server, run /register with your Riot ID (Name#TAG).",
     "Set your League profile icon to the one the bot shows you. It checks by itself, which can take a few minutes."
    ].forEach(t => ol.append(el("li", "", t)));
    v.append(section("How to join", ol));
  }

  const cols = el("div", "cols"), left = el("div", "col"), right = el("div", "col");
  if (every.length) {
    const soon = stageFirst(next).slice(0, 4);
    const done = stageFirst(played).reverse().slice(0, 4);
    if (soon.length) left.append(section("Up next", box(...soon.map(m => matchRow(m, R))), "Tournament", "#tournament"));
    if (done.length) left.append(section("Latest results", box(...done.map(m => matchRow(m, R))), soon.length ? "" : "Tournament", soon.length ? "" : "#tournament"));
  }
  if (teams.length) {
    const top = [...teams].sort((a, b) => (teamStats(b, fill).avg ?? -1) - (teamStats(a, fill).avg ?? -1)).slice(0, 5);
    left.append(section("Strongest teams", box(...top.map((t, i) => { const s = teamStats(t, fill); return leadRow(i, t.name, avgText(s.avg), rankIcon(avgTier(s)), () => openTeam(t)); })), "All teams", "#teams"));
  }
  if (!left.children.length) left.append(el("div", "empty", "Matches and teams will show here once they exist."));

  const ranked = players.filter(p => p.tier).sort((a, b) => rankValue(b.tier, b.division, b.lp) - rankValue(a.tier, a.division, a.lp)).slice(0, 5);
  if (ranked.length) right.append(section("Top players", box(...ranked.map((p, i) => leadRow(i, p.game_name, rankText(p.tier, p.division, p.lp), rankIcon(p.tier), () => openDrawer(p)))), "All players", "#players"));
  if (players.length) {
    const groups = [...TIER_FILTERS], count = g => players.filter(p => tierGroup(p.tier) === g).length, mx = Math.max(...groups.map(count));
    const d1 = el("div", "dist"); groups.forEach(g => d1.append(distRow(g === "MASTER" ? "Master+" : title(g), rankIcon(g), count(g), mx, TIER_COLOR[tierKey(g)])));
    right.append(section("Rank spread", box(d1)));
    const rc = r => players.filter(p => p.main_role === r).length, rm = Math.max(...Object.keys(ROLES).map(rc)), d2 = el("div", "dist");
    Object.keys(ROLES).forEach(r => d2.append(distRow(ROLES[r], roleIcon(r), rc(r), rm, "var(--accent)")));
    right.append(section("Main roles", box(d2)));
  }
  cols.append(left, right); v.append(cols);
}

/* ---------- swiss ---------- */
function swissTable() {
  const seed = {}, rec = {};
  swiss.forEach(m => { for (const s of ["a", "b"]) if (m["team_" + s] != null) { seed[m["team_" + s]] = m["seed_" + s]; rec[m["team_" + s]] ??= { w: 0, l: 0, opp: [] }; } });
  swiss.filter(m => m.winner != null).forEach(m => {
    if (m.team_b == null) { rec[m.winner].w++; return; }                                 // a bye counts as a win
    const loser = m.winner === m.team_a ? m.team_b : m.team_a;
    rec[m.winner].w++; rec[loser].l++; rec[m.team_a].opp.push(m.team_b); rec[m.team_b].opp.push(m.team_a);
  });
  const buch = id => rec[id].opp.reduce((n, o) => n + rec[o].w, 0), ids = Object.keys(rec).map(Number);
  ids.sort((x, y) => rec[y].w - rec[x].w || rec[x].l - rec[y].l || buch(y) - buch(x) || seed[x] - seed[y]);   // same order the bot uses
  return { ids, rec, seed, k: ids.length >= 12 ? 3 : 2 };
}

function renderSwiss() {
  const v = $("#swiss-view"); v.replaceChildren();
  const head = el("div", "page-head"); v.append(head);
  if (!swiss.length) {
    head.append(el("h1", "", "Swiss stage"));
    return v.append(el("div", "empty", "The Swiss stage will appear here once the tournament starts."));
  }
  const { ids, rec, seed, k } = swissTable();
  head.append(el("h1", "", "Swiss stage"), el("p", "sub", `Win ${k} matches to reach the playoffs, lose ${k} and you're out. Teams with the same record play each other.`));
  const tb = el("table"), hr = el("tr");
  ["#", "Team", "Record", "Seed", ""].forEach(t => hr.append(el("th", "", t)));
  const th = el("thead"), body = el("tbody"); th.append(hr);
  ids.forEach((id, i) => {
    const t = teamById(id), r = rec[id], status = r.w >= k ? "Through" : r.l >= k ? "Out" : "Playing";
    const tr = el("tr"); tr.tabIndex = 0;
    const nm = el("td", "tn2"); nm.append(mono(t), " ", el("span", "", t ? t.name : "?"));
    tr.append(el("td", "", String(i + 1)), nm, el("td", "", `${r.w}–${r.l}`), el("td", "muted", String(seed[id])), el("td", status === "Through" ? "live" : "muted", status));
    if (t) tr.onclick = () => openTeam(t);
    body.append(tr);
  });
  tb.append(th, body);
  const wrap = el("div", "box"), sc = el("div", "scroll"); sc.append(tb); wrap.append(sc); v.append(section("Standings", wrap));
  const rounds = [...new Set(swiss.map(m => m.round))].sort((a, b) => b - a);                  // newest round first
  for (const r of rounds) {
    const rows = swiss.filter(m => m.round === r).sort((a, b) => a.slot - b.slot).map(m => {
      if (m.team_b != null) return matchRow(m, 0);
      const t = teamById(m.team_a), b = el("div", "mrow2"); b.append(el("span", "rd", "Bye"), el("span", "nm", t ? t.name : "?")); return b;
    });
    v.append(section(`Round ${r}`, box(...rows)));
  }
}

const VIEWS = { overview: renderOverview, players: render, teams: renderTeams, tournament: () => {                                       // one page: playoffs on top once they exist, then the Swiss stage
  renderBracket(); renderSwiss();
  $("#bracket-view").hidden = !bracket.length; $("#swiss-view").hidden = !swiss.length && bracket.length > 0;
} };
const syncHash = h => {   // update the address bar without triggering a re-render (replaceState fires no hashchange)
  if (location.hash !== h) history.replaceState(null, "", h);
};
let viewShown = null;
function route() {
  const [path] = location.hash.slice(1).split("?"), [name, arg, game] = path.split("/");
  const stage = name === "swiss" ? swiss : bracket;                           // #swiss/1-0 and #bracket/1-0 are match links into the one page
  const v = name === "swiss" || name === "bracket" ? "tournament" : VIEWS[name] ? name : "overview";
  document.title = `${v === "overview" ? siteName : `${title(v)} · ${siteName}`}`;
  for (const n of Object.keys(VIEWS)) { $(`#${n}-view`).hidden = v !== n; const t = $(`#tab-${n}`); t.classList.toggle("on", v === n); if (v === n) t.setAttribute("aria-current", "page"); else t.removeAttribute("aria-current"); }
  if (v === "players" && viewShown !== "players") stateFromHash();   // read filters from the link only when arriving, not on every refresh
  if (v !== viewShown) window.scrollTo(0, 0);
  viewShown = v;
  VIEWS[v]();
  if (v === "tournament" && arg) {                                            // deep link to a match
    const m = stage.find(x => `${x.round}-${x.slot}` === arg);
    if (m) openMatch(m, Math.min(Number(game) || 0, m.games.length));
  }
}
window.addEventListener("hashchange", () => { if (!location.hash.startsWith("#players?")) viewShown = null; route(); });

const stamp = () => { $("#stamp").textContent = lastLoad ? `Updated ${ago(new Date(lastLoad).toISOString())}` : "Loading"; };
let lastData = "", loading = null, failures = 0;
async function load() {
  if (loading) return loading;                                  // one load at a time: a refresh while one is running joins it
  return loading = fetchAll().finally(() => { loading = null; });
}
const DEMO = location.pathname === "/demo";                  // the /demo page shows only dummy data
if (DEMO) { $("#demo-banner").hidden = false; document.title = "Demo · " + document.title; }
async function fetchAll() {
  const q = DEMO ? "?demo" : "";
  try {
    const [p, t, b, c, mt] = await Promise.all([fetch("/api/players" + q), fetch("/api/teams" + q), fetch("/api/bracket" + q),
      fetch("/assets/champions/index.json").catch(() => null), fetch("/api/meta").catch(() => null)]);   // icons and name are optional: the page works without them
    if (!p.ok || !t.ok || !b.ok) throw new Error("bad status");
    const [pt, tt, bt] = await Promise.all([p.text(), t.text(), b.text()]);
    $("#err").hidden = true; $("#loading").hidden = true; failures = 0; lastLoad = Date.now(); stamp();
    if (c && c.ok && !Object.keys(champIds).length) champIds = await c.json();
    if (mt && mt.ok && siteName === "Tournament") {
      siteInfo = await mt.json(); siteName = siteInfo.name || siteName; $("#brand").textContent = siteName;
    }
    if (pt + tt + bt === lastData && viewShown) return;        // nothing changed: leave the page, and the reader's place on it, alone
    lastData = pt + tt + bt;
    const everything = JSON.parse(bt);
    players = JSON.parse(pt); teams = JSON.parse(tt);
    swiss = everything.filter(m => m.stage === "swiss"); bracket = everything.filter(m => m.stage !== "swiss");
    route();
  } catch {
    $("#err").hidden = false; $("#loading").hidden = true;
    setTimeout(load, Math.min(1000 * 2 ** failures++, 10000));  // a hiccup (busy database, dropped connection) shouldn't leave a blank page for 10 seconds
  }
}
$("#refresh").onclick = load;
$("#retry").onclick = load;
document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
setInterval(() => { if (!document.hidden) load(); }, 10000);     // new sign-ups and teams show up within seconds
setInterval(stamp, 30000);
load();
