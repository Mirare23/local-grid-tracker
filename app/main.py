"""Local SEO geo-grid rank tracker — FastAPI backend.

Run:  uvicorn app.main:app --port 8000
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
import os
import re
from pathlib import Path
from typing import Any, Dict, Optional, Set

from dotenv import load_dotenv

# Load .env before importing the app modules (like bot.py), so `uvicorn app.main:app` run
# outside Docker gets FETCH_REVIEWS, SERPER_API_KEY, PROXY_URL, ... too. Real environment
# variables (docker-compose env_file) take precedence.
load_dotenv(Path(__file__).resolve().parent.parent / ".env")
# uvicorn only configures its own loggers; without this, scan / review INFO lines vanish.
if not logging.getLogger().handlers:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import AliasChoices, BaseModel, Field, field_validator
from typing_extensions import Literal

from . import auth
from .engine import (maybe_collect_review_metrics, new_scan_doc, now_iso, pin_error_fields,
                     pin_result_fields, scan_target)
from .grid import ALLOWED_SIZES, generate_grid, spacing_from_radius
from .ranking import aggregate_competitors, compute_metrics
from .report import (cleanup_old_reports, publish_report, render_csv, render_html_report,
                     reports_dir)
from .scraper import (BlockedError, GoogleMapsScraper, LinkResolveError, ScraperError,
                      resolve_gmaps_link, resolve_scan_inputs)
from .store import ScanStore

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_GL = os.getenv("GOOGLE_GL", "id").lower()
DEFAULT_HL = os.getenv("GOOGLE_HL", "en").lower()

log = logging.getLogger("main")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        cleanup_old_reports()
    except OSError as e:
        log.warning("report cleanup failed: %s", e)
    yield


# /docs, /redoc and /openapi.json exist only with ENV=dev.
app = FastAPI(title="Local Grid Tracker", lifespan=lifespan, **auth.docs_kwargs())
# Login required everywhere except /login, /logout, /health and /reports/... (app/auth.py).
auth.install(app)
store = ScanStore(BASE_DIR / "data" / "scans")
# Saved client reports: https://<PUBLIC_BASE_URL>/reports/<venue>_<random>.html
# StaticFiles serves files only (no directory listing). Created before mounting.
REPORTS_DIR = reports_dir()
app.mount("/reports", StaticFiles(directory=REPORTS_DIR), name="reports")
_cancelled: Set[str] = set()
_tasks: Set[asyncio.Task] = set()   # keep references so tasks aren't garbage-collected


# ------------------------------------------------------------------ models
class GridParams(BaseModel):
    lat: float = Field(..., ge=-85, le=85)
    lng: float = Field(..., ge=-180, le=180)
    grid_size: int = 5
    distance_km: float = Field(1.0, gt=0, le=100)
    distance_mode: Literal["spacing", "radius"] = "spacing"

    def spacing_km(self) -> float:
        if self.distance_mode == "radius":
            return spacing_from_radius(self.grid_size, self.distance_km)
        return self.distance_km


def _alias(*names: str) -> AliasChoices:
    return AliasChoices(*names)


class ScanRequest(BaseModel):
    """Accepts the dashboard's names and the spec names (business_name, center_lat, …).

    business / lat / lng become optional when business_link (or center_link) supplies them.
    """
    business: Optional[str] = Field(None, max_length=200, validation_alias=_alias("business", "business_name"))
    business_link: Optional[str] = Field(None, max_length=2000)
    center_link: Optional[str] = Field(None, max_length=2000)
    keyword: str = Field(..., min_length=1, max_length=200)
    lat: Optional[float] = Field(None, ge=-85, le=85, validation_alias=_alias("lat", "center_lat"))
    lng: Optional[float] = Field(None, ge=-180, le=180, validation_alias=_alias("lng", "center_lng"))
    grid_size: int = 5
    distance_km: float = Field(1.0, gt=0, le=100, validation_alias=_alias("distance_km", "spacing_km"))
    distance_mode: Literal["spacing", "radius"] = "spacing"
    zoom: int = Field(15, ge=11, le=18)
    gl: str = Field(DEFAULT_GL, min_length=2, max_length=2, pattern=r"^[A-Za-z]{2}$")
    hl: str = Field(DEFAULT_HL, min_length=2, max_length=5, pattern=r"^[A-Za-z-]{2,5}$")

    @field_validator("business", "business_link", "center_link", mode="before")
    @classmethod
    def _blank_to_none(cls, v: Any) -> Any:
        return v.strip() or None if isinstance(v, str) else v

    @field_validator("grid_size", mode="before")
    @classmethod
    def _grid(cls, v: Any) -> Any:   # 5, "5" or "5x5"
        if isinstance(v, str):
            m = re.fullmatch(r"\s*(\d{1,2})\s*(?:[x×]\s*(\d{1,2}))?\s*", v, re.I)
            if not m or (m.group(2) and m.group(1) != m.group(2)):
                raise ValueError("grid_size must look like 5 or 5x5 (square grids only)")
            return int(m.group(1))
        return v

    def spacing_km(self) -> float:
        if self.distance_mode == "radius":
            return spacing_from_radius(self.grid_size, self.distance_km)
        return self.distance_km


class ResolveLinkRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=2000)


# ------------------------------------------------------------------ engine
class _Cancelled(Exception):
    pass


async def _scan_point(scraper: GoogleMapsScraper, scan_id: str, point: Dict, prm: Dict) -> None:
    idx = point["index"]

    def on_start() -> None:
        if scan_id in _cancelled:
            raise _Cancelled()
        store.update_point(scan_id, idx, status="running")

    try:
        out = await scraper.search(prm["keyword"], point["lat"], point["lng"], prm["zoom"],
                                   on_start=on_start)
    except _Cancelled:
        store.update_point(scan_id, idx, status="cancelled")
        return
    except Exception as e:  # noqa: BLE001 - surface any failure on the pin
        store.update_point(scan_id, idx, **pin_error_fields(e))
        return
    store.update_point(scan_id, idx, **pin_result_fields(out, scan_target(prm)))


async def _run_scan(scan_id: str) -> None:
    scan = store.get(scan_id)
    prm = scan["params"]
    try:
        half = (prm["grid_size"] - 1) // 2
        # Center outwards so the most important pins land first.
        order = sorted(scan["points"], key=lambda p: max(abs(p["row"] - half), abs(p["col"] - half)))
        async with GoogleMapsScraper(gl=prm["gl"], hl=prm["hl"]) as scraper:
            await asyncio.gather(*(_scan_point(scraper, scan_id, p, prm) for p in order))
            if scan_id not in _cancelled:
                reviews = await maybe_collect_review_metrics(scraper, store.get(scan_id))
                if reviews is not None:
                    store.update(scan_id, review_metrics=reviews)
        if scan_id in _cancelled:
            store.update(scan_id, status="cancelled", finished_at=now_iso())
        else:
            # Publish first so the dashboard never sees "done" without the report link.
            store.update(scan_id, status="done", finished_at=now_iso(), **await _publish(scan_id))
    except Exception as e:  # noqa: BLE001
        store.update(scan_id, status="error", error=str(e)[:300], finished_at=now_iso())
    finally:
        _cancelled.discard(scan_id)


async def _publish(scan_id: str) -> Dict[str, Any]:
    """Save the finished scan's report to REPORTS_DIR. Returns the fields to store on the
    scan ({} when no pin succeeded or saving failed: the scan itself still completes)."""
    scan = store.get(scan_id)
    metrics = compute_metrics(scan["points"])
    if not metrics["pins_done"]:
        return {}
    try:
        saved = await asyncio.to_thread(publish_report, scan, metrics,
                                        aggregate_competitors(scan["points"], scan_target(scan["params"])))
    except Exception:  # noqa: BLE001
        log.exception("saving report for scan %s failed", scan_id)
        return {}
    log.info("report for scan %s: %s", scan_id, saved["url"])
    return {"report_file": saved["filename"], "report_url": saved["url"]}


# ------------------------------------------------------------------ routes
@app.get("/health", include_in_schema=False)
def health():
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
def index():
    return FileResponse(BASE_DIR / "static" / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/api/config")
def config():
    s = GoogleMapsScraper()
    return {"grid_sizes": ALLOWED_SIZES, "gl": DEFAULT_GL, "hl": DEFAULT_HL,
            "concurrency": s.concurrency, "delay": list(s.delay), "retries": s.retries,
            "proxy": bool(s.proxy)}


@app.post("/api/grid/preview")
def grid_preview(p: GridParams):
    try:
        pts = generate_grid(p.lat, p.lng, p.grid_size, p.spacing_km())
    except ValueError as e:
        raise HTTPException(422, str(e))
    return {"spacing_km": round(p.spacing_km(), 4), "points": pts}


async def _resolve_or_http(coro):
    """Map resolver errors to HTTP: bad link -> 422, Google blocking / network -> 502."""
    try:
        return await coro
    except LinkResolveError as e:
        raise HTTPException(422, str(e))
    except (BlockedError, ScraperError) as e:
        raise HTTPException(502, str(e))


@app.post("/api/resolve-link")
async def resolve_link(req: ResolveLinkRequest):
    return await _resolve_or_http(resolve_gmaps_link(req.url))


@app.post("/api/scans", status_code=201)
@app.post("/api/scan", status_code=201)
async def create_scan(req: ScanRequest):
    inputs = await _resolve_or_http(resolve_scan_inputs(
        business=req.business, business_link=req.business_link, center_link=req.center_link,
        lat=req.lat, lng=req.lng))
    try:
        scan = new_scan_doc(business=inputs["business"], target=inputs["target"], keyword=req.keyword,
                            lat=inputs["lat"], lng=inputs["lng"], grid_size=req.grid_size,
                            spacing_km=req.spacing_km(), zoom=req.zoom, gl=req.gl, hl=req.hl,
                            business_place=inputs["business_place"],
                            center_place=inputs["center_place"], source="web")
    except ValueError as e:
        raise HTTPException(422, str(e))
    store.create(scan)
    task = asyncio.create_task(_run_scan(scan["id"]))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    prm = scan["params"]
    return {"id": scan["id"], "business": prm["business"], "target": prm["target"],
            "lat": prm["lat"], "lng": prm["lng"], "grid_size": prm["grid_size"],
            "spacing_km": prm["spacing_km"], "business_place": prm["business_place"],
            "center_place": prm["center_place"]}


@app.get("/api/scans")
def list_scans():
    return store.list()


def _load(scan_id: str) -> Dict:
    scan = store.get(scan_id)
    if not scan:
        raise HTTPException(404, "scan not found")
    return scan


@app.get("/api/scans/{scan_id}")
def get_scan(scan_id: str):
    scan = _load(scan_id)
    scan["metrics"] = compute_metrics(scan["points"])
    scan["top_competitors"] = aggregate_competitors(scan["points"], scan_target(scan["params"]))
    return scan


@app.post("/api/scans/{scan_id}/cancel")
def cancel_scan(scan_id: str):
    scan = _load(scan_id)
    if scan["status"] == "running":
        _cancelled.add(scan_id)
    return {"ok": True}


def _fname(scan: Dict, ext: str) -> str:
    safe = "".join(c if c.isalnum() else "-" for c in scan["params"]["keyword"])[:40].strip("-")
    return f"geogrid-{safe}-{scan['id']}.{ext}"


@app.get("/api/scans/{scan_id}/export.csv")
def export_csv(scan_id: str):
    scan = _load(scan_id)
    return Response(render_csv(scan), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{_fname(scan, "csv")}"'})


@app.get("/api/scans/{scan_id}/report.html")
def export_html(scan_id: str):
    scan = _load(scan_id)
    body = render_html_report(scan, compute_metrics(scan["points"]),
                              aggregate_competitors(scan["points"], scan_target(scan["params"])))
    return HTMLResponse(body, headers={
        "Content-Disposition": f'attachment; filename="{_fname(scan, "html")}"'})
