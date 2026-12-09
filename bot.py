#!/usr/bin/env python3
"""Telegram bot for the geo-grid rank tracker (aiogram v3, asyncio).

  /scan <business> | <keyword> | <lat>,<lng> | [grid_size] | [spacing_km]

Runs the same curl_cffi tbm=map scan as the dashboard, then replies with a text
summary (ARP / ATRP / SoLV / competitors), a heatmap PNG and CSV + HTML reports.

Run:  python bot.py      (needs TELEGRAM_BOT_TOKEN in the environment or .env)
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set

from dotenv import load_dotenv

# Load .env before importing app.scraper: it reads PROXY_URL, SCAN_CONCURRENCY, ... at import.
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

from aiogram import BaseMiddleware, Bot, Dispatcher, Router  # noqa: E402
from aiogram.client.default import DefaultBotProperties  # noqa: E402
from aiogram.enums import ParseMode  # noqa: E402
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest  # noqa: E402
from aiogram.filters import Command, CommandObject, CommandStart  # noqa: E402
from aiogram.types import BotCommand, BufferedInputFile, Message, TelegramObject  # noqa: E402

from app.engine import (maybe_collect_review_metrics, new_scan_doc, now_iso,  # noqa: E402
                        pin_error_fields, pin_result_fields, scan_target)
from app.grid import ALLOWED_SIZES  # noqa: E402
from app.heatmap import render_heatmap  # noqa: E402
from app.ranking import aggregate_competitors, compute_metrics  # noqa: E402
from app.report import (cleanup_old_reports, render_csv, render_html_report,  # noqa: E402
                        reports_dir, save_html_report)
from app.scraper import (DEFAULT_ZOOM, GoogleMapsScraper, LinkResolveError, ScraperError,  # noqa: E402
                         extract_link, looks_like_gmaps_link, resolve_gmaps_link, resolve_scan_inputs)

log = logging.getLogger("bot")

DEFAULT_GRID = 3
DEFAULT_SPACING_KM = 1.5
MAX_SPACING_KM = 100.0
DEFAULT_GL = os.getenv("GOOGLE_GL", "id").lower()
DEFAULT_HL = os.getenv("GOOGLE_HL", "en").lower()
BOT_ZOOM = int(os.getenv("BOT_ZOOM", str(DEFAULT_ZOOM)))
# Scans running at once across all chats; extra /scan requests wait in line.
MAX_PARALLEL_SCANS = max(1, int(os.getenv("BOT_MAX_PARALLEL_SCANS", "1")))
PROGRESS_EVERY_S = 3.0          # min seconds between status-message edits (Telegram rate limits)
# Own folder: app.store.ScanStore marks "running" scans in its folder as interrupted on
# startup, so sharing data/scans with a live dashboard process could clobber its scans.
SCANS_DIR = BASE_DIR / "data" / "bot_scans"

USAGE = (
    "<b>Usage</b>\n"
    "<code>/scan business | keyword | center | grid | spacing_km</code>\n\n"
    "• <b>business</b>: a name, Place ID / CID, or a <b>Google Maps share link</b> "
    "(exact branch matching; add a name before the link to rename it)\n"
    "• <b>center</b>: <code>lat,lng</code> or a Google Maps link; optional when business is a link "
    "(the business location is used)\n"
    f"• <b>grid</b>: one of {', '.join(f'{s}x{s}' for s in ALLOWED_SIZES)} (default {DEFAULT_GRID}x{DEFAULT_GRID})\n"
    f"• <b>spacing_km</b>: distance between pins (default {DEFAULT_SPACING_KM})\n"
    "\n<b>Examples</b>\n"
    "<code>/scan https://maps.app.goo.gl/AbC123 | coffee shop</code>\n"
    "<code>/scan https://maps.app.goo.gl/AbC123 | coffee shop | https://maps.app.goo.gl/XyZ789 | 5x5 | 1</code>\n"
    "<code>/scan Kopi Kenangan | coffee shop | -6.2088,106.8456</code>\n"
    "<code>/scan Audy Dental | dentist | -6.2297,106.8295 | 5x5 | 1</code>\n"
    "<code>/scan ChIJN1t_tDeuEmsRUsoyG83frY4 | pizza | -33.8688,151.2093 | 7 | 0.8</code>\n\n"
    "<code>/resolve link</code> shows what a Google Maps link resolves to."
)


# ------------------------------------------------------------------ parsing
class UsageError(ValueError):
    pass


@dataclass
class ScanArgs:
    business: str                      # typed name / ID ("" when it comes from business_link)
    keyword: str
    lat: Optional[float] = None
    lng: Optional[float] = None
    grid_size: int = DEFAULT_GRID
    spacing_km: float = DEFAULT_SPACING_KM
    business_link: Optional[str] = None
    center_link: Optional[str] = None


_GRID_RE = re.compile(r"^(\d{1,2})(?:\s*[x×*]\s*(\d{1,2}))?$", re.I)


def parse_scan_args(text: Optional[str]) -> ScanArgs:
    parts = [p.strip() for p in (text or "").split("|")]
    while len(parts) < 3:
        parts.append("")
    if len(parts) > 5:
        raise UsageError("Too many <code>|</code>-separated fields (max 5).")
    business, keyword, coords = parts[:3]

    business_link = None
    if looks_like_gmaps_link(business):
        business_link = extract_link(business)
        # Text around the link (e.g. the title line a share sheet adds) = display-name override
        business = " ".join(business.replace(business_link, " ").split())
    if not (business or business_link) or not keyword:
        raise UsageError("I need at least <code>business | keyword | lat,lng</code> "
                         "(or <code>google-maps-link | keyword</code>).")
    if len(business) > 200 or len(keyword) > 200:
        raise UsageError("Business and keyword must be 200 characters or fewer.")

    lat = lng = None
    center_link = None
    if looks_like_gmaps_link(coords):
        center_link = extract_link(coords)
    elif coords:
        try:
            lat_s, lng_s = (c.strip() for c in coords.split(","))
            lat, lng = float(lat_s), float(lng_s)
        except ValueError:
            raise UsageError(f"Couldn't read center <code>{html.escape(coords)}</code>; use "
                             "<code>lat,lng</code> (e.g. <code>-6.2088,106.8456</code>) or a Google Maps link.") from None
        if not (-85 < lat < 85) or not (-180 <= lng <= 180):
            raise UsageError("Coordinates out of range (lat −85…85, lng −180…180).")
    elif not business_link:
        raise UsageError("I need a center: <code>lat,lng</code> or a Google Maps link "
                         "(or give the business as a Google Maps link).")

    grid_size = DEFAULT_GRID
    if len(parts) > 3 and parts[3]:
        m = _GRID_RE.match(parts[3])
        if not m:
            raise UsageError(f"Grid size <code>{html.escape(parts[3])}</code> should look like <code>5x5</code>.")
        rows, cols = int(m.group(1)), int(m.group(2) or m.group(1))
        if rows != cols:
            raise UsageError("Only square grids are supported (e.g. <code>5x5</code>).")
        grid_size = rows
    if grid_size not in ALLOWED_SIZES:
        raise UsageError(f"Grid size must be one of {', '.join(f'{s}x{s}' for s in ALLOWED_SIZES)}.")

    spacing = DEFAULT_SPACING_KM
    if len(parts) > 4 and parts[4]:
        raw = parts[4].lower().removesuffix("km").strip().replace(",", ".")
        try:
            spacing = float(raw)
        except ValueError:
            raise UsageError(f"Spacing <code>{html.escape(parts[4])}</code> must be a number of km.") from None
    if not (0 < spacing <= MAX_SPACING_KM):
        raise UsageError(f"Spacing must be greater than 0 and at most {MAX_SPACING_KM:g} km.")

    return ScanArgs(business, keyword, lat, lng, grid_size, spacing, business_link, center_link)


def parse_allowed_chat_ids(raw: Optional[str]) -> Set[int]:
    out: Set[int] = set()
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.add(int(part))
        except ValueError:
            raise SystemExit(f"ALLOWED_CHAT_IDS: {part!r} is not an integer chat id") from None
    return out


# ------------------------------------------------------------------ scan engine
async def resolve_args(a: ScanArgs) -> Dict:
    """Same rules as POST /api/scan (app.scraper.resolve_scan_inputs)."""
    return await resolve_scan_inputs(business=a.business, business_link=a.business_link,
                                     center_link=a.center_link, lat=a.lat, lng=a.lng)


def new_scan(a: ScanArgs, inputs: Optional[Dict] = None) -> Dict:
    """Scan document via app.engine (same shape as the dashboard's). `inputs` comes from
    resolve_args(); without it, `a` must carry business + lat/lng (no links)."""
    inputs = inputs or {"business": a.business, "target": a.business, "lat": a.lat, "lng": a.lng,
                        "business_place": None, "center_place": None}
    return new_scan_doc(business=inputs["business"], target=inputs["target"], keyword=a.keyword,
                        lat=inputs["lat"], lng=inputs["lng"], grid_size=a.grid_size,
                        spacing_km=a.spacing_km, zoom=BOT_ZOOM, gl=DEFAULT_GL, hl=DEFAULT_HL,
                        business_place=inputs["business_place"], center_place=inputs["center_place"],
                        source="telegram")


ProgressCb = Callable[[int, int], Awaitable[None]]


async def run_scan(scan: Dict, on_progress: Optional[ProgressCb] = None) -> Dict:
    """Scan every pin concurrently (bounded by SCAN_CONCURRENCY in the scraper)."""
    prm = scan["params"]
    target = scan_target(prm)
    total, done = len(scan["points"]), 0
    half = (prm["grid_size"] - 1) // 2
    order = sorted(scan["points"], key=lambda p: max(abs(p["row"] - half), abs(p["col"] - half)))

    async def one(scraper: GoogleMapsScraper, p: Dict) -> None:
        nonlocal done
        try:
            out = await scraper.search(prm["keyword"], p["lat"], p["lng"], prm["zoom"])
        except Exception as e:  # noqa: BLE001 - recorded on the pin, like the dashboard
            p.update(pin_error_fields(e))
        else:
            p.update(pin_result_fields(out, target))
        done += 1
        if on_progress:
            await on_progress(done, total)

    async with GoogleMapsScraper(gl=prm["gl"], hl=prm["hl"]) as scraper:
        await asyncio.gather(*(one(scraper, p) for p in order))
        reviews = await maybe_collect_review_metrics(scraper, scan)
    if reviews is not None:
        scan["review_metrics"] = reviews
    scan.update(status="done", finished_at=now_iso())
    return scan


def save_scan(scan: Dict) -> None:
    try:
        SCANS_DIR.mkdir(parents=True, exist_ok=True)
        (SCANS_DIR / f"{scan['id']}.json").write_text(json.dumps(scan, ensure_ascii=False), encoding="utf-8")
    except OSError as e:
        log.warning("could not save scan %s: %s", scan["id"], e)


# ------------------------------------------------------------------ output
def _e(v: Any) -> str:
    return html.escape(str(v), quote=False)   # Telegram HTML only needs < > &


def _clip(s: Optional[str], n: int = 48) -> str:
    s = s or "?"
    return s if len(s) <= n else s[: n - 1] + "…"


def format_summary(scan: Dict, metrics: Dict, competitors: List[Dict], elapsed_s: float,
                   report_url: Optional[str] = None) -> str:
    prm = scan["params"]
    n = prm["grid_size"]
    na = lambda v, suf="": "–" if v is None else f"{v}{suf}"   # noqa: E731
    lines = [
        "📍 <b>Geo-grid scan complete</b>",
        f"<b>Business:</b> {_e(prm['business'])}",
        f"<b>Keyword:</b> {_e(prm['keyword'])}"
        + (f" <i>(sent as “{_e(prm['query_sent'])}”)</i>" if prm["query_sent"] != prm["keyword"] else ""),
        f"<b>Grid:</b> {n}×{n} · {prm['spacing_km']:g} km spacing · zoom {prm['zoom']}",
        _center_line(prm),
        _match_line(prm),
        "",
        f"<b>ARP:</b> {na(metrics['arp'])} <i>(avg rank where found)</i>",
        f"<b>ATRP:</b> {na(metrics['atrp'])} <i>(all pins, 20+ = 21)</i>",
        f"<b>SoLV:</b> {na(metrics['solv'], '%')} <i>(pins in top 3)</i>",
        f"<b>Found in top 20:</b> {metrics['pins_found']}/{metrics['pins_done']} pins",
    ]
    if metrics["pins_error"]:
        first = next((p["error"] for p in scan["points"] if p.get("status") == "error"), "")
        lines.append(f"⚠️ {metrics['pins_error']} pin(s) failed: <i>{_e(_clip(first, 160))}</i>")
    lines += ["", "<b>Top competitors across pins</b>"]
    if competitors:
        for i, c in enumerate(competitors[:5], 1):
            rating = f" · {c['rating']}★ ({c['reviews_count'] or 0:,})" if c.get("rating") is not None else ""
            lines.append(f"{i}. {_e(_clip(c['name']))} — top 3 in {c['top3']}/{metrics['pins_done']}, "
                         f"seen {c['appearances']}× · avg #{c['avg_rank']}{rating}")
    else:
        lines.append("<i>none found</i>")
    if report_url:
        lines += ["", f'🔗 <b>Client report:</b> <a href="{_e(report_url)}">{_e(report_url)}</a>']
    lines.append(f"\n<i>{elapsed_s:.0f}s · scan {scan['id']}</i>")
    return "\n".join(lines)


def _center_line(prm: Dict) -> str:
    src = ("center link" if prm.get("center_place")
           else "business location" if prm.get("business_place") and
           (prm["business_place"]["lat"], prm["business_place"]["lng"]) == (prm["lat"], prm["lng"])
           else "manual")
    return f"<b>Center:</b> <code>{prm['lat']},{prm['lng']}</code> <i>({src})</i>"


def _match_line(prm: Dict) -> str:
    bp = prm.get("business_place")
    if bp and prm.get("target") and prm["target"] != prm["business"]:
        line = f"<b>Matching:</b> exact place <code>{_e(prm['target'])}</code>"
    else:
        line = "<b>Matching:</b> by name" + (" <i>(approximate link location)</i>" if bp and bp.get("approximate") else "")
    return line


def format_place(place: Dict) -> str:
    lines = [f"📍 <b>{_e(place.get('name') or '(no name)')}</b>"]
    if place.get("address"):
        lines.append(_e(place["address"]))
    lines.append(f"<code>{place['lat']},{place['lng']}</code> <i>({_e(place['coords_source'])}"
                 f"{', approximate' if place.get('approximate') else ''})</i>")
    if place.get("data_id"):
        lines.append(f"Place: <code>{_e(place['data_id'])}</code>")
    if place.get("place_id"):
        lines.append(f"Place ID: <code>{_e(place['place_id'])}</code>")
    return "\n".join(lines)


def _fname(scan: Dict, ext: str) -> str:
    safe = "".join(c if c.isalnum() else "-" for c in scan["params"]["keyword"])[:40].strip("-")
    return f"geogrid-{safe or 'scan'}-{scan['id']}.{ext}"


# ------------------------------------------------------------------ bot
class AllowedChatsMiddleware(BaseMiddleware):
    """Drop updates from chats outside ALLOWED_CHAT_IDS (empty set = allow everyone)."""

    def __init__(self, allowed: Set[int]):
        self.allowed = allowed

    async def __call__(self, handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
                       event: TelegramObject, data: Dict[str, Any]) -> Any:
        if self.allowed and isinstance(event, Message) and event.chat.id not in self.allowed:
            log.warning("rejected chat %s (@%s)", event.chat.id,
                        event.from_user.username if event.from_user else "?")
            try:
                await event.answer(f"⛔ This chat isn't authorized to use this bot.\n"
                                   f"Chat ID: <code>{event.chat.id}</code>")
            except TelegramAPIError:
                pass
            return None
        return await handler(event, data)


router = Router()
_scan_slots: Optional[asyncio.Semaphore] = None   # created inside the running loop (Py3.9)


@router.message(CommandStart())
@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer("👋 <b>Local SEO geo-grid rank tracker</b>\n"
                         "I scan Google Maps rankings over a grid of points and send back a heatmap "
                         "and reports.\n\n" + USAGE)


@router.message(Command("scan"))
async def cmd_scan(message: Message, command: CommandObject) -> None:
    try:
        args = parse_scan_args(command.args)
    except UsageError as e:
        await message.answer(f"❌ {e}\n\n{USAGE}")
        return

    status = await message.answer("🔗 Resolving Google Maps link…" if (args.business_link or args.center_link)
                                  else "⏳ Preparing scan…")

    async def edit_status(text: str) -> None:
        try:
            await status.edit_text(text)
        except TelegramBadRequest as e:      # "message is not modified" etc.
            log.debug("status edit skipped: %s", e)
        except TelegramAPIError as e:
            log.warning("status edit failed: %s", e)

    try:
        inputs = await resolve_args(args)
        scan = new_scan(args, inputs)
    except LinkResolveError as e:
        await edit_status(f"❌ {_e(e)}")
        return
    except ScraperError as e:
        await edit_status(f"❌ Couldn't open the link: <i>{_e(_clip(str(e), 300))}</i>")
        return
    except ValueError as e:
        await edit_status(f"❌ {_e(e)}")
        return

    n, total = args.grid_size, len(scan["points"])
    head = (f"<b>{_e(scan['params']['business'])}</b> · “{_e(args.keyword)}”\n"
            f"{n}×{n} grid · {args.spacing_km:g} km spacing · {total} pins\n"
            f"{_center_line(scan['params'])}")

    assert _scan_slots is not None
    queued = _scan_slots.locked()
    await edit_status(("🕒 Queued (another scan is running)…\n" if queued else "⏳ Scan started…\n") + head)

    last_edit = 0.0

    async def on_progress(done: int, total_: int) -> None:
        nonlocal last_edit
        if done < total_ and time.monotonic() - last_edit < PROGRESS_EVERY_S:
            return
        last_edit = time.monotonic()
        bar = "▰" * round(10 * done / total_) + "▱" * (10 - round(10 * done / total_))
        await edit_status(f"🔄 Scanning… {bar} {done}/{total_} pins\n{head}")

    t0 = time.monotonic()
    try:
        async with _scan_slots:
            if queued:
                await edit_status(f"⏳ Scan started…\n{head}")
            t0 = time.monotonic()
            await run_scan(scan, on_progress)
    except Exception as e:  # noqa: BLE001
        log.exception("scan %s crashed", scan["id"])
        scan.update(status="error", error=str(e)[:300], finished_at=now_iso())
        save_scan(scan)
        await edit_status(f"❌ Scan failed: <i>{_e(_clip(str(e), 300))}</i>\n{head}")
        return
    elapsed = time.monotonic() - t0
    save_scan(scan)

    metrics = compute_metrics(scan["points"])
    if metrics["pins_done"] == 0:
        first = next((p["error"] for p in scan["points"] if p.get("error")), "unknown error")
        await edit_status(f"❌ Scan failed: all {total} pins errored.\n<i>{_e(_clip(first, 300))}</i>\n\n{head}\n\n"
                          "If this says rate limited / blocked, wait a while or set PROXY_URL.")
        return

    await edit_status(f"✅ Scan finished in {elapsed:.0f}s\n{head}")
    competitors = aggregate_competitors(scan["points"], scan_target(scan["params"]))
    report = render_html_report(scan, metrics, competitors)
    report_url = await asyncio.to_thread(_publish_report, scan, report)
    try:
        await message.answer(format_summary(scan, metrics, competitors, elapsed, report_url))
        png = await asyncio.to_thread(render_heatmap, scan, metrics)
        await message.answer_photo(
            BufferedInputFile(png, filename=_fname(scan, "png")),
            caption="🟩 1–3  🟨 4–10  🟧 11–20  🟥 20+  ◼️ error · north is up, center pin outlined")
        await message.answer_document(
            BufferedInputFile(render_csv(scan).encode("utf-8-sig"), filename=_fname(scan, "csv")),
            caption="Per-pin ranks + top 3 competitors (CSV)")
        await message.answer_document(
            BufferedInputFile(report.encode("utf-8"), filename=_fname(scan, "html")),
            caption="Interactive map report (open in a browser)")
    except TelegramAPIError as e:
        log.exception("sending results for %s failed", scan["id"])
        await edit_status(f"⚠️ Scan finished but sending results failed: <i>{_e(_clip(str(e), 300))}</i>\n{head}")


def _publish_report(scan: Dict, report: str) -> Optional[str]:
    """Save the report to REPORTS_DIR (served by the web service at PUBLIC_BASE_URL/reports/)
    and record the URL on the scan. None if saving fails: the file is still sent in chat."""
    try:
        saved = save_html_report(report, scan["params"]["business"])
        cleanup_old_reports()
    except OSError:
        log.exception("saving report for scan %s failed", scan["id"])
        return None
    scan.update(report_file=saved["filename"], report_url=saved["url"])
    save_scan(scan)
    log.info("report for scan %s: %s", scan["id"], saved["url"])
    return saved["url"]


@router.message(Command("resolve"))
async def cmd_resolve(message: Message, command: CommandObject) -> None:
    if not command.args:
        await message.answer("Usage: <code>/resolve https://maps.app.goo.gl/…</code>")
        return
    try:
        place = await resolve_gmaps_link(command.args)
    except LinkResolveError as e:
        await message.answer(f"❌ {_e(e)}")
        return
    except ScraperError as e:
        await message.answer(f"❌ Couldn't open the link: <i>{_e(_clip(str(e), 300))}</i>")
        return
    await message.answer(format_place(place) + "\n\nScan it with:\n"
                         f"<code>/scan {_e(extract_link(command.args))} | your keyword</code>")


@router.message()
async def fallback(message: Message) -> None:
    await message.answer("Send /help for usage, or try:\n"
                         "<code>/scan Kopi Kenangan | coffee shop | -6.2088,106.8456</code>")


async def main() -> None:
    global _scan_slots
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is not set (add it to .env or the environment).")
    log.info("reports saved to %s (old ones pruned: %d)", reports_dir(), cleanup_old_reports())
    allowed = parse_allowed_chat_ids(os.getenv("ALLOWED_CHAT_IDS"))
    if allowed:
        log.info("restricted to chat ids: %s", sorted(allowed))
    else:
        log.warning("ALLOWED_CHAT_IDS is empty: ANY Telegram user can run scans with this bot")

    _scan_slots = asyncio.Semaphore(MAX_PARALLEL_SCANS)
    bot = Bot(token, default=DefaultBotProperties(parse_mode=ParseMode.HTML,
                                                  link_preview_is_disabled=True))
    dp = Dispatcher()
    dp.message.outer_middleware(AllowedChatsMiddleware(allowed))
    dp.include_router(router)
    await bot.set_my_commands([
        BotCommand(command="scan", description="business or link | keyword | lat,lng or link | grid | km"),
        BotCommand(command="resolve", description="Show what a Google Maps link resolves to"),
        BotCommand(command="help", description="Usage and examples"),
    ])
    me = await bot.get_me()
    log.info("bot @%s running (polling) · zoom %s · %s parallel scan(s)", me.username, BOT_ZOOM, MAX_PARALLEL_SCANS)
    try:
        # Handlers run as tasks, so a long scan never blocks other chats/commands.
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
