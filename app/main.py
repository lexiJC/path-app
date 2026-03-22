"""
PATH Trainboard – Grove Street → NYC
Self-hosted FastAPI backend
"""

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse
import httpx
import pytz
from datetime import datetime, timezone, timedelta

app = FastAPI(title="PATH Trainboard")

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
RAZZA_BASE       = "https://path.api.razza.dev/v1"
STATION          = "grove_street"
EASTERN_TZ       = pytz.timezone("America/New_York")
API_SUBTRACT_MIN = 2          # subtract from Razza projected times
MAX_TRAINS       = 3          # current + next 2

# Routes that stop at Grove Street heading TO_NY
# JSQ_33_HOB serves Grove Street overnight when direct JSQ_33 is suspended
GROVE_ST_NYC_ROUTES = {"NWK_WTC", "JSQ_33", "JSQ_33_HOB"}

# Route display metadata – colors from path.api.razza.dev/v1/routes
ROUTE_META = {
    "NWK_WTC":     {"display": "NWK",    "color": "#D93A30", "headsign": "World Trade Center"},
    "JSQ_33":      {"display": "33 ST",  "color": "#FF9900", "headsign": "33rd Street"},
    "HOB_WTC":     {"display": "HOB",    "color": "#65C100", "headsign": "World Trade Center"},
    "HOB_33":      {"display": "HOB",    "color": "#4D92FB", "headsign": "33rd Street"},
    "JSQ_33_HOB":  {"display": "33 ST",  "color": "#FF9900", "headsign": "33rd Street via Hoboken"},
}

# ---------------------------------------------------------------------------
# Fallback schedule – headways based on current PATH service levels
#
#  JSQ_33  : peak ~5 min, daytime off-peak ~10 min, late night suspended
#            (overnight replaced by JSQ_33_HOB via Hoboken)
#  NWK_WTC : peak ~10 min, daytime off-peak ~15 min, overnight ~30 min
#  JSQ_33_HOB: overnight only, ~15 min (midnight–5 am)
#
#  "first_hour" = earliest departure hour (service start)
#  "last_hour"  = latest departure hour  (service end, -1 = 24h)
# ---------------------------------------------------------------------------
FALLBACK_LINES = [
    {"route": "NWK_WTC",    "headsign": "World Trade Center",      "color": "#D93A30",
     "peak_hw": 10, "offpeak_hw": 15, "overnight_hw": 30,
     "first_hour": 5,  "last_hour": 24},
    {"route": "JSQ_33",     "headsign": "33rd Street",             "color": "#FF9900",
     "peak_hw": 5,  "offpeak_hw": 10, "overnight_hw": None,
     "first_hour": 5,  "last_hour": 23},
    {"route": "JSQ_33_HOB", "headsign": "33rd Street via Hoboken", "color": "#FF9900",
     "peak_hw": None, "offpeak_hw": None, "overnight_hw": 15,
     "first_hour": 23, "last_hour": 5},
]


def _is_peak(hour: int) -> bool:
    return (6 <= hour <= 9) or (16 <= hour <= 19)


def _is_overnight(hour: int) -> bool:
    return hour >= 23 or hour < 5


def _adjust(dt: datetime) -> datetime:
    return dt - timedelta(minutes=API_SUBTRACT_MIN)


# ---------------------------------------------------------------------------
# Live data helpers
# ---------------------------------------------------------------------------
async def fetch_live_trains() -> tuple[list[dict], bool]:
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            resp = await client.get(f"{RAZZA_BASE}/stations/{STATION}/realtime")
            resp.raise_for_status()
            data = resp.json()

        now_utc = datetime.now(timezone.utc)
        trains: list[dict] = []

        for t in data.get("upcomingTrains", []):
            if t.get("direction") != "TO_NY":
                continue
            route = t.get("route", "")
            if route not in GROVE_ST_NYC_ROUTES:
                continue

            proj_str = t.get("projectedArrival", "")
            if not proj_str:
                continue

            arrival_utc = datetime.fromisoformat(proj_str.replace("Z", "+00:00"))
            adjusted    = _adjust(arrival_utc)
            mins_away   = int((adjusted - now_utc).total_seconds() / 60)
            if mins_away < -1:
                continue

            eastern = adjusted.astimezone(EASTERN_TZ)
            meta    = ROUTE_META.get(route, {})
            raw_colors = t.get("lineColors") or []
            # API may return colors without leading '#'
            colors = [c if c.startswith("#") else f"#{c}" for c in raw_colors]
            color  = colors[0] if colors else meta.get("color", "#888888")

            trains.append({
                "route":    route,
                "display":  meta.get("display", route),
                "headsign": t.get("headsign") or meta.get("headsign", "NYC"),
                "status":   t.get("status", "ON_TIME").replace("_", " "),
                "time":     eastern.strftime("%-I:%M %p"),
                "minsAway": max(mins_away, 0),
                "color":    color,
                "source":   "live",
            })

        trains.sort(key=lambda x: x["minsAway"])
        return trains[:MAX_TRAINS], True

    except Exception:
        return [], False


def build_fallback_trains() -> list[dict]:
    now   = datetime.now(EASTERN_TZ)
    hour  = now.hour
    trains: list[dict] = []

    for line in FALLBACK_LINES:
        # Determine headway for current time of day
        if _is_overnight(hour):
            hw = line["overnight_hw"]
        elif _is_peak(hour):
            hw = line["peak_hw"]
        else:
            hw = line["offpeak_hw"]

        # Skip lines not running at this hour
        if hw is None:
            continue

        # Check service window (handles overnight wrap-around)
        first, last = line["first_hour"], line["last_hour"]
        if first < last:
            if not (first <= hour < last):
                continue
        else:  # overnight wrap (e.g. 23 → 5)
            if not (hour >= first or hour < last):
                continue

        offset = now.minute % hw
        for i in range(MAX_TRAINS):
            mins    = hw - offset + i * hw
            arrival = now + timedelta(minutes=mins)
            trains.append({
                "route":    line["route"],
                "display":  ROUTE_META[line["route"]]["display"],
                "headsign": line["headsign"],
                "status":   "SCHEDULED",
                "time":     arrival.strftime("%-I:%M %p"),
                "minsAway": mins,
                "color":    line["color"],
                "source":   "schedule",
            })

    trains.sort(key=lambda x: x["minsAway"])
    return trains[:MAX_TRAINS]


async def fetch_alerts() -> list[str]:
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            resp = await client.get(f"{RAZZA_BASE}/alerts")
            resp.raise_for_status()
            data = resp.json()
        msgs = []
        for a in data.get("alerts", []):
            msg = a.get("message") or a.get("text") or ""
            if msg:
                msgs.append(msg)
        return msgs
    except Exception:
        return []


# ---------------------------------------------------------------------------
# API routes
# ---------------------------------------------------------------------------
@app.get("/api/trains")
async def api_trains():
    trains, is_live = await fetch_live_trains()
    if not trains:
        trains  = build_fallback_trains()
        is_live = False

    now_eastern = datetime.now(EASTERN_TZ)
    return JSONResponse({
        "trains":     trains,
        "live":       is_live,
        "serverTime": now_eastern.strftime("%-I:%M:%S %p"),
        "serverDate": now_eastern.strftime("%A, %B %-d, %Y"),
    })


@app.get("/api/alerts")
async def api_alerts():
    alerts = await fetch_alerts()
    return JSONResponse({"alerts": alerts})


@app.get("/health")
async def health():
    return {"status": "ok"}


# Serve the SPA (must come last)
app.mount("/", StaticFiles(directory="static", html=True), name="static")
