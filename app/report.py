"""CSV export and self-contained HTML report."""
from __future__ import annotations

import csv
import html
import io
import json
from typing import Dict, List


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


_REPORT_TEMPLATE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"
  integrity="sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY=" crossorigin=""
  onerror="this.onerror=null;this.href='https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.css'">
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"
  integrity="sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=" crossorigin=""></script>
<script>window.L || document.write('<script src="https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.js" integrity="sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=" crossorigin=""><\\/script>')</script>
<style>
 body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;margin:0;color:#0f172a;background:#f8fafc;-webkit-text-size-adjust:100%}
 .wrap{max-width:1100px;margin:0 auto;padding:28px 20px}
 h1{font-size:22px;margin:0 0 4px} .sub{color:#64748b;font-size:14px;margin-bottom:20px}
 .kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:18px}
 .kpi{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:14px}
 .kpi b{display:block;font-size:26px} .kpi span{color:#64748b;font-size:12px;text-transform:uppercase;letter-spacing:.04em}
 #map{height:420px;min-height:360px;width:100%;border-radius:10px;border:1px solid #e2e8f0;margin-bottom:22px;background:#e5e7eb}
 @media (min-width:900px){#map{height:520px}}
 .tablewrap{overflow-x:auto;-webkit-overflow-scrolling:touch;margin-bottom:22px}
 .tablewrap table{margin-bottom:0}
 @media (max-width:640px){.wrap{padding:18px 12px} .kpis{grid-template-columns:repeat(2,1fr);gap:8px} .kpi{padding:10px} .kpi b{font-size:22px} th,td{padding:6px 8px}}
 .pin{width:30px;height:30px;border-radius:50%;color:#fff;font:700 12px/30px sans-serif;text-align:center;border:2px solid #fff;box-shadow:0 1px 4px rgba(0,0,0,.4)}
 table{width:100%;border-collapse:collapse;background:#fff;border:1px solid #e2e8f0;border-radius:10px;overflow:hidden;font-size:13px;margin-bottom:22px}
 th,td{padding:8px 10px;border-bottom:1px solid #f1f5f9;text-align:left} th{background:#f1f5f9;font-weight:600}
 h2{font-size:16px;margin:22px 0 10px} .legend span{display:inline-block;margin-right:14px;font-size:13px}
 .dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:5px;vertical-align:middle}
 .note{color:#64748b;font-size:12px}
</style></head><body><div class="wrap">
<h1 id="h"></h1><div class="sub" id="sub"></div>
<div class="kpis">
 <div class="kpi"><span>ARP</span><b id="arp"></b><span>Avg rank where found</span></div>
 <div class="kpi"><span>ATRP</span><b id="atrp"></b><span>Avg rank, 20+ counted as 21</span></div>
 <div class="kpi"><span>SoLV</span><b id="solv"></b><span>Pins ranking top 3</span></div>
 <div class="kpi"><span>Found</span><b id="found"></b><span>Pins ranking top 20</span></div>
</div>
<div class="legend"><span><i class="dot" style="background:#16a34a"></i>1-3</span><span><i class="dot" style="background:#f59e0b"></i>4-10</span><span><i class="dot" style="background:#ea580c"></i>11-20</span><span><i class="dot" style="background:#dc2626"></i>20+</span><span><i class="dot" style="background:#64748b"></i>error / not scanned</span></div>
<div id="map"></div>
<h2>Top competitors across the grid</h2><div class="tablewrap"><table id="comp"></table></div>
<h2>Pin details</h2><div class="tablewrap"><table id="pins"></table></div>
<p class="note">Rank = position in the Google Maps results list (top 20 organic listings from Google Maps tbm=map) for the search with the map pinned at each coordinate. Generated by Local Grid Tracker.</p>
</div>
<script>
const DATA = __DATA__;
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const color = p => p.status !== "done" ? "#64748b" : p.rank == null ? "#dc2626" : p.rank <= 3 ? "#16a34a" : p.rank <= 10 ? "#f59e0b" : "#ea580c";
const label = p => p.status !== "done" ? "–" : p.rank == null ? "20+" : p.rank;
const s = DATA.scan, m = DATA.metrics, prm = s.params;
document.getElementById("h").textContent = prm.business + " — \\u201c" + prm.keyword + "\\u201d";
document.getElementById("sub").textContent = `${prm.grid_size}×${prm.grid_size} grid · ${prm.spacing_km} km spacing · zoom ${prm.zoom} · center ${prm.lat}, ${prm.lng} · scanned ${s.created_at.slice(0,16).replace("T"," ")} UTC · ${s.status}`;
document.getElementById("arp").textContent = m.arp ?? "–";
document.getElementById("atrp").textContent = m.atrp ?? "–";
document.getElementById("solv").textContent = m.solv != null ? m.solv + "%" : "–";
document.getElementById("found").textContent = `${m.pins_found}/${m.pins_done}`;
// Basemap. tile.openstreetmap.org answers "403 Access blocked" when no valid Referer is
// sent (e.g. reports opened from file://), and CARTO's keyless basemaps (Voyager/Positron)
// now return an "API KEY REQUIRED" placeholder for every tile. Both providers below serve
// keyless tiles with or without a Referer. The first entry is the default; if it never
// loads a tile, the map switches once to FALLBACK. Tile errors are only logged: pins,
// popups and tables don't depend on the basemap.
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
    layer.on("tileload", () => { loads++; });
    layer.on("tileerror", e => {
      errors++;
      const c = e.coords ? `z${e.coords.z}/${e.coords.x}/${e.coords.y}` : "";
      if (errors <= 3) console.warn(`[basemap] ${name} tile failed ${c}`, e.tile && e.tile.src);
      else if (errors === 4) console.warn(`[basemap] ${name}: further tile errors suppressed`);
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
  setTimeout(fix, 300);
  window.addEventListener("orientationchange", () => setTimeout(fix, 300));
  window.addEventListener("pageshow", e => { if (e.persisted) fix(); });
}
function mapUnavailable(el, why){
  el.innerHTML = `<div style="padding:24px;text-align:center;color:#64748b;font:14px -apple-system,sans-serif">Map couldn't load (${why}). The tables below have every rank.</div>`;
  console.warn("[map]", why);
}
document.getElementById("comp").innerHTML = "<tr><th>#</th><th>Business</th><th>Top-3 pins</th><th>Pins seen</th><th>Avg rank</th><th>Rating</th><th>Reviews</th></tr>" +
  DATA.competitors.map((c,i) => `<tr><td>${i+1}</td><td>${esc(c.name)}</td><td>${c.top3}</td><td>${c.appearances}</td><td>${c.avg_rank}</td><td>${c.rating ?? ""}</td><td>${c.reviews_count ?? ""}</td></tr>`).join("");
document.getElementById("pins").innerHTML = "<tr><th>Pin</th><th>Lat, Lng</th><th>Rank</th><th>Top 3 competitors</th></tr>" +
  s.points.map(p => `<tr><td>${p.index+1}</td><td>${p.lat.toFixed(5)}, ${p.lng.toFixed(5)}</td><td><b style="color:${color(p)}">${label(p)}</b></td><td>${(p.competitors||[]).map(c => esc(c.name)).join(" · ") || esc(p.error || "")}</td></tr>`).join("");

(() => {
  const el = document.getElementById("map");
  if (!window.L) return mapUnavailable(el, "Leaflet didn't load: offline or CDN blocked");
  try {
    const map = L.map(el);
    addBasemap(map);
    const b = [];
    s.points.forEach(p => {
      b.push([p.lat, p.lng]);
      const icon = L.divIcon({className: "", html: `<div class="pin" style="background:${color(p)}">${label(p)}</div>`, iconSize: [30,30], iconAnchor: [15,15]});
      const top = (p.results || []).slice(0, 10).map(r => `${r.rank}. ${esc(r.name)}`).join("<br>");
      L.marker([p.lat, p.lng], {icon}).addTo(map).bindPopup(`<b>Pin ${p.index+1} · rank ${label(p)}</b><br>${top || esc(p.error || "")}`);
    });
    const fit = () => map.fitBounds(b, {padding: [30, 30]});
    fit();
    keepMapSized(map, fit);
  } catch (e) { mapUnavailable(el, e.message); }
})();
</script></body></html>"""


def render_html_report(scan: Dict, metrics: Dict, competitors: List[Dict]) -> str:
    payload = json.dumps({"scan": scan, "metrics": metrics, "competitors": competitors},
                         ensure_ascii=False)
    # Prevent </script> breakout from scraped strings.
    payload = payload.replace("</", "<\\/").replace("<!--", "<\\!--")
    title = html.escape(f'Geo-grid report: {scan["params"]["business"]} / {scan["params"]["keyword"]}')
    return _REPORT_TEMPLATE.replace("__TITLE__", title).replace("__DATA__", payload)
