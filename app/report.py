"""CSV export and self-contained, client-ready HTML report (hospitality Local SEO layout)."""
from __future__ import annotations

import csv
import html
import io
import json
import logging
import os
import re
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .ranking import norm, review_keys, target_listing


def rank_label(p: Dict) -> str:
    if p.get("status") != "done":
        return p.get("status", "")
    return str(p["rank"]) if p.get("rank") is not None else "20+"


def render_csv(scan: Dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    prm = scan["params"]
    w.writerow(["business", "keyword", "grid", "spacing_km", "zoom", "pin", "row", "col",
                "lat", "lng", "status", "rank",
                "competitor_1", "competitor_1_rating", "competitor_1_reviews",
                "competitor_2", "competitor_2_rating", "competitor_2_reviews",
                "competitor_3", "competitor_3_rating", "competitor_3_reviews",
                "error", "scraped_at"])
    for p in scan["points"]:
        comps = (p.get("competitors") or [])[:3]
        comp_cells: List = []
        for i in range(3):
            c = comps[i] if i < len(comps) else {}
            comp_cells += [c.get("name", ""), c.get("rating", ""), c.get("reviews_count", "")]
        w.writerow([prm["business"], prm["keyword"], f'{prm["grid_size"]}x{prm["grid_size"]}',
                    prm["spacing_km"], prm["zoom"], p["index"] + 1, p["row"], p["col"],
                    p["lat"], p["lng"], p.get("status"), rank_label(p)] + comp_cells +
                   [p.get("error") or "", p.get("scraped_at") or ""])
    return buf.getvalue()


# Raw string: backslashes below are JavaScript escapes, not Python ones.
_REPORT_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<script>
// Collect errors before anything else loads so #debug-banner can show them on phones
// (no devtools on iPhone Safari). Resource errors (tiles, CDN fallbacks) are handled
// where they happen; only genuine script errors are queued here.
window.__dbgQ = [];
window.__dbg = function (m) { window.__dbgQ.push(String(m)); };
window.addEventListener("error", function (e) {
  if (e.target && e.target !== window) return;
  window.__dbg("JS error: " + e.message + (e.lineno ? " (line " + e.lineno + ")" : ""));
}, true);
window.addEventListener("unhandledrejection", function (e) {
  window.__dbg("Promise error: " + ((e.reason && e.reason.message) || e.reason));
});
</script>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"
  integrity="sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY=" crossorigin=""
  onerror="this.onerror=null;this.href='https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.css'">
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"
  integrity="sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=" crossorigin=""></script>
<script>window.L || document.write('<script src="https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.js" integrity="sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=" crossorigin=""><\/script>')</script>
<style>
 :root{--ink:#1c2430;--muted:#6b7280;--line:#e7e2d9;--bg:#f7f4ef;--card:#fff;--accent:#0f4c5c;--gold:#b8913a;
   --r1:#16a34a;--r2:#f59e0b;--r3:#ea580c;--r4:#dc2626;--rx:#64748b}
 *{box-sizing:border-box}
 body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;margin:0;color:var(--ink);background:var(--bg);-webkit-text-size-adjust:100%;line-height:1.45}
 .wrap{max-width:1100px;margin:0 auto;padding:28px 20px 40px}
 .hero{background:var(--accent);color:#fff;border-radius:16px;padding:26px 26px 22px;margin-bottom:22px}
 .eyebrow{font-size:12px;letter-spacing:.14em;text-transform:uppercase;color:#e9d9b0;margin-bottom:6px}
 .hero h1{font-family:Georgia,"Times New Roman",serif;font-weight:600;font-size:30px;margin:0 0 18px;line-height:1.15}
 .meta{display:grid;grid-template-columns:repeat(5,1fr);gap:14px;margin:0}
 .meta div{border-top:1px solid rgba(255,255,255,.25);padding-top:8px;min-width:0}
 .meta dt{font-size:11px;text-transform:uppercase;letter-spacing:.08em;color:#cfe0e4}
 .meta dd{margin:2px 0 0;font-weight:600;font-size:14px;overflow-wrap:anywhere}
 .meta small,.cell small{display:block;font-weight:400;font-size:12px;opacity:.8}
 section{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:20px;margin-bottom:20px}
 h2{font-family:Georgia,"Times New Roman",serif;font-size:21px;font-weight:600;margin:0 0 4px}
 .num{display:inline-block;width:26px;height:26px;border-radius:50%;background:var(--gold);color:#fff;font:700 13px/26px -apple-system,sans-serif;text-align:center;margin-right:8px;vertical-align:3px}
 .lede{color:var(--muted);font-size:14px;margin:0 0 16px}
 h3{font-size:15px;margin:18px 0 8px}
 .kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:16px}
 .kpi{background:var(--bg);border-radius:10px;padding:12px 14px}
 .kpi b{display:block;font-size:24px} .kpi span{color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.05em}
 .tablewrap{overflow-x:auto;-webkit-overflow-scrolling:touch}
 table{width:100%;border-collapse:collapse;font-size:13px}
 th,td{padding:9px 10px;border-bottom:1px solid #f0ece5;text-align:left;vertical-align:top}
 th{background:#faf8f4;font-weight:600;font-size:12px;color:#4b5563;white-space:nowrap}
 td.n,th.n{text-align:right;white-space:nowrap}
 tr.me td{background:#fdf7e7;font-weight:600} tr.me td:first-child{box-shadow:inset 3px 0 0 var(--gold)}
 .tag{display:inline-block;font-size:10px;font-weight:700;letter-spacing:.05em;text-transform:uppercase;background:var(--gold);color:#fff;border-radius:4px;padding:1px 5px;margin-left:6px;vertical-align:1px}
 .note{color:var(--muted);font-size:12px;margin:10px 0 0}
 /* iPhone Safari: explicit block + fixed height so Leaflet never measures a 0-height box. */
 #map{width:100%;height:420px;min-height:360px;display:block;border-radius:10px;border:1px solid var(--line);background:#e5e7eb}
 #debug-banner{display:none;background:#fef2f2;border:1px solid #fecaca;color:#991b1b;border-radius:8px;padding:10px 12px;font-size:12px;margin-bottom:10px;overflow-wrap:anywhere}
 #debug-banner.show{display:block} #debug-banner.info{background:#eff6ff;border-color:#bfdbfe;color:#1e3a8a}
 #debug-banner b{display:block;margin-bottom:2px}
 .legend{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:13px;margin-bottom:10px}
 .dot{display:inline-block;width:11px;height:11px;border-radius:50%;margin-right:6px;vertical-align:-1px}
 .pin{width:30px;height:30px;border-radius:50%;color:#fff;font:700 12px/30px sans-serif;text-align:center;border:2px solid #fff;box-shadow:0 1px 4px rgba(0,0,0,.4)}
 #inspector{margin-top:12px;background:var(--bg);border-radius:10px;padding:14px;font-size:13px;min-height:60px}
 #inspector .hd{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:8px}
 #inspector table{background:#fff;border-radius:8px}
 .rk{font-weight:700}
 .score-card{display:grid;grid-template-columns:180px 1fr;gap:24px;align-items:center}
 .gauge{position:relative;width:170px;height:170px}
 .gauge svg{width:100%;height:100%;transform:rotate(-90deg)}
 .gauge circle{fill:none;stroke-width:11}
 .gauge .track{stroke:#efe9de}
 #ring{stroke-linecap:round;transition:stroke-dashoffset .7s cubic-bezier(.2,.7,.2,1),stroke .4s}
 .gauge-num{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center}
 .gauge-num b{font-size:44px;line-height:1;font-variant-numeric:tabular-nums} .gauge-num span{color:var(--muted);font-size:12px}
 .pill{display:inline-block;border-radius:999px;padding:4px 12px;font-weight:700;font-size:13px;color:#fff;transition:background .3s}
 #score-delta{margin:8px 0 12px;font-size:14px}
 .brk{list-style:none;margin:0;padding:0;font-size:13px}
 .brk li{display:grid;grid-template-columns:1fr 90px 64px;gap:10px;align-items:center;padding:4px 0}
 .brk small{display:block;color:var(--muted);font-size:11px}
 .bar{height:7px;background:#efe9de;border-radius:4px;overflow:hidden}
 .bar i{display:block;height:100%;background:var(--accent);transition:width .6s}
 .brk .na{color:var(--muted);font-size:11px;text-align:right}
 .brk .pts{text-align:right;font-variant-numeric:tabular-nums}
 .checklist{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:18px}
 .fix{display:flex;gap:12px;align-items:flex-start;border:1px solid var(--line);border-radius:10px;padding:12px;cursor:pointer;transition:border-color .2s,background .2s;-webkit-tap-highlight-color:transparent}
 .fix input{width:22px;height:22px;margin:1px 0 0;accent-color:var(--accent);flex:none}
 .fix.on{border-color:var(--accent);background:#f0f6f7}
 .fix b{display:block;font-size:14px} .fix span{display:block;color:var(--muted);font-size:12px;margin-top:2px}
 .gain{margin-left:auto;flex:none;font-weight:700;font-size:12px;color:var(--accent);background:#e3eff1;border-radius:6px;padding:2px 7px;white-space:nowrap}
 .gapgrid{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:14px}
 .gapgrid div{background:var(--bg);border-radius:10px;padding:10px 12px}
 .gapgrid b{display:block;font-size:22px} .gapgrid span{font-size:12px;color:var(--muted)}
 .opp{border-left:4px solid var(--gold);background:#fdf7e7;border-radius:8px;padding:12px 14px;font-size:14px;margin:14px 0}
 .opp b:first-child{display:block;font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:#8a6a22;margin-bottom:4px}
 .minibar{display:inline-block;width:60px;height:6px;background:#efe9de;border-radius:3px;overflow:hidden;vertical-align:middle;margin-left:6px}
 .minibar i{display:block;height:100%;background:var(--r1)}
 .rev{display:grid;grid-template-columns:1fr 1fr;gap:20px;margin-top:6px}
 .field{display:block;margin-bottom:12px}
 .field span{display:block;font-size:12px;font-weight:600;color:#4b5563;margin-bottom:4px}
 .field .in{display:flex;align-items:center;border:1px solid #d6d0c4;border-radius:8px;background:#fff;overflow:hidden}
 .field .in:focus-within{border-color:var(--accent);box-shadow:0 0 0 3px #d5e6ea}
 .field em{font-style:normal;color:var(--muted);padding:0 10px;font-size:14px}
 /* 16px+ so iOS Safari doesn't zoom the page on focus */
 .field input{border:0;outline:0;font-size:16px;padding:10px;width:100%;min-width:0;background:transparent;font-variant-numeric:tabular-nums}
 .split{display:grid;grid-template-columns:1fr 1fr;gap:10px}
 .out{background:var(--accent);color:#fff;border-radius:12px;padding:18px}
 .out .big{font-size:30px;font-weight:700;margin:2px 0 10px;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
 .out dl{margin:0;display:grid;grid-template-columns:1fr auto;gap:6px 12px;font-size:13px}
 .out dt{opacity:.8} .out dd{margin:0;text-align:right;font-weight:600;font-variant-numeric:tabular-nums}
 .out p{font-size:11px;opacity:.75;margin:12px 0 0}
 details{margin-top:6px} summary{cursor:pointer;font-weight:600;font-size:14px;padding:6px 0}
 footer{color:var(--muted);font-size:12px;text-align:center;margin-top:10px}
 @media (max-width:860px){.meta{grid-template-columns:repeat(2,1fr)} .checklist,.rev{grid-template-columns:1fr} .gapgrid{grid-template-columns:repeat(2,1fr)}}
 @media (max-width:640px){.wrap{padding:14px 10px 30px} .hero{padding:20px 16px;border-radius:12px} .hero h1{font-size:24px}
   section{padding:16px 14px;border-radius:12px} .kpis{grid-template-columns:repeat(2,1fr);gap:8px} .kpi b{font-size:21px}
   th,td{padding:7px 8px} .score-card{grid-template-columns:1fr;justify-items:center;text-align:center}
   .score-card .brk{text-align:left;width:100%} .gauge{width:150px;height:150px}}
</style></head><body><div class="wrap">

<header class="hero">
 <div class="eyebrow">Local SEO · Google Maps Geo-Grid Audit</div>
 <h1 id="venue-title"></h1>
 <dl class="meta">
  <div><dt>Target venue</dt><dd id="m-venue"></dd></div>
  <div><dt>Search keyword(s)</dt><dd id="m-kw"></dd></div>
  <div><dt>Location / center</dt><dd id="m-loc"></dd></div>
  <div><dt>Grid size &amp; spacing</dt><dd id="m-grid"></dd></div>
  <div><dt>Scan date</dt><dd id="m-date"></dd></div>
 </dl>
</header>

<section id="overlook">
 <h2><span class="num">1</span>Competitive Overlook</h2>
 <p class="lede">How the venue compares with the competitors that appear most often across the search grid.</p>
 <div class="kpis">
  <div class="kpi"><span>Top-3 share (SoLV)</span><b id="solv"></b><span>Pins in the map pack</span></div>
  <div class="kpi"><span>Avg grid rank</span><b id="atrp"></b><span>20+ counted as 21</span></div>
  <div class="kpi"><span>Avg rank when found</span><b id="arp"></b><span>Pins in the top 20</span></div>
  <div class="kpi"><span>Found</span><b id="found"></b><span>Pins ranking top 20</span></div>
 </div>
 <div class="tablewrap"><table id="overlook-table"></table></div>
 <p class="note" id="overlook-note"></p>
</section>

<section id="geogrid">
 <h2><span class="num">2</span>Geo-Grid Ranking Map</h2>
 <p class="lede">Each pin is a Google Maps search for the keyword from that spot. Tap a pin to see who ranks there.</p>
 <div class="legend">
  <span><i class="dot" style="background:var(--r1)"></i>Top 3</span>
  <span><i class="dot" style="background:var(--r2)"></i>4–10</span>
  <span><i class="dot" style="background:var(--r3)"></i>11–20</span>
  <span><i class="dot" style="background:var(--r4)"></i>20+</span>
  <span><i class="dot" style="background:var(--rx)"></i>Not scanned</span>
 </div>
 <div id="debug-banner" role="status" aria-live="polite"></div>
 <div id="map"></div>
 <div id="inspector">Tap any pin on the map to see the top local competitors at that location.</div>
</section>

<section id="score">
 <h2><span class="num">3</span>Google Maps Score</h2>
 <p class="lede">A 0–100 score from map-pack visibility, reviews and profile signals. Tick the fixes to preview the projected score.</p>
 <div class="score-card">
  <div class="gauge">
   <svg viewBox="0 0 120 120" aria-hidden="true"><circle class="track" cx="60" cy="60" r="52"/><circle id="ring" cx="60" cy="60" r="52"/></svg>
   <div class="gauge-num"><b id="score-num">0</b><span>out of 100</span></div>
  </div>
  <div style="width:100%">
   <span class="pill" id="score-status"></span>
   <p id="score-delta"></p>
   <ul class="brk" id="score-break"></ul>
  </div>
 </div>
 <h3>Fix checklist</h3>
 <div class="checklist" id="fixes"></div>
 <p class="note">Projected scores are estimates that assume each fix is fully carried out. They are not guaranteed ranking outcomes.</p>
</section>

<section id="gap">
 <h2><span class="num">4</span>Visibility Gap &amp; Revenue Impact</h2>
 <p class="lede" id="gap-lede"></p>
 <div class="gapgrid" id="gap-kpis"></div>
 <div class="opp" id="gap-opp"></div>
 <div class="tablewrap"><table id="gap-table"></table></div>
 <p class="note" id="gap-rings"></p>

 <h3 style="margin-top:24px">Direction Requests &amp; Revenue Impact</h3>
 <div class="rev">
  <div>
   <label class="field"><span>Current monthly direction requests</span>
    <div class="in"><input id="rv-cur" type="text" inputmode="numeric" autocomplete="off"><em>/ month</em></div></label>
   <div class="split">
    <label class="field"><span>Projected % lift</span>
     <div class="in"><input id="rv-lift" type="text" inputmode="decimal" autocomplete="off"><em>%</em></div></label>
    <label class="field"><span>Projected requests</span>
     <div class="in"><input id="rv-proj" type="text" inputmode="numeric" autocomplete="off"><em>/ mo</em></div></label>
   </div>
   <label class="field"><span>Average spend per guest</span>
    <div class="in"><em>Rp</em><input id="rv-spend" type="text" inputmode="numeric" autocomplete="off"></div></label>
   <p class="note" style="margin-top:0">Find direction requests in Google Business Profile → Performance. Projected requests and % lift update each other.</p>
  </div>
  <div class="out">
   <div style="font-size:12px;text-transform:uppercase;letter-spacing:.08em;opacity:.85">Estimated extra monthly revenue</div>
   <div class="big" id="rv-rev">Rp 0</div>
   <dl>
    <dt>Extra direction requests / month</dt><dd id="rv-extra">0</dd>
    <dt>Average spend per guest</dt><dd id="rv-spend-out">Rp 0</dd>
    <dt>Estimated extra revenue / year</dt><dd id="rv-year">Rp 0</dd>
   </dl>
   <p>Assumes each extra direction request becomes one paying guest. Treat it as an upper estimate.</p>
  </div>
 </div>
</section>

<section id="appendix">
 <h2>Appendix</h2>
 <details><summary>All recurring competitors across the grid</summary><div class="tablewrap"><table id="comp"></table></div></details>
 <details><summary>Pin-by-pin results</summary><div class="tablewrap"><table id="pins"></table></div></details>
 <p class="note">Rank = position in the Google Maps results list (top 20 organic listings from Google Maps tbm=map) for the search with the map pinned at each coordinate.</p>
</section>
<footer>Generated by Local Grid Tracker</footer>
</div>
<script>
const D = __DATA__;
const s = D.scan, m = D.metrics, prm = s.params, V = D.venue || {}, VP = V.profile || {}, PR = D.profile || {};
const COMPS = D.competitors || [];
const $ = id => document.getElementById(id);
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const has = v => v !== null && v !== undefined && v !== "" && !Number.isNaN(v);
const DASH = "—";
const int = v => has(v) ? Math.round(Number(v)).toLocaleString("en-US") : DASH;
const fix1 = v => has(v) ? Number(v).toFixed(1) : DASH;
const clamp01 = x => Math.max(0, Math.min(1, x));
const groupDigits = n => String(Math.abs(Math.round(n))).replace(/\B(?=(\d{3})+(?!\d))/g, ".");
const rp = n => (n < 0 ? "−" : "") + "Rp " + groupDigits(n || 0);
const median = arr => {
  const b = arr.filter(has).map(Number).sort((x, y) => x - y);
  if (!b.length) return null;
  const h = b.length >> 1;
  return b.length % 2 ? b[h] : (b[h - 1] + b[h]) / 2;
};
const rankColor = r => r == null ? "var(--r4)" : r <= 3 ? "var(--r1)" : r <= 10 ? "var(--r2)" : r <= 20 ? "var(--r3)" : "var(--r4)";
const color = p => p.status !== "done" ? "#64748b" : p.rank == null ? "#dc2626" : p.rank <= 3 ? "#16a34a" : p.rank <= 10 ? "#f59e0b" : "#ea580c";
const label = p => p.status !== "done" ? "–" : p.rank == null ? "20+" : p.rank;

// ---------- Debug banner ----------
const DEBUG = /[?&#]debug=1/.test(location.search + location.hash);
const DBG = (() => {
  const el = $("debug-banner"), seen = [];
  const render = () => {
    el.className = "show" + (seen.some(x => x.err) ? "" : " info");
    el.innerHTML = "<b>Report diagnostics</b>" + seen.map(x => `<div>${esc(x.msg)}</div>`).join("");
  };
  const api = {
    push(msg, err = true) {
      if (seen.length >= 8 || seen.some(x => x.msg === msg)) return;
      seen.push({msg, err}); render();
    },
    info(msg) { if (DEBUG) api.push(msg, false); },
  };
  window.__dbg = m => api.push(m);
  (window.__dbgQ || []).forEach(m => api.push(m));
  return api;
})();

// ---------- Header ----------
const g = prm.grid_size, half = (g - 1) / 2, DONE_PINS = s.points.filter(p => p.status === "done");
function fmtDate(iso) {
  const d = new Date(iso);
  if (isNaN(d)) return esc(String(iso || "").slice(0, 16).replace("T", " "));
  const day = d.toLocaleDateString("en-GB", {day: "numeric", month: "short", year: "numeric", timeZone: "UTC"});
  return `${esc(day)}<small>${esc(String(iso).slice(11, 16))} UTC · scan ${esc(s.status)}</small>`;
}
(() => {
  const listed = V.listing_name && V.listing_name !== prm.business ? `<small>Listed as ${esc(V.listing_name)}</small>` : "";
  const cat = V.category ? `<small>${esc(V.category)}</small>` : "";
  $("venue-title").textContent = prm.business;
  $("m-venue").innerHTML = esc(prm.business) + listed + cat;
  $("m-kw").innerHTML = esc(prm.keyword) + (prm.query_sent && prm.query_sent !== prm.keyword ? `<small>searched as “${esc(prm.query_sent)}”</small>` : "");
  const cp = prm.center_place, bp = prm.business_place;
  const atVenue = bp && bp.lat === prm.lat && bp.lng === prm.lng;
  const where = cp ? (cp.name || cp.address) : atVenue ? (bp.address || "Venue location") : "Custom center";
  $("m-loc").innerHTML = esc(where || "Custom center") + `<small>${Number(prm.lat).toFixed(5)}, ${Number(prm.lng).toFixed(5)}</small>`;
  $("m-grid").innerHTML = `${g}×${g} · ${g * g} pins<small>${esc(prm.spacing_km)} km spacing · ${((g - 1) * prm.spacing_km).toFixed(1)} km across</small>`;
  $("m-date").innerHTML = fmtDate(s.created_at);
})();

// ---------- 1. Competitive overlook ----------
$("arp").textContent = m.arp ?? DASH;
$("atrp").textContent = m.atrp ?? DASH;
$("solv").textContent = m.solv != null ? m.solv + "%" : DASH;
$("found").textContent = `${m.pins_found}/${m.pins_done}`;
const N_DONE = m.pins_done || 0;
// Same basis as ATRP for every venue: pins where it isn't in the top 20 count as 21.
const gridRank = c => N_DONE ? (c.avg_rank * c.appearances + 21 * Math.max(0, N_DONE - c.appearances)) / N_DONE : null;
const BENCH = COMPS.slice(0, 5);
(() => {
  const myTop3 = DONE_PINS.filter(p => p.rank != null && p.rank <= 3).length;
  const rows = [{name: V.listing_name || prm.business, rating: V.rating, reviews: V.reviews_count, prof: VP,
                 grid: m.atrp, top3: myTop3, me: true}]
    .concat(BENCH.map(c => ({name: c.name, cat: c.category, rating: c.rating, reviews: c.reviews_count,
                              prof: c.profile || {}, grid: gridRank(c), top3: c.top3})));
  const cell = (v, fmt) => has(v) ? fmt(v) : `<span style="color:var(--muted)">${DASH}</span>`;
  // Labels are formatted server-side ("12 (last 30d)", "85%", or "not captured").
  const labelCell = (v, text) => has(v) ? esc(text) : `<span style="color:var(--muted);font-size:12px">${esc(text || "not captured")}</span>`;
  $("overlook-table").innerHTML =
    "<tr><th>Venue</th><th class='n'>Google rating</th><th class='n'>Total reviews</th><th class='n'>Review velocity</th>" +
    "<th class='n'>Owner reply rate</th><th class='n'>Avg grid rank</th><th class='n'>Top-3 pins</th></tr>" +
    rows.map(r => `<tr class="${r.me ? "me" : ""}"><td>${esc(r.name)}${r.me ? '<span class="tag">You</span>' : ""}${r.cat ? `<small style="display:block;color:var(--muted);font-weight:400">${esc(r.cat)}</small>` : ""}</td>` +
      `<td class="n">${cell(r.rating, v => fix1(v) + " ★")}</td><td class="n">${cell(r.reviews, int)}</td>` +
      `<td class="n">${labelCell(r.prof.reviews_last_30_days, r.prof.velocity_label)}</td>` +
      `<td class="n">${labelCell(r.prof.owner_reply_rate_pct, r.prof.reply_label)}</td>` +
      `<td class="n"><span class="rk" style="color:${rankColor(r.grid)}">${cell(r.grid, v => Number(v).toFixed(1))}</span></td>` +
      `<td class="n">${r.top3}/${N_DONE}</td></tr>`).join("");
  const uncaptured = rows.some(r => !has(r.prof.reviews_last_30_days) || !has(r.prof.owner_reply_rate_pct));
  $("overlook-note").textContent = "Avg grid rank counts pins where a venue isn't in the top 20 as 21 (lower is better), so every venue is measured the same way." +
    (V.rating == null ? " The target venue didn't appear in any scanned result list, so its rating and reviews aren't shown." : "") +
    " Review velocity counts reviews posted in the last 30 days; reply rate is the share of recently sampled reviews with an owner response." +
    (uncaptured ? " “not captured” means no review data was available for that venue; those metrics are left out of the score." : "");
})();

// ---------- 2. Map ----------
const SECT = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];
const SECT_NAME = {C: "Center", N: "North", NE: "North-east", E: "East", SE: "South-east", S: "South", SW: "South-west", W: "West", NW: "North-west"};
function geo(p) {
  const dn = half - p.row, de = p.col - half;  // grid steps north / east of center
  const km = Math.hypot(dn, de) * prm.spacing_km;
  const sector = dn === 0 && de === 0 ? "C" : SECT[Math.round(((Math.atan2(de, dn) * 180 / Math.PI) + 360) % 360 / 45) % 8];
  return {km, sector, ring: Math.max(Math.abs(dn), Math.abs(de))};
}
function where(p) {
  const q = geo(p);
  return q.sector === "C" ? "Grid center" : `${q.km.toFixed(1)} km ${SECT_NAME[q.sector].toLowerCase()} of center`;
}
function resultsTable(p, n) {
  const res = (p.results || []).slice(0, n);
  if (!res.length) return `<p>${esc(p.error || "No results at this pin.")}</p>`;
  return "<div class='tablewrap'><table><tr><th>#</th><th>Venue</th><th class='n'>Rating</th><th class='n'>Reviews</th></tr>" +
    res.map(r => `<tr class="${p.rank != null && r.rank === p.rank ? "me" : ""}"><td>${r.rank}</td><td>${esc(r.name)}${p.rank != null && r.rank === p.rank ? '<span class="tag">You</span>' : ""}</td>` +
      `<td class="n">${has(r.rating) ? fix1(r.rating) + " ★" : DASH}</td><td class="n">${int(r.reviews_count)}</td></tr>`).join("") + "</table></div>";
}
function inspect(p) {
  const rk = label(p);
  $("inspector").innerHTML = `<div class="hd"><b>Pin ${p.index + 1} · ${esc(where(p))}</b>` +
    `<span>Your rank: <b class="rk" style="color:${color(p)}">${esc(rk)}</b></span></div>` + resultsTable(p, 10);
}

// Basemap. tile.openstreetmap.org answers "403 Access blocked" when no valid Referer is
// sent (e.g. reports opened from file://), and CARTO's keyless basemaps (Voyager/Positron)
// now return an "API KEY REQUIRED" placeholder for every tile. Both providers below serve
// keyless tiles with or without a Referer. The first entry is the default; if it never
// loads a tile, the map switches once to FALLBACK. Tile errors go to the console and,
// when a provider fails outright, to #debug-banner: pins, popups and tables don't depend
// on the basemap.
const BASEMAPS = {
  "Streets (Esri)": ["https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}",
    {maxNativeZoom: 18, attribution: 'Tiles &copy; Esri &mdash; Source: Esri, HERE, Garmin, USGS, &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors, and the GIS User Community'}],
  "Light gray (Esri)": ["https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}",
    {maxNativeZoom: 16, attribution: 'Tiles &copy; Esri &mdash; Esri, HERE, Garmin, &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'}],
  "OSM Humanitarian": ["https://{s}.tile.openstreetmap.fr/hot/{z}/{x}/{y}.png",
    {maxNativeZoom: 19, subdomains: "abc", attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors, style &copy; <a href="https://www.hotosm.org/">HOT</a>, hosted by <a href="https://openstreetmap.fr/">OSM France</a>'}],
};
const FALLBACK = "OSM Humanitarian";

function addBasemap(map){
  const layers = {};
  for (const [name, [url, opts]] of Object.entries(BASEMAPS))
    layers[name] = L.tileLayer(url, {maxZoom: 20, referrerPolicy: "strict-origin-when-cross-origin", ...opts});
  const primary = Object.keys(layers)[0];
  let fellBack = false;
  Object.entries(layers).forEach(([name, layer]) => {
    let loads = 0, errors = 0;
    layer.on("tileload", () => { if (++loads === 1) DBG.info(`Basemap “${name}” loading tiles OK`); });
    layer.on("tileerror", e => {
      errors++;
      const c = e.coords ? `z${e.coords.z}/${e.coords.x}/${e.coords.y}` : "";
      if (errors <= 3) console.warn(`[basemap] ${name} tile failed ${c}`, e.tile && e.tile.src);
      else if (errors === 4) console.warn(`[basemap] ${name}: further tile errors suppressed`);
      if (loads === 0 && errors === 6 && map.hasLayer(layer))
        DBG.push(`Map tiles from “${name}” aren't loading (offline, blocked network or content blocker).` +
                 (!fellBack && name === primary ? ` Switching to ${FALLBACK}.` : " Pins and tables still work."));
      // Default layer never loaded a single tile (blocked / offline): switch once.
      if (!fellBack && name === primary && loads === 0 && errors >= 6 && map.hasLayer(layer)) {
        fellBack = true;
        map.removeLayer(layer);
        layers[FALLBACK].addTo(map);
        console.warn(`[basemap] ${primary} unavailable, switched to ${FALLBACK}`);
      }
    });
  });
  layers[primary].addTo(map);
  L.control.layers(layers, null, {position: "topleft"}).addTo(map);
  return layers;
}
// iOS Safari can lay the page out after Leaflet measured #map, leaving a 0-height or
// unscaled map. Re-measure now, on window load, after 300 ms, on rotation and when the
// page comes back from the back/forward cache. `refit` re-frames the pins if the size
// changed (the first fitBounds was computed for the wrong size).
function keepMapSized(map, refit){
  const fix = () => {
    const before = map.getSize();
    map.invalidateSize({pan: false});
    if (refit && !before.equals(map.getSize())) refit();
  };
  fix();
  window.addEventListener("load", fix, {once: true});
  setTimeout(() => { fix(); const sz = map.getSize(); DBG.info(`Map size after 300 ms: ${sz.x}×${sz.y}px`); }, 300);
  window.addEventListener("orientationchange", () => setTimeout(fix, 300));
  window.addEventListener("pageshow", e => { if (e.persisted) fix(); });
}
function mapUnavailable(el, why){
  el.innerHTML = `<div style="padding:24px;text-align:center;color:#64748b;font:14px -apple-system,sans-serif">Map couldn't load (${esc(why)}). The tables in this report have every rank.</div>`;
  console.warn("[map]", why);
  DBG.push("Map: " + why);
}
(() => {
  const el = document.getElementById("map");
  if (!window.L) return mapUnavailable(el, "Leaflet didn't load: offline or CDN blocked");
  DBG.info(`Leaflet ${L.version} loaded · ${navigator.userAgent}`);
  try {
    const map = L.map(el);
    addBasemap(map);
    const b = [];
    s.points.forEach(p => {
      b.push([p.lat, p.lng]);
      const icon = L.divIcon({className: "", html: `<div class="pin" style="background:${color(p)}">${label(p)}</div>`, iconSize: [30,30], iconAnchor: [15,15]});
      const top = (p.results || []).slice(0, 5).map(r => {
        const me = p.rank != null && r.rank === p.rank;
        return `${me ? "<b>" : ""}${r.rank}. ${esc(r.name)}${has(r.rating) ? ` · ${fix1(r.rating)}★` : ""}${me ? "</b>" : ""}`;
      }).join("<br>");
      L.marker([p.lat, p.lng], {icon}).addTo(map)
        .bindPopup(`<b>Pin ${p.index+1} · your rank ${label(p)}</b><br><small>${esc(where(p))}</small><br>${top || esc(p.error || "")}`)
        .on("click", () => inspect(p));
    });
    const fit = () => map.fitBounds(b, {padding: [30, 30]});
    fit();
    keepMapSized(map, fit);
  } catch (e) { mapUnavailable(el, e.message); }
})();

// ---------- 3. Score + checklist ----------
const benchReviews = median(BENCH.map(c => c.reviews_count));
const benchVelocity = median(BENCH.map(c => (c.profile || {}).reviews_last_30_days));
const benchPhotos = median(BENCH.map(c => (c.profile || {}).photos));
const domCat = (() => {
  const n = {};
  BENCH.forEach(c => { if (c.category) n[c.category] = (n[c.category] || 0) + 1; });
  return Object.keys(n).sort((a, b) => n[b] - n[a])[0] || null;
})();
function profileSignal() {
  const parts = [];
  if (V.category) parts.push(!domCat || V.category === domCat || (V.categories || []).includes(domCat) ? 1 : 0.4);
  if (has(VP.photos)) parts.push(clamp01(VP.photos / (benchPhotos || 50)));
  return parts.length ? parts.reduce((a, b) => a + b, 0) / parts.length : null;
}
const BASE = {
  vis: m.solv != null ? m.solv / 100 : null,
  reach: m.top10_pct != null ? m.top10_pct / 100 : null,
  reviews: has(V.reviews_count) && benchReviews != null ? (benchReviews > 0 ? clamp01(V.reviews_count / benchReviews) : 1) : null,
  rating: has(V.rating) ? clamp01((V.rating - 3.5) / 1.3) : null,
  // Uncaptured (null) metrics are excluded from the score, never counted as 0.
  velocity: has(VP.reviews_last_30_days) ? clamp01(VP.reviews_last_30_days / (benchVelocity || 10)) : null,
  reply: has(VP.owner_reply_rate_pct) ? clamp01(VP.owner_reply_rate_pct / 100) : null,
  profile: profileSignal(),
};
const COMPONENTS = [
  {k: "vis", w: 35, label: "Top-3 map pack coverage", sub: () => `${m.solv ?? 0}% of pins (SoLV)`},
  {k: "reach", w: 10, label: "Top-10 reach", sub: () => `${m.top10_pct ?? 0}% of pins`},
  {k: "reviews", w: 20, label: "Review volume", sub: () => `${int(V.reviews_count)} vs competitor median ${int(benchReviews)}`},
  {k: "rating", w: 10, label: "Google rating", sub: () => has(V.rating) ? `${fix1(V.rating)} ★` : "not found in results"},
  {k: "velocity", w: 10, label: "Review velocity", sub: () => has(VP.reviews_last_30_days) ? `${VP.velocity_label}${has(benchVelocity) ? ` vs competitor median ${int(benchVelocity)}` : ""}` : "not captured"},
  {k: "reply", w: 10, label: "Owner reply rate", sub: () => has(VP.owner_reply_rate_pct) ? VP.reply_label : "not captured"},
  {k: "profile", w: 5, label: "Category & photo signals", sub: () => V.category ? `${V.category}${domCat && domCat !== V.category ? ` (leaders: ${domCat})` : ""}` : "not captured"},
];
// Missing signals are left out and the remaining weights rescaled to 100, so a scan
// without review/reply data still gets a fair score from what was measured.
function scoreOf(v) {
  let num = 0, den = 0;
  COMPONENTS.forEach(c => { if (v[c.k] != null) { num += c.w * v[c.k]; den += c.w; } });
  return den ? Math.round(100 * num / den) : 0;
}
const FIXES = [
  {id: "reviews", label: "Consistent review generation",
   desc: "Ask every guest for a review (table QR cards, post-visit WhatsApp or email) until volume and monthly pace match the local leaders.",
   apply: v => ({...v, reviews: 1, velocity: 1, rating: v.rating == null ? null : Math.min(1, v.rating + 0.08)})},
  {id: "reply", label: "100% review reply rate",
   desc: "Reply to every review within 48 hours and mention the dish, room or experience the guest named.",
   apply: v => ({...v, reply: 1})},
  {id: "profile", label: "Owner photo & category optimization",
   desc: `Set the primary category to match what ranks${domCat ? ` (“${domCat}”)` : ""} and upload fresh owner photos every week.`,
   apply: v => ({...v, profile: 1})},
  {id: "authority", label: "Local map pack authority push",
   desc: "Build local citations and links from area guides, post Google Posts weekly and strengthen location signals on the website.",
   apply: v => ({...v, vis: v.vis == null ? null : v.vis + (1 - v.vis) * 0.4, reach: v.reach == null ? null : v.reach + (1 - v.reach) * 0.5})},
];
const BASE_SCORE = scoreOf(BASE);
const RING_C = 2 * Math.PI * 52, ring = $("ring");
ring.style.strokeDasharray = RING_C; ring.style.strokeDashoffset = RING_C;
const REDUCED = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
const statusOf = n => n >= 75 ? {t: "Strong", c: "#16a34a"} : n >= 50 ? {t: "Needs Work", c: "#d97706"} : {t: "At Risk", c: "#dc2626"};
let shown = 0, raf = 0;
function showScore(target) {
  const st = statusOf(target);
  ring.style.strokeDashoffset = RING_C * (1 - target / 100);
  ring.style.stroke = st.c;
  $("score-status").textContent = st.t;
  $("score-status").style.background = st.c;
  cancelAnimationFrame(raf);
  if (REDUCED) { shown = target; $("score-num").textContent = target; return; }
  const from = shown, t0 = performance.now();
  const step = t => {
    const k = Math.min(1, (t - t0) / 700), e = 1 - Math.pow(1 - k, 3);
    shown = Math.round(from + (target - from) * e);
    $("score-num").textContent = shown;
    if (k < 1) raf = requestAnimationFrame(step);
  };
  raf = requestAnimationFrame(step);
}
function renderBreakdown(v) {
  $("score-break").innerHTML = COMPONENTS.map(c => {
    const val = v[c.k];
    return `<li><div>${esc(c.label)}<small>${esc(c.sub())}</small></div>` +
      (val == null ? `<div></div><div class="na">not scored</div>`
                   : `<div class="bar"><i style="width:${Math.round(val * 100)}%"></i></div><div class="pts">${Math.round(val * c.w)}/${c.w}</div>`) + "</li>";
  }).join("");
}
function updateScore() {
  const on = FIXES.filter(f => $("fx-" + f.id).checked);
  const v = on.reduce((acc, f) => f.apply(acc), BASE);
  const proj = scoreOf(v);
  FIXES.forEach(f => $("fx-" + f.id).closest(".fix").classList.toggle("on", $("fx-" + f.id).checked));
  renderBreakdown(v);
  showScore(proj);
  $("score-delta").innerHTML = on.length
    ? `Current <b>${BASE_SCORE}</b> → projected <b>${proj}</b> with ${on.length} fix${on.length > 1 ? "es" : ""} <b style="color:var(--r1)">(+${proj - BASE_SCORE})</b>`
    : `Current score from this scan. Tick fixes below to preview the impact.`;
}
$("fixes").innerHTML = FIXES.map(f => {
  const gain = scoreOf(f.apply(BASE)) - BASE_SCORE;
  return `<label class="fix"><input type="checkbox" id="fx-${f.id}"><div><b>${esc(f.label)}</b><span>${esc(f.desc)}</span></div><em class="gain">${gain > 0 ? "+" + gain : "on par"}</em></label>`;
}).join("");
FIXES.forEach(f => $("fx-" + f.id).addEventListener("change", updateScore));
updateScore();

// ---------- 4. Visibility gap ----------
(() => {
  const bucket = r => r == null ? "out" : r <= 3 ? "top3" : r <= 10 ? "near" : "mid";
  const sec = {}, rings = {};
  let miss = 0, near = 0, mid = 0, out = 0;
  DONE_PINS.forEach(p => {
    const q = geo(p), b = bucket(p.rank);
    const S = sec[q.sector] = sec[q.sector] || {key: q.sector, pins: [], top3: 0, near: 0, mid: 0, out: 0};
    S.pins.push(p); S[b]++;
    const R = rings[q.ring] = rings[q.ring] || {n: 0, top3: 0};
    R.n++; if (b === "top3") R.top3++;
    if (b !== "top3") miss++;
    if (b === "near") near++; else if (b === "mid") mid++; else if (b === "out") out++;
  });
  const n = DONE_PINS.length;
  const pct = x => n ? Math.round(100 * x / n) : 0;
  $("gap-lede").textContent = n
    ? `${prm.business} misses the Google Maps top 3 at ${miss} of ${n} scanned pins (${pct(miss)}%) for “${prm.keyword}”.`
    : "No pins were scanned successfully, so there's no visibility data.";
  $("gap-kpis").innerHTML = [
    [n - miss, "Top 3 (map pack)", "var(--r1)"], [near, "Rank 4–10: close to top 3", "var(--r2)"],
    [mid, "Rank 11–20", "var(--r3)"], [out, "Not in top 20", "var(--r4)"],
  ].map(([v, t, c]) => `<div><b style="color:${c}">${v}</b><span>${t}</span></div>`).join("");

  const order = ["C"].concat(SECT).filter(k => sec[k]);
  $("gap-table").innerHTML = "<tr><th>Area</th><th class='n'>Pins</th><th class='n'>Top 3</th><th class='n'>4–10</th><th class='n'>11–20</th><th class='n'>20+</th><th class='n'>Top-3 coverage</th></tr>" +
    order.map(k => {
      const S = sec[k], cov = Math.round(100 * S.top3 / S.pins.length);
      return `<tr><td>${SECT_NAME[k]}</td><td class="n">${S.pins.length}</td><td class="n">${S.top3}</td><td class="n">${S.near}</td><td class="n">${S.mid}</td><td class="n">${S.out}</td>` +
        `<td class="n">${cov}%<span class="minibar"><i style="width:${cov}%"></i></span></td></tr>`;
    }).join("");

  const ringKeys = Object.keys(rings).map(Number).sort((a, b) => a - b);
  $("gap-rings").textContent = ringKeys.length > 1 ? "Top-3 coverage by distance from center: " + ringKeys.map(r =>
    `${r === 0 ? "center" : `${(r * prm.spacing_km).toFixed(1)} km`} ${Math.round(100 * rings[r].top3 / rings[r].n)}%`).join(" · ") + "." : "";

  // Biggest opportunity: the area with the most pins one push away from the map pack (4–10),
  // then 11–20, then not ranking at all.
  const opp = $("gap-opp");
  if (!n) { opp.style.display = "none"; return; }
  if (!miss) { opp.innerHTML = "<b>Biggest opportunity</b>The venue is in the top 3 at every pin. Protect it with steady review growth and replies."; return; }
  const areas = Object.values(sec);
  const pick = key => areas.filter(a => a[key] > 0).sort((a, b) => b[key] - a[key] || a.top3 - b.top3)[0];
  const tier = pick("near") ? "near" : pick("mid") ? "mid" : "out";
  const A = pick(tier);
  const holders = {};
  A.pins.filter(p => bucket(p.rank) === tier).forEach(p => (p.results || []).forEach(r => {
    if (r.rank <= 3 && !(p.rank != null && r.rank === p.rank)) holders[r.name] = (holders[r.name] || 0) + 1;
  }));
  const top = Object.entries(holders).sort((a, b) => b[1] - a[1])[0];
  const area = A.key === "C" ? "Around the grid center" : `${SECT_NAME[A.key]} of center`;
  const what = tier === "near" ? `the venue ranks 4–10 at ${A.near} pin${A.near > 1 ? "s" : ""}, one or two places outside the map pack`
            : tier === "mid" ? `the venue ranks 11–20 at ${A.mid} pin${A.mid > 1 ? "s" : ""}, on the second page of map results`
            : `the venue isn't in the top 20 at ${A.out} pin${A.out > 1 ? "s" : ""}`;
  opp.innerHTML = `<b>Biggest opportunity</b>${esc(area)}: ${esc(what)}.` +
    (top ? ` <b>${esc(top[0])}</b> holds a top-3 spot at ${top[1]} of them, so that's the listing to beat.` : "");
})();

// ---------- 4b. Direction-request revenue estimator ----------
(() => {
  const cur = $("rv-cur"), lift = $("rv-lift"), proj = $("rv-proj"), spend = $("rv-spend");
  const digits = el => Number(String(el.value).replace(/[^\d]/g, "")) || 0;
  const dec = el => Number(String(el.value).replace(",", ".").replace(/[^\d.]/g, "")) || 0;
  const setGrouped = (el, n) => { el.value = n ? groupDigits(n) : ""; };
  setGrouped(cur, PR.direction_requests ?? 300);
  lift.value = PR.lift_pct ?? 20;
  setGrouped(spend, PR.avg_spend_idr ?? 150000);
  const calc = () => {
    const c = digits(cur), p = digits(proj), sp = digits(spend);
    const extra = Math.max(0, p - c);
    $("rv-extra").textContent = "+" + groupDigits(extra);
    $("rv-spend-out").textContent = rp(sp);
    $("rv-rev").textContent = rp(extra * sp);
    $("rv-year").textContent = rp(extra * sp * 12);
  };
  const fromLift = () => { setGrouped(proj, Math.round(digits(cur) * (1 + dec(lift) / 100))); calc(); };
  const fromProj = () => { const c = digits(cur); lift.value = c ? Math.round((digits(proj) / c - 1) * 1000) / 10 : 0; calc(); };
  cur.addEventListener("input", fromLift);
  lift.addEventListener("input", fromLift);
  proj.addEventListener("input", fromProj);
  spend.addEventListener("input", calc);
  [cur, proj, spend].forEach(el => el.addEventListener("blur", () => setGrouped(el, digits(el))));
  fromLift();
})();

// ---------- Appendix ----------
$("comp").innerHTML = "<tr><th>#</th><th>Business</th><th>Category</th><th class='n'>Top-3 pins</th><th class='n'>Pins seen</th><th class='n'>Avg rank when seen</th><th class='n'>Rating</th><th class='n'>Reviews</th></tr>" +
  COMPS.map((c, i) => `<tr><td>${i + 1}</td><td>${esc(c.name)}</td><td>${esc(c.category || "")}</td><td class="n">${c.top3}</td><td class="n">${c.appearances}</td><td class="n">${c.avg_rank}</td><td class="n">${has(c.rating) ? fix1(c.rating) : ""}</td><td class="n">${has(c.reviews_count) ? int(c.reviews_count) : ""}</td></tr>`).join("");
$("pins").innerHTML = "<tr><th>Pin</th><th>Location</th><th>Rank</th><th>Top 3 competitors</th></tr>" +
  s.points.map(p => `<tr><td>${p.index + 1}</td><td>${esc(where(p))}<small style="display:block;color:var(--muted)">${p.lat.toFixed(5)}, ${p.lng.toFixed(5)}</small></td><td><b style="color:${color(p)}">${label(p)}</b></td><td>${(p.competitors || []).map(c => esc(c.name)).join(" · ") || esc(p.error || "")}</td></tr>`).join("");
</script></body></html>"""


NOT_CAPTURED = "not captured"


def _venue_profile(scraped: Optional[Dict], manual: Optional[Dict]) -> Dict[str, Any]:
    """Review velocity / reply rate / photos for one venue, with display labels.

    `scraped` is a scan["review_metrics"] entry (app.scraper.compute_review_metrics);
    `manual` is a profile["venues"] entry. Manual values win. Missing metrics stay None
    and are labelled "not captured" so the score leaves them out instead of scoring 0.
    """
    scraped, manual = scraped or {}, manual or {}
    recent = scraped.get("reviews_last_30_days")
    capped = bool(scraped.get("reviews_last_30_days_capped"))
    reply = scraped.get("owner_reply_rate_pct")
    if manual.get("recent_reviews") is not None:
        recent, capped = int(manual["recent_reviews"]), False
    if manual.get("reply_rate") is not None:
        rate = float(manual["reply_rate"])
        reply = round(rate * 100, 1) if rate <= 1 else rate   # accept 0.85 or 85
    out: Dict[str, Any] = {
        "reviews_last_30_days": recent,
        "owner_reply_rate_pct": reply,
        "velocity_label": NOT_CAPTURED if recent is None
        else f"{recent}{'+' if capped else ''} (last 30d)",
        "reply_label": NOT_CAPTURED if reply is None else f"{reply:.0f}%",
    }
    if manual.get("photos") is not None:
        out["photos"] = float(manual["photos"])
    return out


def render_html_report(scan: Dict, metrics: Dict, competitors: List[Dict],
                       profile: Optional[Dict] = None) -> str:
    """Self-contained client report.

    Review velocity and owner reply rate come from scan["review_metrics"] (filled when
    FETCH_REVIEWS=1, via Serper when SERPER_API_KEY is set) and can be supplied or overridden with the optional `profile`::

        {"venues": {"Venue Name": {"recent_reviews": 14, "reply_rate": 0.9, "photos": 120}},
         "direction_requests": 420, "avg_spend_idr": 185000, "lift_pct": 25}

    `recent_reviews` is reviews in the last 30 days; `reply_rate` is 0-1 or 0-100.
    Venue names are matched loosely (case, accents, punctuation), and the target can also
    be keyed by the scanned business name. Anything missing shows as "not captured" and
    is left out of the score.
    """
    profile = profile or {}
    prm = scan["params"]
    target = prm.get("target") or prm["business"]
    by_name = {norm(k): v for k, v in (profile.get("venues") or {}).items()}
    scraped = scan.get("review_metrics") or {}

    listing = target_listing(scan["points"], target)
    venue = dict(listing)
    venue["listing_name"] = listing.get("name")
    def lookup(*rows: Optional[Dict]) -> Optional[Dict]:
        for row in rows:
            for key in review_keys(row or {}):
                if key in scraped:
                    return scraped[key]
        return None

    venue["profile"] = _venue_profile(lookup(listing, prm.get("business_place"),
                                             {"name": prm["business"]}),
                                      by_name.get(norm(listing.get("name")))
                                      or by_name.get(norm(prm["business"])))
    comps = [dict(c, profile=_venue_profile(lookup(c),
                                            by_name.get(norm(c.get("name")))))
             for c in competitors]
    report_profile = {k: profile[k] for k in ("direction_requests", "avg_spend_idr", "lift_pct")
                      if profile.get(k) is not None}

    payload = json.dumps({"scan": scan, "metrics": metrics, "competitors": comps,
                          "venue": venue, "profile": report_profile}, ensure_ascii=False)
    # Prevent </script> breakout from scraped strings.
    payload = payload.replace("</", "<\\/").replace("<!--", "<\\!--")
    title = html.escape(f'Local SEO geo-grid audit: {prm["business"]} / {prm["keyword"]}')
    return _REPORT_TEMPLATE.replace("__TITLE__", title).replace("__DATA__", payload)



# ------------------------------------------------------------------ persistent exports
# Every finished scan's report is saved to REPORTS_DIR and served by the web app at
# /reports/<file>.html, so a client opens a link instead of downloading a file (iPhone).
log = logging.getLogger("report")
# <project>/reports: ./reports locally, /app/reports inside Docker (WORKDIR /app).
DEFAULT_REPORTS_DIR = Path(__file__).resolve().parent.parent / "reports"
DEFAULT_PUBLIC_BASE_URL = "https://check.ryugastudio.com"
REPORT_MAX_AGE_DAYS = 30


def reports_dir() -> Path:
    """REPORTS_DIR (created if missing). Falls back to <project>/reports with a warning when
    the configured folder can't be created, e.g. REPORTS_DIR=/app/reports from a .env meant
    for Docker, on a laptop."""
    configured = os.getenv("REPORTS_DIR", "").strip()
    path = Path(configured).expanduser() if configured else DEFAULT_REPORTS_DIR
    try:
        os.makedirs(path, exist_ok=True)
        return path
    except OSError as e:
        log.warning("REPORTS_DIR %s is not usable (%s); using %s", path, e, DEFAULT_REPORTS_DIR)
        os.makedirs(DEFAULT_REPORTS_DIR, exist_ok=True)
        return DEFAULT_REPORTS_DIR


def public_base_url() -> str:
    return (os.getenv("PUBLIC_BASE_URL", "").strip() or DEFAULT_PUBLIC_BASE_URL).rstrip("/")


def report_url(filename: str) -> str:
    return f"{public_base_url()}/reports/{filename}"


def venue_slug(name: Optional[str], max_len: int = 48) -> str:
    """ASCII, lowercase, hyphenated: "Warung Bu Mi & Café" -> "warung-bu-mi-cafe"."""
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:max_len].strip("-")
    return slug or "report"


def save_html_report(html_text: str, venue: Optional[str]) -> Dict[str, str]:
    """Write a report as REPORTS_DIR/<venue-slug>_<10 hex>.html and return
    {"filename", "path", "url"}. The random suffix (40 bits) keeps URLs non-guessable;
    /reports has no directory listing."""
    folder = reports_dir()
    filename = f"{venue_slug(venue)}_{uuid.uuid4().hex[:10]}.html"
    path = folder / filename
    tmp = folder / f".{filename}.tmp"
    tmp.write_text(html_text, encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)   # atomic: the URL never serves a half-written file
    return {"filename": filename, "path": str(path), "url": report_url(filename)}


def cleanup_old_reports(max_age_days: int = REPORT_MAX_AGE_DAYS, now: Optional[float] = None) -> int:
    """Delete *.html in REPORTS_DIR older than max_age_days. Returns how many were removed."""
    cutoff = (time.time() if now is None else now) - max_age_days * 86400
    removed = 0
    for f in reports_dir().glob("*.html"):
        try:
            if f.is_file() and f.stat().st_mtime < cutoff:
                f.unlink()
                removed += 1
        except OSError as e:
            log.warning("could not remove old report %s: %s", f.name, e)
    if removed:
        log.info("removed %d report(s) older than %d days", removed, max_age_days)
    return removed


def publish_report(scan: Dict, metrics: Dict, competitors: List[Dict]) -> Dict[str, str]:
    """Render + save one scan's report (and prune old ones). Returns save_html_report()."""
    saved = save_html_report(render_html_report(scan, metrics, competitors), scan["params"]["business"])
    try:
        cleanup_old_reports()
    except OSError as e:
        log.warning("report cleanup failed: %s", e)
    return saved
