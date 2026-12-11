"use strict";
/* Nope UI. Snapshot only: reads data.json, prints receipts. Every string from
   the data is untrusted (token names come from the wild) and is escaped.
   Every field may be null or missing; one broken receipt never kills the page. */
const $ = (s, r = document) => r.querySelector(s);
/* Strip control + bidi-override characters too: real pool names carry them
   (one live receipt is "\u202eEVIG"), and a token does not get to reorder our page. */
const esc = v => String(v ?? "").replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]/g, "")
  .replace(/[&<>"']/g, c =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const isNum = v => typeof v === "number" && Number.isFinite(v);
const DASH = "—";
const int = v => isNum(v) ? Math.round(v).toLocaleString("en-US") : DASH;
const fix = (v, d = 1) => isNum(v) ? v.toFixed(d) : DASH;
function usd(v, full) {
  if (!isNum(v)) return DASH;
  const a = Math.abs(v), s = v < 0 ? "-$" : "$";
  if (!full && a >= 1e6) return s + (a / 1e6).toFixed(a >= 1e7 ? 1 : 2) + "M";
  if (!full && a >= 1e5) return s + Math.round(a / 1e3) + "k";
  if (a > 0 && a < 0.01) return s + a.toPrecision(3);
  return s + a.toLocaleString("en-US", { minimumFractionDigits: full ? 2 : 0, maximumFractionDigits: full || a < 100 ? 2 : 0 });
}
const pct = (v, d = 1) => isNum(v) ? v.toFixed(d) + "%" : DASH;
const ageH = v => !isNum(v) ? DASH : v < 1 ? Math.max(1, Math.round(v * 60)) + " min" : fix(v) + " h";
const prob = v => isNum(v) ? Math.round(v * 100) + "%" : DASH;
const brierFmt = v => isNum(v) ? v.toFixed(4) : DASH;
const parseT = v => { const t = v ? Date.parse(v) : NaN; return Number.isFinite(t) ? t : null; };
function fmtT(v) {
  const t = typeof v === "number" ? v : parseT(v);
  if (t == null) return DASH;
  return new Date(t).toISOString().slice(0, 16).replace("T", " ") + " UTC";
}
function ageText(t) {
  if (t == null) return "age unknown";
  const m = Math.round((Date.now() - t) / 60000);
  if (m < 1) return "just now";
  if (m < 60) return m + " min ago";
  if (m < 60 * 48) return (m / 60).toFixed(m < 600 ? 1 : 0) + " h ago";
  return Math.round(m / 1440) + " days ago";
}
const safeUrl = v => (typeof v === "string" && /^https:\/\/[^\s"'<>]+$/.test(v)) ? v : null;
const line = (k, v, cls = "") =>
  `<div class="line ${cls}"><span class="k">${esc(k)}</span><span class="dots"></span><span class="v">${v}</span></div>`;
function barcode(hash, w = 190, h = 34) {
  const s = String(hash || "").replace(/[^0-9a-f]/gi, "");
  if (s.length < 8) return "";
  let x = 0, rects = "";
  const unit = w / 95;
  for (let i = 0; i < s.length && x < w - 4; i++) {
    const n = parseInt(s[i], 16), bw = unit * (1 + (n % 3));
    if (i % 2 === 0) rects += `<rect x="${x.toFixed(1)}" y="0" width="${bw.toFixed(1)}" height="${h}"/>`;
    x += bw + unit * (n % 2 ? 1 : 1.6);
  }
  return `<svg class="barcode" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-hidden="true" fill="#241c12">${rects}</svg>`;
}

let DATA = null, RECEIPTS = [];
const state = { q: "", verdict: "", agent: "", audited: false, shown: 30 };
const HORIZONS = [1, 6, 24];
const auditOf = (r, h) => (r && r.audits && r.audits[String(h)]) || null;
function dueAt(r, h) {
  const t = parseT(r && (r.fetched_at_utc || r.recorded_at_utc));
  return t == null ? null : t + h * 3600000;
}
function earliestPending(receipts) {
  let best = null;
  for (const r of receipts) for (const h of HORIZONS)
    if (!auditOf(r, h)) { const d = dueAt(r, h); if (d != null && (best == null || d < best)) best = d; }
  return best;
}
function auditStamp(a) {
  if (!a) return null;
  if (a.status === "unresolvable" || a.outcome == null)
    return `<span class="mini-stamp ms-unresolvable">UNRESOLVABLE</span>`;
  return a.outcome
    ? `<span class="mini-stamp ms-collapsed">COLLAPSED</span>`
    : `<span class="mini-stamp ms-survived">SURVIVED</span>`;
}
function auditRow(r, h) {
  const a = auditOf(r, h), p = r.event && r.event.probability ? r.event.probability[String(h)] : null;
  if (a) return `<div class="audit-row"><span>${h}h said ${prob(a.probability ?? p)}${isNum(a.brier) ? ` · Brier ${brierFmt(a.brier)}` : ""}</span>${auditStamp(a)}</div>`;
  const d = dueAt(r, h), overdue = d != null && d < Date.now();
  const short = d == null ? DASH : new Date(d).toISOString().slice(5, 16).replace("T", " ") + " UTC";
  return `<div class="audit-row"><span>${h}h ${overdue ? "awaiting Auditor" : "due"} ${esc(short)}</span><span class="mini-stamp ms-pending">PENDING</span></div>`;
}
const verdictClass = v => ["NOPE", "WATCH", "PAPER"].includes(v) ? v : "WATCH";

function receiptCard(r, i, compact) {
  const pool = r.pool || {}, m = r.market || {}, d = r.derived || {};
  const p = (r.event && r.event.probability) || {};
  const exit500 = d.exit_cost && d.exit_cost["500"] ? d.exit_cost["500"].impact_pct : null;
  const reasons = Array.isArray(r.reasons) ? r.reasons.slice(0, compact ? 2 : 3) : [];
  return `<div class="card-wrap"><article class="paper receipt-card ${i % 2 ? "tilt-r" : "tilt-l"}"
    tabindex="0" role="button" data-receipt="${esc(r.receipt_id)}"
    aria-label="Open receipt ${esc(r.receipt_id || "")}, ${esc(pool.name || "unknown pool")}, verdict ${esc(r.verdict || "unknown")}">
    <div class="card-top"><span>${esc(r.receipt_id || "RECEIPT")}</span><span>${esc(fmtT(r.recorded_at_utc))}</span></div>
    <span class="stamp stamp-${verdictClass(r.verdict)}" aria-hidden="true">${esc(r.verdict || "?")}</span>
    <h3 class="pool-name">${esc(pool.name || "Unnamed pool")}</h3>
    <p class="pool-meta">${r.agent_name ? `<span class="agent-tag">${esc(r.agent_name)}</span> ` : ""}${esc([pool.dex_id, pool.source_list].filter(Boolean).join(" · "))}</p>
    <hr class="tear">
    ${line("RESERVE", esc(usd(m.reserve_usd)))}
    ${line("POOL AGE", ageH(m.pool_age_hours))}
    ${line("EXIT $500 COSTS", esc(pct(exit500)))}
    ${line("RISK TOTAL", (isNum(r.risk_points) ? fix(r.risk_points, 0) : DASH) + " / 100", "total")}
    ${r.hard_rule && r.hard_rule.rule ? `<p class="mono-small" style="color:var(--red);margin:6px 0 0">HARD RULE FIRED — ${esc(r.hard_rule.rule)}${isNum(r.hard_rule.exit_impact_500_pct) ? ` (measured ${pct(r.hard_rule.exit_impact_500_pct)})` : ""}</p>` : ""}
    ${reasons.length ? `<ul class="reasons">${reasons.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}
    <div class="probs" aria-label="Collapse probability by horizon">
      ${HORIZONS.map(h => `<div><b>${prob(p[String(h)])}</b><span>collapse ${h}h</span></div>`).join("")}
    </div>
    <div class="audit-rows">${HORIZONS.map(h => auditRow(r, h)).join("")}</div>
    ${barcode(r.hash)}
    <p class="hash-short">${esc(String(r.hash || "").slice(0, 16))}${r.hash ? "…" : "no hash on file"}</p>
  </article></div>`;
}

/* ---------- hero ---------- */
function renderHero() {
  const s = DATA.summary || {}, bv = s.by_verdict || {}, all = (s.brier || {}).all || {};
  const chain = s.chain || {};
  const asOf = parseT(DATA.data_as_of_utc);
  const age = $("#data-age");
  age.textContent = `Snapshot, not live · data as of ${fmtT(DATA.data_as_of_utc)} (${ageText(asOf)}) · generated ${fmtT(DATA.generated_at_utc)}`;
  if (asOf != null && Date.now() - asOf > 6 * 3600000) age.classList.add("stale");
  const first = parseT(s.next_audit_due_at_utc) ?? earliestPending(RECEIPTS);
  const brierLine = isNum(all.score) && all.n > 0
    ? line("BRIER (ALL)", `${brierFmt(all.score)} <span class="n-tag">n=${int(all.n)}</span>`, "total")
    : `<div class="line total"><span class="k">BRIER</span><span class="dots"></span><span class="v">n=0</span></div>
       <p class="mono-small muted" style="margin:2px 0 0">No score yet, and we will not invent one.${first ? ` First audits due ${esc(fmtT(first))}.` : ""}</p>`;
  $("#hero-receipt").innerHTML = `
    <p class="receipt-head">*** NOPE — SHIFT TOTALS ***</p>
    <p class="receipt-sub">${esc(DATA.attribution || "Data: CoinGecko / GeckoTerminal")} · ${esc((DATA.model || {}).name || "nope-heuristic")} ${esc((DATA.model || {}).version || "v0")}, not ML</p>
    ${line("RECEIPTS ISSUED", int(s.receipts ?? RECEIPTS.length))}
    <div class="line"><span class="k">NOPE</span><span class="dots"></span><span class="v red">${int(bv.NOPE)}</span></div>
    <div class="line"><span class="k">WATCH</span><span class="dots"></span><span class="v amber">${int(bv.WATCH)}</span></div>
    <div class="line"><span class="k">PAPER</span><span class="dots"></span><span class="v green">${int(bv.PAPER)}</span></div>
    ${line("POOLS SEEN", int(s.pools_seen))}
    <hr class="tear">
    ${line("AUDITS RESOLVED", int(s.audits_resolved))}
    ${line("AUDITS PENDING", int(s.audits_pending))}
    ${isNum(s.audits_unresolvable) && s.audits_unresolvable ? line("UNRESOLVABLE", int(s.audits_unresolvable)) : ""}
    ${brierLine}
    <hr class="tear">
    ${line("CHAIN RECORDS", int(chain.records))}
    <div class="line"><span class="k">CHAIN</span><span class="dots"></span><span class="v ${chain.verified ? "green" : "red"}">${chain.verified ? "VERIFIED" : "NOT VERIFIED"}</span></div>
    ${barcode(chain.head_hash)}
    <p class="hash-short">HEAD ${esc(String(chain.head_hash || "").slice(0, 20))}${chain.head_hash ? "…" : ""}</p>
    <p class="receipt-foot">NO REFUNDS · NO REWRITES</p>`;
}

/* ---------- receipts ---------- */
function filtered() {
  const q = state.q.trim().toLowerCase();
  return RECEIPTS.filter(r => {
    if (state.verdict && r.verdict !== state.verdict) return false;
    if (state.agent && r.agent_id !== state.agent) return false;
    if (state.audited && !HORIZONS.some(h => auditOf(r, h))) return false;
    if (!q) return true;
    const pool = r.pool || {};
    return [r.receipt_id, pool.name, pool.address, pool.dex_id, r.agent_name, pool.base_token_id]
      .some(v => String(v || "").toLowerCase().includes(q));
  });
}
function renderReceipts() {
  const list = filtered(), grid = $("#receipt-grid");
  /* The list is a window, the numbers are not: say so where people search,
     so a filter never silently claims to have searched the whole ledger. */
  const total = DATA.receipts_total ?? (DATA.summary || {}).receipts ?? RECEIPTS.length;
  const windowed = total > RECEIPTS.length;
  $("#result-count").textContent = RECEIPTS.length
    ? `${list.length} of ${RECEIPTS.length} receipts${windowed ? " in this snapshot" : ""}${state.q || state.verdict || state.agent || state.audited ? " match" : ""} · newest first`
    : "";
  $("#receipts-disclosure").textContent = !RECEIPTS.length ? "" : windowed
    ? `Showing the latest ${int(DATA.receipts_latest_limit)} receipts plus the pinned demo and biggest-miss receipts — ${int(RECEIPTS.length)} of ${int(total)}. Search and filters cover this page snapshot only; the full hash-chained ledger (${int(total)} receipts) is data/receipts.jsonl in the repo. Every total, score and calibration number on this page is computed from the full ledger.`
    : `All ${int(total)} receipts are in this snapshot. The full hash-chained ledger is data/receipts.jsonl in the repo.`;
  grid.innerHTML = list.length
    ? list.slice(0, state.shown).map((r, i) => receiptCard(r, i)).join("")
    : `<div class="empty-note">${RECEIPTS.length ? "Nothing on the spike matches that" + (windowed ? " in this snapshot — older receipts live in data/receipts.jsonl in the repo" : "") + ". The printer is innocent." : "No receipts yet. The Scout has not finished its first cycle — check the snapshot label at the top."}</div>`;
  $("#print-more").hidden = list.length <= state.shown;
}

/* ---------- detail ---------- */
function detailHTML(r) {
  const pool = r.pool || {}, m = r.market || {}, d = r.derived || {}, ev = r.event || {};
  const p = ev.probability || {}, url = safeUrl(pool.url);
  const comps = Array.isArray(r.components) ? r.components : [];
  const wins = m.windows || {};
  const winRows = ["m5", "m15", "m30", "h1", "h6", "h24"].filter(k => wins[k]).map(k => {
    const w = wins[k];
    return `<tr><td><strong>${k}</strong></td><td>${usd(w.volume_usd)}</td>
      <td class="${isNum(w.price_change_pct) ? (w.price_change_pct < 0 ? "neg" : "pos") : ""}">${isNum(w.price_change_pct) ? (w.price_change_pct > 0 ? "+" : "") + pct(w.price_change_pct) : DASH}</td>
      <td>${int(w.buys)} / ${int(w.sells)}</td><td>${int(w.unique_traders)}</td></tr>`;
  }).join("");
  const exits = d.exit_cost ? ["100", "500", "1000"].filter(k => d.exit_cost[k]).map(k =>
    `<tr><td>$${k}</td><td>${pct(d.exit_cost[k].impact_pct, 2)}</td><td>${usd(d.exit_cost[k].est_loss_usd, true)}</td></tr>`).join("") : "";
  const audits = HORIZONS.map(h => {
    const a = auditOf(r, h);
    if (!a) return `<div class="audit-row"><span><strong>${h}h</strong> · said ${prob(p[String(h)])}</span>
      <span class="due">due ${esc(fmtT(dueAt(r, h)))}</span><span class="mini-stamp ms-pending">PENDING</span></div>`;
    const e = a.evidence || {};
    return `<div style="border-top:1px dotted #cbb98f;padding:10px 0">
      <div class="audit-row" style="border:0;padding:0"><span><strong>${h}h</strong> · said ${prob(a.probability)}${isNum(a.brier) ? ` · Brier ${brierFmt(a.brier)}` : ""}</span>${auditStamp(a)}</div>
      ${a.reason ? `<p class="mono-small muted">${esc(a.reason)}</p>` : ""}
      <p class="mono-small" style="margin:6px 0 0">Price at receipt ${usd(e.price_at_receipt, true)} → lowest low ${usd(e.min_low_in_window, true)} (${pct(e.price_drop_pct)} drop)${isNum(e.price_at_audit) ? ` · at audit ${usd(e.price_at_audit, true)}` : ""}<br>
      Reserve ${usd(e.reserve_at_receipt, true)} → ${usd(e.reserve_at_audit, true)} at audit check (${pct(e.reserve_drop_pct)} drop) · ${int(e.ohlcv_bars)} OHLCV bars · audited ${esc(fmtT(a.audited_at_utc))}</p></div>`;
  }).join("");
  return `<div class="paper detail-paper">
    <div class="dialog-actions">
      <button type="button" id="detail-print">Print this receipt</button>
      <button type="button" id="detail-close">Close ✕</button>
    </div>
    <div class="card-top"><span>${esc(r.receipt_id || "RECEIPT")}${isNum(r.seq) ? " · SEQ " + r.seq : ""}</span><span>${esc(fmtT(r.recorded_at_utc))}</span></div>
    <span class="stamp stamp-${verdictClass(r.verdict)}" style="top:74px" aria-hidden="true">${esc(r.verdict || "?")}</span>
    <h2 id="detail-title">${esc(pool.name || "Unnamed pool")}</h2>
    <p class="pool-meta">${r.agent_name ? `<span class="agent-tag">${esc(r.agent_name)}</span> ` : ""}${esc([pool.dex_id, pool.source_list, pool.pool_created_at ? "pool created " + fmtT(pool.pool_created_at) : ""].filter(Boolean).join(" · "))}</p>
    <hr class="tear">
    ${line("PRICE", esc(usd(m.price_usd, true)))}
    ${line("RESERVE", esc(usd(m.reserve_usd, true)))}
    ${line("FDV", esc(usd(m.fdv_usd, true)))}
    ${line("MARKET CAP", esc(usd(m.market_cap_usd, true)))}
    ${line("POOL AGE", ageH(m.pool_age_hours))}
    ${line("RISK TOTAL", (isNum(r.risk_points) ? fix(r.risk_points, 0) : DASH) + " / 100" + (isNum(r.risk_points_raw) && r.risk_points_raw !== r.risk_points ? ` (raw ${fix(r.risk_points_raw, 0)})` : ""), "total")}
    ${Array.isArray(r.reasons) && r.reasons.length ? `<h3>Why, in plain English</h3><ul class="reasons">${r.reasons.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}
    ${comps.length ? `<h3>The eight checks, itemised</h3>` + comps.map(c => `
      <div class="bar-row"><span class="lbl">${esc(c.label || c.id)}${c.fired ? ' <span class="neg">×</span>' : ""}</span>
      <span class="pts2">${fix(c.points)} / ${fix(c.max_points, 0)}</span>
      <span class="bar ${c.fired ? "fired" : ""}"><i style="width:${isNum(c.points) && isNum(c.max_points) && c.max_points > 0 ? Math.min(100, c.points / c.max_points * 100) : 0}%"></i></span>
      ${c.evidence ? `<span class="ev">${esc(c.evidence)}</span>` : ""}</div>`).join("") : ""}
    ${winRows ? `<h3>Market windows at receipt time</h3><div class="table-wrap"><table>
      <thead><tr><th>Window</th><th>Volume</th><th>Price</th><th>Buys / sells</th><th>Traders</th></tr></thead>
      <tbody>${winRows}</tbody></table></div>` : ""}
    <h3>Derived, not decorated</h3>
    ${line("RESERVE / FDV", isNum(d.reserve_to_fdv) ? pct(d.reserve_to_fdv * 100) : DASH)}
    ${line("CHURN 24H (VOL/RESERVE)", isNum(d.churn_h24) ? fix(d.churn_h24) + "×" : DASH)}
    ${line("CHURN 1H", isNum(d.churn_h1) ? fix(d.churn_h1, 2) + "×" : DASH)}
    ${line("TXNS PER TRADER 24H", fix(d.trader_concentration_h24))}
    ${line("BUY/SELL 1H", fix(d.buy_sell_ratio_h1, 2))}
    ${line("SELL PRESSURE 1H", isNum(d.sell_pressure_h1) ? pct(d.sell_pressure_h1 * 100, 0) : DASH)}
    ${exits ? `<h3>Can you get out?</h3><table><thead><tr><th>Sell</th><th>Est. impact</th><th>Est. loss</th></tr></thead><tbody>${exits}</tbody></table>
      ${d.exit_cost_note ? `<p class="mono-small muted">${esc(d.exit_cost_note)}</p>` : ""}` : ""}
    <h3>The bet, written down first</h3>
    <p class="mono-small">“${esc(ev.definition || DATA.event_definition || "")}”</p>
    <div class="probs">${HORIZONS.map(h => `<div><b>${prob(p[String(h)])}</b><span>collapse ${h}h</span></div>`).join("")}</div>
    <h3>The Auditor's stamps</h3>${audits}
    <hr class="tear">
    ${pool.address ? `<p class="mono-small">Pool <span class="hash-full">${esc(pool.address)}</span>${url ? `<br><a href="${esc(url)}" target="_blank" rel="noopener noreferrer">Open pool on GeckoTerminal ↗</a>` : ""}</p>` : ""}
    <p class="hash-full">HASH ${esc(r.hash || DASH)}<br>PREV ${esc(r.prev_hash || DASH)}</p>
    ${barcode(r.hash, 230, 40)}
    <p class="receipt-foot">PRINTED BEFORE THE OUTCOME · NO REWRITES</p>
  </div>`;
}
function openDetail(id, push) {
  const r = RECEIPTS.find(x => x.receipt_id === id);
  if (!r) return;
  const dlg = $("#detail");
  dlg.innerHTML = detailHTML(r);
  dlg.setAttribute("aria-labelledby", "detail-title");
  if (!dlg.open) dlg.showModal();
  $("#detail-close").addEventListener("click", () => dlg.close());
  $("#detail-print").addEventListener("click", () => window.print());
  dlg.onclick = e => { if (e.target === dlg) dlg.close(); };
  if (push !== false) history.replaceState(null, "", "#" + encodeURIComponent(id));
}

/* ---------- league ---------- */
function renderLeague() {
  const agents = Array.isArray(DATA.agents) ? DATA.agents : [];
  if (!agents.length) return;
  $("#league").hidden = false; $("#nav-league").hidden = false;
  const sel = $("#agent-filter");
  agents.forEach(a => { const o = document.createElement("option"); o.value = a.agent_id || ""; o.textContent = a.name || a.agent_id; sel.appendChild(o); });
  $("#agent-filter-wrap").hidden = false;

  /* One pool, three receipts: grouped by pool AND fetch instant, so a
     pre-league core receipt from an earlier cycle can never be dressed up as
     a fourth league receipt printed "the same cycle". */
  const byPool = new Map();
  for (const r of RECEIPTS) {
    const k = r.pool && r.pool.address;
    if (!k || !r.agent_id) continue;
    const gk = k + "|" + (r.fetched_at_utc || r.recorded_at_utc || "");
    if (!byPool.has(gk)) byPool.set(gk, new Map());
    if (!byPool.get(gk).has(r.agent_id)) byPool.get(gk).set(r.agent_id, r);
  }
  let best = null;
  for (const m of byPool.values()) {
    if (m.size < 2) continue;
    const rs = [...m.values()];
    const resolved = rs.filter(r => HORIZONS.some(h => { const a = auditOf(r, h); return a && a.outcome != null; })).length;
    const score = rs.length * 100 + resolved * 20 + new Set(rs.map(r => r.verdict)).size * 5
      + rs.filter(r => HORIZONS.some(h => auditOf(r, h))).length;
    if (!best || score > best.score) best = { rs, score };
  }
  if (best) {
    const order = agents.map(a => a.agent_id);
    best.rs.sort((a, b) => order.indexOf(a.agent_id) - order.indexOf(b.agent_id));
    const stamps = best.rs.flatMap(r => HORIZONS.map(h => auditOf(r, h)).filter(Boolean));
    const resolved = stamps.filter(a => a.outcome != null);
    const verdict = resolved.length
      ? ` — THE AUDITOR SAYS ${resolved[0].outcome ? "IT COLLAPSED" : "IT SURVIVED"} AT ${resolved[0].horizon_hours}H`
      : stamps.length ? " — AUDITED, BUT UNRESOLVABLE (NO PRICE PATH OBSERVED)"
      : ". THE AUDITOR HAS NOT SPOKEN YET";
    $("#league-demo").innerHTML = `
      <p class="demo-title">ONE POOL — <strong>${esc((best.rs[0].pool || {}).name || "")}</strong> — ${best.rs.length} RECEIPTS FROM ONE FETCH, ${esc(fmtT(best.rs[0].fetched_at_utc || best.rs[0].recorded_at_utc))}${verdict}</p>
      <div class="demo-grid">${best.rs.map((r, i) => receiptCard(r, i, true)).join("")}</div>`;
  }
  /* Only league Skeptics are ranked. The pre-league core stays on the board
     with its own n, unranked: it never had a paper wallet or league peers. */
  const ranked = agents.filter(a => a.paper && a.brier && a.brier.all && a.brier.all.n > 0 && isNum(a.brier.all.score))
    .sort((a, b) => a.brier.all.score - b.brier.all.score);
  const rankOf = a => { const i = ranked.indexOf(a); return i >= 0 ? "#" + (i + 1) : null; };
  const rows = [...ranked, ...agents.filter(a => !ranked.includes(a))].map(a => {
    const b = a.brier || {}, paper = a.paper || {}, bv = a.by_verdict || {};
    const cell = h => { const x = b[String(h)] || {}; return `<span class="n-tag">${h}h</span> ` + (isNum(x.score) && x.n > 0 ? `${brierFmt(x.score)} <span class="n-tag">n=${int(x.n)}</span>` : `<span class="n-tag">n=0, not due</span>`); };
    const miss = (a.biggest_misses || [])[0];
    return `<tr>
      <td class="agent-cell">${rankOf(a) ? `<span class="rank">${rankOf(a)}</span> ` : ""}${esc(a.name || a.agent_id)}
        ${a.tagline ? `<br><span class="n-tag" style="white-space:normal">${esc(a.tagline)}</span>` : ""}
        ${rankOf(a) ? "" : `<br><span class="waiting">${a.paper ? "waiting for audits" : "pre-league · unranked, kept"}</span>`}</td>
      <td>${int(a.receipts)}<br><span class="n-tag">${int(bv.NOPE)}N · ${int(bv.WATCH)}W · ${int(bv.PAPER)}P</span></td>
      <td>${cell(1)}<br>${cell(6)}<br>${cell(24)}</td>
      <td>${b.all && isNum(b.all.score) && b.all.n > 0 ? `<strong>${brierFmt(b.all.score)}</strong> <span class="n-tag">n=${int(b.all.n)}</span>` : `<span class="n-tag">n=0 — no score invented</span>`}</td>
      <td>${a.paper ? `${usd(paper.equity_usd ?? paper.cash_usd, true)} <span class="n-tag">paper equity, from ${usd(paper.start_usd ?? 1000)}</span><br>
        <span class="n-tag" style="white-space:normal">cash ${usd(paper.cash_usd, true)} · ${int(paper.open_positions)} open · ${int(paper.closed_positions)} closed${paper.skipped_positions ? ` · ${int(paper.skipped_positions)} skipped at the cap` : ""} · realised ${usd(paper.realised_pnl_usd, true)} · marked at last audit, not live</span>`
        : `<span class="n-tag">no paper wallet — pre-league</span>`}</td>
      <td>${miss ? `${esc(miss.pool_name || miss.receipt_id)}<br><span class="n-tag">said ${prob(miss.probability)}, ${miss.outcome ? "collapsed" : "survived"} · Brier ${brierFmt(miss.brier)}</span>` : `<span class="n-tag">none yet</span>`}</td>
    </tr>`;
  }).join("");
  $("#league-board").innerHTML = `<div class="league-table-wrap"><table class="dark-table">
    <thead><tr><th>Skeptic</th><th>Receipts</th><th>Brier 1h / 6h / 24h</th><th>Brier all</th><th>Paper wallet</th><th>Biggest miss</th></tr></thead>
    <tbody>${rows}</tbody></table></div>
    <p class="result-count">Ranked by Brier only where n&gt;0, league Skeptics only; the pre-league core stays unranked with its own n. ${esc((DATA.league || {}).note || "")} Paper balances are replayed from the ledger, marked at the last audit — never live-priced. The losers stay on the board, wallet and all.</p>`;
}

/* ---------- auditor ---------- */
function calibrationSVG(cal) {
  const W = 440, H = 350, L = 46, B = 40, T = 30, R = 14, iw = W - L - R, ih = H - T - B;
  const X = v => L + v * iw, Y = v => T + (1 - v) * ih;
  let g = "";
  for (let i = 0; i <= 4; i++) {
    const v = i / 4;
    g += `<line x1="${X(v)}" y1="${T}" x2="${X(v)}" y2="${T + ih}" stroke="#3a2f22"/><line x1="${L}" y1="${Y(v)}" x2="${L + iw}" y2="${Y(v)}" stroke="#3a2f22"/>
      <text x="${X(v)}" y="${H - 22}" text-anchor="middle">${v * 100}%</text><text x="${L - 7}" y="${Y(v) + 3}" text-anchor="end">${v * 100}%</text>`;
  }
  const pts = cal.filter(c => c.n > 0 && isNum(c.mean_probability) && isNum(c.observed_rate)).map(c => {
    const r = Math.min(15, 5 + Math.sqrt(c.n) * 2.4);
    return `<circle cx="${X(c.mean_probability)}" cy="${Y(c.observed_rate)}" r="${r}" fill="rgba(232,115,106,.82)" stroke="#f5eedd" stroke-width="1.4">
      <title>${esc(c.bucket)}: said ${prob(c.mean_probability)}, happened ${prob(c.observed_rate)}, n=${c.n}</title></circle>
      <text x="${X(c.mean_probability)}" y="${Y(c.observed_rate) - r - 4}" text-anchor="middle">n=${int(c.n)}</text>`;
  }).join("");
  return `<svg class="cal-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Calibration chart. The table beside it carries the same numbers.">
    ${g}<line x1="${X(0)}" y1="${Y(0)}" x2="${X(1)}" y2="${Y(1)}" stroke="#d8a24a" stroke-dasharray="5 5"/>
    <text x="${X(.97)}" y="${Y(.90)}" text-anchor="end">perfect</text>${pts}
    <text x="${L + iw / 2}" y="${H - 4}" text-anchor="middle">what we printed</text>
    <text x="12" y="${T + ih / 2}" text-anchor="middle" transform="rotate(-90 12 ${T + ih / 2})">what happened</text></svg>`;
}
function renderAuditor() {
  const s = DATA.summary || {}, b = s.brier || {}, base = s.base_rate || {};
  const cal = Array.isArray(s.calibration) ? s.calibration : [];
  const all = b.all || {}, first = parseT(s.next_audit_due_at_utc) ?? earliestPending(RECEIPTS);
  const card = (label, x, br) => `<div class="card-wrap"><div class="paper brier-card">
      <p class="hz">${esc(label)}</p>
      ${isNum(x && x.score) && x.n > 0
        ? `<p class="score">${brierFmt(x.score)}</p><p class="n-big">n = ${int(x.n)}${x.n < 20 ? " · an anecdote" : ""}</p>`
        : `<p class="score none">NO SCORE<br>YET</p><p class="n-big">n = 0</p>`}
      ${br ? `<p class="base">base rate ${isNum(br.rate) ? prob(br.rate) + " collapsed" : "—"} <span class="n-tag">n=${int(br.n)}</span></p>` : ""}
    </div></div>`;
  let html = `<div class="brier-grid">
    ${HORIZONS.map(h => card(h + " hour Brier", b[String(h)], base[String(h)])).join("")}
    ${card("All horizons", all, null)}</div>`;
  if (!all.n) {
    html += `<div class="empty-note">The Auditor's desk is empty — honestly empty.<br>
      ${first ? `First audits due <strong>${esc(fmtT(first))}</strong>.` : "No receipts are waiting yet."}
      The receipts above are already hashed; we cannot edit them while we wait.</div>`;
    $("#auditor-body").innerHTML = html; return;
  }
  const misses = Array.isArray(DATA.biggest_misses) ? DATA.biggest_misses : [];
  /* The honest headline, computed from the calibration buckets in this very
     snapshot — never typed in. If our priors are too low, the page says so. */
  const filled = cal.filter(c => c.n > 0 && isNum(c.mean_probability) && isNum(c.observed_rate));
  const calN = filled.reduce((t, c) => t + c.n, 0);
  if (calN > 0) {
    const said = filled.reduce((t, c) => t + c.n * c.mean_probability, 0) / calN;
    const happened = filled.reduce((t, c) => t + c.n * c.observed_rate, 0) / calN;
    const gap = happened - said;
    const horizonsIn = HORIZONS.filter(h => (b[String(h)] || {}).n > 0).map(h => h + "h").join(", ");
    const attempted = (s.audits_resolved || 0) + (s.audits_unresolvable || 0);
    const migration = ((DATA.methodology || {}).limitations || []).find(x => /migrat/i.test(x));
    html += `<div class="confession">
      <p class="confession-head">*** WHAT THE AUDITS SAY ABOUT US, SO FAR ***</p>
      <p>Across <strong>n=${int(calN)}</strong> resolved audits (${esc(horizonsIn || "no horizon")} only, so far), we printed an average collapse probability of <strong>${prob(said)}</strong>. It happened <strong>${prob(happened)}</strong> of the time.
      ${gap > 0.02 ? `<strong>Our priors were too low.</strong> The long tail collapsed faster than heuristic v0 dared to print — that is the calibration finding, not a bug we get to hide. The mapping stays published as-is while n grows; quietly retuning it mid-flight would make every earlier receipt a lie.`
        : gap < -0.02 ? `<strong>Our priors were too high.</strong> We printed more doom than the long tail delivered at this n. The mapping stays published as-is while n grows; quietly retuning it mid-flight would make every earlier receipt a lie.`
        : `At this n the average is close, which proves little: check the buckets below, not the average.`}</p>
      ${attempted ? `<p><strong>${int(s.audits_unresolvable || 0)} of ${int(attempted)} attempted audits (${prob((s.audits_unresolvable || 0) / attempted)}) were unresolvable</strong> — no OHLCV bars in the window, so the price path was never observed. They are excluded from Brier and counted here in the open: a pool too quiet to audit is suspicious, not a win. ${int(s.audits_pending)} audits are still pending${s.next_audit_due_at_utc ? `; the next falls due ${esc(fmtT(s.next_audit_due_at_utc))}` : ""}.</p>` : ""}
      ${migration ? `<p><strong>One way this number can mislead, disclosed:</strong> ${esc(migration)}</p>` : ""}
    </div>`;
  }
  html += `<div class="auditor-grid">
    <div class="panel"><h3>Calibration</h3>
      <p class="sub">When we print 70%, does it happen 70% of the time? Dot size is n. Empty buckets stay empty.</p>
      ${calibrationSVG(cal)}
      <div class="table-wrap"><table class="dark-table"><thead><tr><th>Printed</th><th>n</th><th>Mean said</th><th>Happened</th></tr></thead>
      <tbody>${cal.map(c => `<tr><td>${esc(c.bucket)}</td><td>${int(c.n)}</td><td>${prob(c.mean_probability)}</td><td>${prob(c.observed_rate)}</td></tr>`).join("")}</tbody></table></div>
    </div>
    <div class="panel"><h3>Biggest misses, ours included</h3>
      <p class="sub">Worst Brier first. A NOPE that survived hurts exactly as much as a PAPER that collapsed, and both are printed here.</p>
      ${misses.length ? misses.map(m => `<div class="miss">
        <button type="button" data-receipt="${esc(m.receipt_id)}">${esc(m.pool_name || m.receipt_id)} ↗</button>
        <p class="figures">${esc(m.verdict || "")} · ${int(m.horizon_hours)}h · said ${prob(m.probability)} collapse · ${m.outcome ? "COLLAPSED" : "SURVIVED"} · Brier ${brierFmt(m.brier)}</p>
        ${m.one_liner ? `<p>${esc(m.one_liner)}</p>` : ""}</div>`).join("")
        : `<p class="sub">No resolved misses to confess yet.</p>`}
    </div></div>`;
  $("#auditor-body").innerHTML = html;
}

/* ---------- methodology ---------- */
function paramsDL(obj, depth) {
  if (!obj || typeof obj !== "object") return esc(obj ?? DASH);
  return `<dl>${Object.entries(obj).map(([k, v]) => `<dt>${esc(k.replace(/_/g, " "))}</dt><dd>${
    v && typeof v === "object" && !Array.isArray(v)
      ? Object.entries(v).map(([a, c]) => `${esc(a.replace(/_/g, " "))}: <strong>${esc(typeof c === "object" ? JSON.stringify(c) : c)}</strong>`).join(" · ")
      : esc(Array.isArray(v) ? v.join(", ") : v)}</dd>`).join("")}</dl>`;
}
function renderMethodology() {
  const m = DATA.methodology || {};
  const comps = Array.isArray(m.components) ? m.components : [];
  /* Engine shape: methodology.agents is an object {agents:[...], paper_rules,
     no_backdating, sample}. Older/array shapes still accepted. */
  const agentBox = (m.agents && !Array.isArray(m.agents)) ? m.agents : {};
  const agents = (Array.isArray(m.agents) ? m.agents : agentBox.agents || []).length
    ? (Array.isArray(m.agents) ? m.agents : agentBox.agents).map(a => {
        if (a.parameters) return a;
        const { agent_id, name, tagline, ...parameters } = a;
        return { agent_id, name, tagline, parameters };
      })
    : (DATA.agents || []).map(a => ({ agent_id: a.agent_id, name: a.name, parameters: a.parameters }));
  $("#methodology-body").innerHTML = `
    <p class="event-box">THE EVENT, VERBATIM — “${esc(DATA.event_definition || "")}”<br>
    <span class="n-tag">Reserve is only observable at audit check time, not continuously. That limitation is part of the product, not a footnote we hope you skip.</span></p>
    <div class="method-grid">
      <div class="table-wrap"><table class="dark-table comp-table">
        <thead><tr><th>Check</th><th>Max</th><th>What it measures, and why</th></tr></thead>
        <tbody>${comps.map(c => `<tr><td>${esc(c.label || c.id)}</td><td class="pts">${fix(c.max_points, 0)}</td>
          <td>${esc(c.what_it_measures || "")}${c.why ? `<br><span class="n-tag" style="white-space:normal">${esc(c.why)}</span>` : ""}</td></tr>`).join("")}</tbody>
      </table></div>
      <div class="fine-print">
        <h3>Thresholds</h3>
        <p>${m.verdict_thresholds && typeof m.verdict_thresholds === "object"
          ? Object.entries(m.verdict_thresholds).map(([k, v]) => `<strong>${esc(k)}</strong> ${esc(typeof v === "object" ? JSON.stringify(v) : v)}`).join(" · ")
          : esc(m.verdict_thresholds || "NOPE ≥55 · WATCH 35–54 · PAPER <35 (per-agent parameters below may differ)")}</p>
        <h3>Probabilities</h3><p>${esc(m.probability_mapping || "A documented monotone mapping from risk points and horizon. A prior to be calibrated in public, not a fitted model.")}</p>
        <h3>CoinGecko endpoints, and why</h3>
        <ul>${(m.endpoints || []).map(e => `<li><span class="endpoint">${esc(e.path || e)}</span>${e.why ? `<br>${esc(e.why)}` : ""}</li>`).join("")}</ul>
        <h3>Limitations, unabridged</h3>
        <ul>${(m.limitations || []).map(x => `<li>${esc(x)}</li>`).join("")}</ul>
        <p>${esc(DATA.attribution || "Data: CoinGecko / GeckoTerminal")}</p>
      </div>
    </div>
    ${agents.length ? `<h3 style="font-family:var(--mono);margin:40px 0 4px">Every Skeptic's parameters. No black boxes.</h3>
      <div class="params-grid">${agents.map((a, i) => `<div class="card-wrap"><div class="paper params-card ${i % 2 ? "tilt-r" : "tilt-l"}">
        <h3>${esc(a.name || a.agent_id)}</h3><hr class="tear">${paramsDL(a.parameters || a)}
        <p class="receipt-foot">PARAMETERS, NOT PERSONALITY</p></div></div>`).join("")}</div>` : ""}
    ${[["Paper wallet rules", agentBox.paper_rules], ["No backdating", agentBox.no_backdating], ["The sample", agentBox.sample]]
      .filter(([, v]) => v).map(([k, v]) => `<div class="fine-print" style="margin-top:22px;max-width:58em"><h3>${esc(k)}</h3><p>${esc(v)}</p></div>`).join("")}`;
}

/* ---------- boot ---------- */
function wire() {
  $("#search").addEventListener("input", e => { state.q = e.target.value; state.shown = 30; renderReceipts(); });
  $("#verdict-filters").addEventListener("click", e => {
    const b = e.target.closest("button"); if (!b) return;
    state.verdict = b.dataset.verdict; state.shown = 30;
    document.querySelectorAll("#verdict-filters button").forEach(x => x.setAttribute("aria-pressed", x === b));
    renderReceipts();
  });
  $("#agent-filter").addEventListener("change", e => { state.agent = e.target.value; state.shown = 30; renderReceipts(); });
  $("#audited-only").addEventListener("change", e => { state.audited = e.target.checked; state.shown = 30; renderReceipts(); });
  $("#print-more").addEventListener("click", () => { state.shown += 30; renderReceipts(); });
  document.addEventListener("click", e => {
    const el = e.target.closest("[data-receipt]");
    if (el && !e.target.closest("a")) openDetail(el.dataset.receipt);
  });
  document.addEventListener("keydown", e => {
    if ((e.key === "Enter" || e.key === " ") && e.target.matches && e.target.matches(".receipt-card")) {
      e.preventDefault(); openDetail(e.target.dataset.receipt);
    }
  });
  $("#detail").addEventListener("close", () => {
    if (/^#NOPE-/.test(location.hash)) history.replaceState(null, "", location.pathname + location.search);
  });
}
async function boot() {
  wire();
  try {
    const res = await fetch("data.json", { cache: "no-cache" });
    if (!res.ok) throw new Error("HTTP " + res.status);
    DATA = await res.json();
  } catch (err) {
    $("#data-age").textContent = "No snapshot could be loaded (" + err.message + ").";
    $("#hero-receipt").innerHTML = `<p class="receipt-head">*** PAPER JAM ***</p>
      <hr class="tear"><p class="mono-small">This page reads <strong>data.json</strong> next to itself, and browsers will not fetch it from a bare <code>file://</code> page. Serve the folder instead:</p>
      <pre style="background:#241c12;color:#f0e6d2;padding:12px;overflow-x:auto;font-size:.78rem">python3 -m nope run
python3 -m http.server -d docs 8000</pre>
      <p class="mono-small">Then open http://localhost:8000 — the receipts will print.</p>
      <p class="receipt-foot">NO DATA WAS INVENTED FOR THIS ERROR</p>`;
    $("#receipt-grid").innerHTML = `<div class="empty-note">No data.json, no receipts, no pretending.</div>`;
    return;
  }
  RECEIPTS = Array.isArray(DATA.receipts) ? DATA.receipts : [];
  renderHero(); renderLeague(); renderReceipts(); renderAuditor(); renderMethodology();
  const id = decodeURIComponent(location.hash.slice(1));
  if (id && RECEIPTS.some(r => r.receipt_id === id)) openDetail(id, false);
  else if (/^NOPE-\d+$/.test(id)) $("#receipts-disclosure").textContent +=
    ` ${id} is not in this page snapshot — look it up in the full ledger, data/receipts.jsonl in the repo.`;
}
boot();
