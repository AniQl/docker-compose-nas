#!/usr/bin/env python3
"""Daily Home Assistant digest for Discord.

Computes the numbers locally, draws one chart, optionally asks OpenCode Go for
two sentences in Polish, and posts a single Discord embed.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import statistics
import sys
import time
import uuid
from datetime import date, datetime, time as dtime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import quote

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import requests
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

TZ = ZoneInfo(os.getenv("TZ", "Europe/Warsaw"))
DATA_DIR = Path(os.getenv("DIGEST_DATA_DIR", "/data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)

HA_URL = os.getenv("HA_URL", "http://192.168.50.16:8123").rstrip("/")
HA_TOKEN = os.getenv("HA_TOKEN", "").strip()
WEBHOOK = os.getenv("DIGEST_DISCORD_WEBHOOK_URL", "").strip()
GO_KEY = os.getenv("OPENCODE_GO_API_KEY", "").strip()
GO_MODEL = os.getenv("DIGEST_MODEL", "deepseek-v4.1-flash")
GO_URL = os.getenv(
    "OPENCODE_GO_URL",
    "https://opencode.ai/inference/go/openai/v1/chat/completions",
)
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://192.168.50.16:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "gemma3:12b-it-qat").strip()
OLLAMA_TIMEOUT = int(os.getenv("OLLAMA_TIMEOUT", "240"))
FALLBACK_CHANNEL = os.getenv("DIGEST_FALLBACK_CHANNEL_ID", "").strip()
DIGEST_TIME = os.getenv("DIGEST_TIME", "07:30")
PREVIEW = os.getenv("DIGEST_PREVIEW", "0") == "1"

ENERGY_ENTITY = os.getenv("DIGEST_ENERGY_ENTITY", "sensor.solaredge_i1_ac_energy")
POWER_ENTITY = os.getenv("DIGEST_POWER_ENTITY", "sensor.solaredge_i1_ac_power")
TEMP_ENTITY = os.getenv("DIGEST_TEMP_ENTITY", "sensor.srednia_temperatura_domu")
HUMIDITY_ENTITY = os.getenv("DIGEST_HUMIDITY_ENTITY", "sensor.srednia_wilgotnosc_domu")
BACKUP_ENTITY = os.getenv(
    "DIGEST_BACKUP_ENTITY",
    "sensor.backup_ostatnia_udana_automatyczna_kopia_zapasowa",
)
BACKUP_STATUS_ENTITY = os.getenv(
    "DIGEST_BACKUP_STATUS_ENTITY",
    "sensor.backup_stan_menedzera_kopii_zapasowych",
)
WEATHER_ENTITY = os.getenv("DIGEST_WEATHER_ENTITY", "weather.forecast_dom")
FRIGATE_URL = os.getenv("FRIGATE_URL", "http://frigate:5000").rstrip("/")
JELLYFIN_URL = os.getenv("JELLYFIN_URL", "http://jellyfin:8096/jellyfin").rstrip("/")
JELLYFIN_KEY = os.getenv("JELLYFIN_API_KEY", "").strip()
TRASH_CALENDAR_ENTITY = os.getenv("DIGEST_TRASH_CALENDAR", "calendar.smieci")

DEFAULT_PEOPLE = [
    ("Maciej", "device_tracker.google_maps_maciej_aniol_gmail_com"),
    ("Domi", "device_tracker.google_maps_dominika_aniol"),
    ("Rafał", "device_tracker.google_maps_rafal_aniol"),
    ("Szymon", "device_tracker.google_maps_szymon_aniol"),
    ("Irena", "device_tracker.google_maps_irena_aniol"),
]

WEATHER_PL = {
    "clear-night": "bezchmurna noc",
    "cloudy": "pochmurno",
    "exceptional": "warunki wyjątkowe",
    "fog": "mgła",
    "hail": "grad",
    "lightning": "burza",
    "lightning-rainy": "burza z deszczem",
    "partlycloudy": "częściowo pochmurno",
    "pouring": "ulewa",
    "rainy": "deszcz",
    "snowy": "śnieg",
    "snowy-rainy": "deszcz ze śniegiem",
    "sunny": "słonecznie",
    "windy": "wietrznie",
    "windy-variant": "wietrznie",
}

STATE_PATH = DATA_DIR / "state.json"
LOG_PATH = DATA_DIR / "digest.log"
HEARTBEAT_PATH = DATA_DIR / "heartbeat"
HTTP = requests.Session()
HTTP.headers.update({"User-Agent": "home-digest/1.0"})

MONTHS = [
    "stycznia", "lutego", "marca", "kwietnia", "maja", "czerwca",
    "lipca", "sierpnia", "września", "października", "listopada", "grudnia",
]
WEEKDAYS = [
    "poniedziałek", "wtorek", "środa", "czwartek", "piątek", "sobota", "niedziela",
]
WEEKDAYS_SHORT = ["pon.", "wt.", "śr.", "czw.", "pt.", "sob.", "niedz."]


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def setup_logging() -> None:
    root = logging.getLogger()
    if getattr(root, "_digest_configured", False):
        return
    root._digest_configured = True
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt)
    root.addHandler(sh)
    fh = RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=3)
    fh.setFormatter(fmt)
    root.addHandler(fh)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def pl_number(value: float | int | None, digits: int = 2) -> str:
    if value is None:
        return "—"
    return f"{value:.{digits}f}".replace(".", ",")


DISCORD_WEBHOOK_RE = re.compile(
    r"https://discord(?:app)?\.com/api/webhooks/\d+/[A-Za-z0-9_-]+"
)


def sanitize_error(value: object) -> str:
    """Keep secrets out of logs, state, and fallback notifications."""
    text = str(value)
    text = DISCORD_WEBHOOK_RE.sub("<webhook>", text)
    for secret in (WEBHOOK, GO_KEY, HA_TOKEN):
        if secret:
            text = text.replace(secret, "<redacted>")
    return text[:500]


def parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def local_day(value: str) -> date:
    return parse_dt(value).astimezone(TZ).date()


def ha_get(path: str, params: dict | None = None, timeout: int = 30) -> dict | list:
    headers = {"Authorization": f"Bearer {HA_TOKEN}"}
    response = HTTP.get(f"{HA_URL}{path}", params=params, headers=headers, timeout=timeout)
    response.raise_for_status()
    return response.json()


def fetch_history(entity_id: str, start: datetime, end: datetime) -> list[tuple[datetime, str]]:
    params = {
        "end_time": end.isoformat(),
        "filter_entity_id": entity_id,
        "minimal_response": "",
        "no_attributes": "",
    }
    data = ha_get(
        f"/api/history/period/{quote(start.isoformat(), safe='')}",
        params=params,
        timeout=60,
    )
    rows: list[tuple[datetime, str]] = []
    for group in data or []:
        for item in group:
            timestamp = item.get("last_updated") or item.get("last_changed")
            if not timestamp:
                continue
            try:
                rows.append((parse_dt(timestamp), str(item.get("state", ""))))
            except ValueError:
                continue
    rows.sort(key=lambda row: row[0])
    return rows


def numeric_rows(rows: list[tuple[datetime, str]]) -> list[tuple[datetime, float]]:
    out: list[tuple[datetime, float]] = []
    for dt, state in rows:
        try:
            out.append((dt, float(state)))
        except (TypeError, ValueError):
            continue
    return out


def build_daily_energy(
    rows: list[tuple[datetime, str]], first_day: date, last_day: date
) -> dict[date, float | None]:
    """Daily production from a lifetime counter.

    Uses the last reading of each local day and subtracts the previous day's
    last reading. Requires consecutive days with readings.
    """
    last_by_day: dict[date, float] = {}
    for dt, state in rows:
        try:
            value = float(state)
        except (TypeError, ValueError):
            continue
        last_by_day[dt.astimezone(TZ).date()] = value

    days: list[date] = []
    cursor = first_day
    while cursor <= last_day:
        days.append(cursor)
        cursor += timedelta(days=1)

    result: dict[date, float | None] = {}
    for day in days:
        previous = day - timedelta(days=1)
        if day not in last_by_day or previous not in last_by_day:
            result[day] = None
            continue
        delta = last_by_day[day] - last_by_day[previous]
        if delta < 0 or delta > 50:
            result[day] = None
        else:
            result[day] = round(delta, 3)
    return result


def min_max(rows: list[tuple[datetime, float]]) -> tuple[float, float] | None:
    if not rows:
        return None
    values = [value for _, value in rows]
    return min(values), max(values)


def get_state(entity_id: str) -> str:
    try:
        data = ha_get(f"/api/states/{entity_id}", timeout=15)
        return str(data.get("state", ""))
    except Exception as exc:  # noqa: BLE001 - digest must continue
        logging.warning("HA state %s failed: %s", entity_id, exc)
        return ""


def format_duration(seconds: float) -> str:
    minutes = round(seconds / 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m"


def people_config() -> list[tuple[str, str]]:
    raw = os.getenv("DIGEST_PEOPLE", "").strip()
    if not raw:
        return DEFAULT_PEOPLE
    pairs = []
    for item in raw.split(","):
        if "=" not in item:
            continue
        name, entity_id = item.split("=", 1)
        name, entity_id = name.strip(), entity_id.strip()
        if name and entity_id:
            pairs.append((name, entity_id))
    return pairs or DEFAULT_PEOPLE


def collect_people(date_: date) -> list[dict]:
    start = datetime.combine(date_, dtime.min, tzinfo=TZ)
    end = start + timedelta(days=1)
    result = []
    for name, entity_id in people_config():
        try:
            rows = fetch_history(entity_id, start, end)
        except Exception as exc:  # noqa: BLE001 - one tracker must not break the digest
            logging.warning("People history %s failed: %s", entity_id, sanitize_error(exc))
            result.append({
                "name": name, "away_seconds": None, "home_seconds": None,
                "tracked_seconds": 0,
            })
            continue

        away = 0.0
        home = 0.0
        last_time = None
        last_state = None
        for timestamp, state in rows:
            if last_time is not None and last_state in ("home", "not_home"):
                seconds = (timestamp - last_time).total_seconds()
                if last_state == "home":
                    home += seconds
                else:
                    away += seconds
            last_time, last_state = timestamp, state
        if last_time is not None and last_state in ("home", "not_home"):
            seconds = (end - last_time).total_seconds()
            if last_state == "home":
                home += seconds
            else:
                away += seconds

        tracked = away + home
        result.append({
            "name": name,
            "away_seconds": round(away) if tracked else None,
            "home_seconds": round(home) if tracked else None,
            "tracked_seconds": round(tracked),
        })
    return result


def format_people(people: list[dict]) -> str:
    known = [p for p in people if p.get("away_seconds") is not None]
    if not known:
        return ""
    known.sort(key=lambda p: p["away_seconds"], reverse=True)
    if all(p["away_seconds"] == 0 for p in known):
        return "• Wszyscy w domu przez cały dzień."

    lines = []
    for person in known:
        if person["away_seconds"] == 0:
            lines.append(f"• {person['name']}: cały dzień w domu")
            continue
        duration = format_duration(person["away_seconds"])
        if person["tracked_seconds"] < 20 * 3600:
            duration += "?"
        lines.append(f"• {person['name']} **{duration}**")
    for person in people:
        if person.get("away_seconds") is None:
            lines.append(f"• {person['name']}: brak danych")
    return "\n".join(lines)


def parse_polygon(coordinates: str) -> list[tuple[float, float]]:
    values = [float(part) for part in coordinates.split(",") if part.strip()]
    return list(zip(values[0::2], values[1::2]))


def point_in_polygon(x: float, y: float, polygon: list[tuple[float, float]]) -> bool:
    inside = False
    for i in range(len(polygon)):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % len(polygon)]
        if ((y1 > y) != (y2 > y)) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def collect_cameras(date_: date) -> dict | None:
    if not FRIGATE_URL:
        return None
    try:
        config = HTTP.get(f"{FRIGATE_URL}/api/config", timeout=20).json()
        cameras: dict[str, list[tuple[str, list[tuple[float, float]]]]] = {}
        for camera, camera_config in (config.get("cameras") or {}).items():
            zones = []
            for zone_name, zone in (camera_config.get("zones") or {}).items():
                objects = zone.get("objects") or []
                if objects and "person" not in objects:
                    continue
                polygon = parse_polygon(zone.get("coordinates", ""))
                if polygon:
                    zones.append((zone_name, polygon))
            if zones:
                cameras[camera] = zones

        if not cameras:
            logging.info("Frigate has no person zones")
            return None

        start = datetime.combine(date_, dtime.min, tzinfo=TZ)
        end = start + timedelta(days=1)
        events = HTTP.get(
            f"{FRIGATE_URL}/api/events",
            params={
                "label": "person",
                "after": int(start.timestamp()),
                "before": int(end.timestamp()),
                "limit": 3000,
                "include_thumbnails": 0,
            },
            timeout=40,
        ).json()

        counts: dict[str, int] = {}
        for event in events if isinstance(events, list) else []:
            camera = event.get("camera")
            if camera not in cameras:
                continue
            zone_names = event.get("zones") or []
            hit = any(name in {zone for zone, _ in cameras[camera]} for name in zone_names)
            if not hit:
                box = (event.get("data") or {}).get("box") or []
                if len(box) == 4:
                    x, y = float(box[0]), float(box[1])
                    hit = any(point_in_polygon(x, y, polygon) for _, polygon in cameras[camera])
            if hit:
                counts[camera] = counts.get(camera, 0) + 1

        return {
            "total": sum(counts.values()),
            "by_camera": counts,
            "zones": {camera: [name for name, _ in zones] for camera, zones in cameras.items()},
        }
    except Exception as exc:  # noqa: BLE001 - optional section
        logging.warning("Frigate collection failed: %s", sanitize_error(exc))
        return None


def collect_jellyfin(date_: date) -> dict | None:
    if not JELLYFIN_URL or not JELLYFIN_KEY:
        return None
    try:
        response = HTTP.get(
            f"{JELLYFIN_URL}/Items",
            headers={
                "Authorization": (
                    f'MediaBrowser Client="HomeDigest", Version="1.0", '
                    f'Token="{JELLYFIN_KEY}"'
                ),
                "Accept": "application/json",
            },
            params={
                "Recursive": "true",
                "IncludeItemTypes": "Movie,Episode",
                "SortBy": "DateCreated",
                "SortOrder": "Descending",
                "Limit": 100,
                "Fields": "DateCreated,SeriesName,ParentIndexNumber,IndexNumber,ProductionYear",
            },
            timeout=25,
        )
        response.raise_for_status()
        items = (response.json() or {}).get("Items", [])
        start = datetime.combine(date_ - timedelta(days=6), dtime.min, tzinfo=TZ)
        end = datetime.combine(date_ + timedelta(days=1), dtime.min, tzinfo=TZ)

        series: dict[str, dict] = {}
        movies: list[tuple[str, int | None]] = []
        episodes = 0
        for item in items:
            created_raw = item.get("DateCreated")
            if not created_raw:
                continue
            try:
                created = parse_dt(created_raw)
            except ValueError:
                continue
            if not (start <= created < end):
                continue
            if item.get("Type") == "Episode":
                name = item.get("SeriesName") or item.get("Name") or "Serial"
                season = item.get("ParentIndexNumber")
                entry = series.setdefault(name, {"count": 0, "seasons": {}})
                entry["count"] += 1
                episodes += 1
                if season is not None:
                    entry["seasons"][season] = entry["seasons"].get(season, 0) + 1
            elif item.get("Type") == "Movie":
                movies.append((item.get("Name") or "Film", item.get("ProductionYear")))

        entries = []
        for name, entry in series.items():
            season_text = ", ".join(
                f"S{season}: {count}" for season, count in sorted(entry["seasons"].items())
            )
            label = f"**{name}** — {entry['count']} odc."
            if season_text:
                label += f" ({season_text})"
            entries.append(label)
        for name, year in movies:
            entries.append(f"**{name}**" + (f" ({year})" if year else ""))

        total = episodes + len(movies)
        if not total:
            return {"total": 0, "episodes": 0, "movies": 0, "entries": []}
        if len(entries) > 5:
            extra = len(entries) - 5
            entries = entries[:5] + [f"+ {extra} więcej"]
        return {
            "total": total,
            "episodes": episodes,
            "movies": len(movies),
            "entries": entries,
        }
    except Exception as exc:  # noqa: BLE001 - optional section
        logging.warning("Jellyfin collection failed: %s", sanitize_error(exc))
        return None


def collect_trash() -> list[dict]:
    try:
        today = datetime.now(TZ).date()
        events = ha_get(
            f"/api/calendars/{TRASH_CALENDAR_ENTITY}",
            params={
                "start": today.isoformat(),
                "end": (today + timedelta(days=21)).isoformat(),
            },
            timeout=15,
        )
        result = []
        for event in events if isinstance(events, list) else []:
            start = (event.get("start") or {})
            raw = start.get("dateTime") or start.get("date")
            if not raw:
                continue
            result.append({"date": raw[:10], "summary": event.get("summary") or "Śmieci"})
        result.sort(key=lambda item: item["date"])
        return result[:2]
    except Exception as exc:  # noqa: BLE001 - optional section
        logging.warning("Trash calendar failed: %s", sanitize_error(exc))
        return []


def collect_plants() -> list[str]:
    try:
        states = ha_get("/api/states", timeout=30)
    except Exception as exc:  # noqa: BLE001 - optional section
        logging.warning("Plant states failed: %s", sanitize_error(exc))
        return []
    problems = []
    for state in states if isinstance(states, list) else []:
        if state.get("entity_id", "").startswith("plant.") and state.get("state") == "problem":
            problems.append(state.get("attributes", {}).get("friendly_name") or state["entity_id"])
    return problems


def collect_weather_forecast() -> dict:
    try:
        response = HTTP.post(
            f"{HA_URL}/api/services/weather/get_forecasts?return_response",
            headers={"Authorization": f"Bearer {HA_TOKEN}"},
            json={"entity_id": WEATHER_ENTITY, "type": "daily"},
            timeout=20,
        )
        response.raise_for_status()
        data = response.json() or {}
        forecasts = (
            (data.get("service_response") or {})
            .get(WEATHER_ENTITY, {})
            .get("forecast", [])
        )
        if not forecasts:
            return {}
        first = forecasts[0]
        return {
            "temp_high": round(float(first["temperature"]), 1)
            if first.get("temperature") is not None else None,
            "temp_low": round(float(first["templow"]), 1)
            if first.get("templow") is not None else None,
            "condition": WEATHER_PL.get(first.get("condition"), first.get("condition")),
        }
    except Exception as exc:  # noqa: BLE001 - optional section
        logging.warning("Weather forecast failed: %s", sanitize_error(exc))
        return {}


# ---------------------------------------------------------------------------
# Data collection
# ---------------------------------------------------------------------------

def collect(date_: date) -> dict:
    start = datetime.combine(date_ - timedelta(days=8), dtime.min, tzinfo=TZ)
    end = datetime.combine(date_ + timedelta(days=1), dtime.min, tzinfo=TZ)

    energy_rows = fetch_history(ENERGY_ENTITY, start, end)
    daily = build_daily_energy(energy_rows, date_ - timedelta(days=7), date_)
    series_days = [date_ - timedelta(days=offset) for offset in range(7, -1, -1)]
    series = [(day, daily.get(day)) for day in series_days]
    previous = [value for day, value in series[:-1] if value is not None]
    yesterday = daily.get(date_)

    power_rows = numeric_rows(fetch_history(
        POWER_ENTITY,
        datetime.combine(date_, dtime.min, tzinfo=TZ),
        datetime.combine(date_ + timedelta(days=1), dtime.min, tzinfo=TZ),
    ))
    peak = max(power_rows, key=lambda row: row[1]) if power_rows else None

    temp_rows = numeric_rows(fetch_history(
        TEMP_ENTITY,
        datetime.combine(date_, dtime.min, tzinfo=TZ),
        datetime.combine(date_ + timedelta(days=1), dtime.min, tzinfo=TZ),
    ))
    humidity_rows = numeric_rows(fetch_history(
        HUMIDITY_ENTITY,
        datetime.combine(date_, dtime.min, tzinfo=TZ),
        datetime.combine(date_ + timedelta(days=1), dtime.min, tzinfo=TZ),
    ))

    backup_raw = get_state(BACKUP_ENTITY)
    backup_status = get_state(BACKUP_STATUS_ENTITY)
    backup_dt = None
    backup_age_hours = None
    if backup_raw and backup_raw not in ("unknown", "unavailable"):
        try:
            backup_dt = parse_dt(backup_raw)
            backup_age_hours = round(
                (datetime.now(TZ) - backup_dt.astimezone(TZ)).total_seconds() / 3600, 1
            )
        except ValueError:
            pass

    temp_range = min_max(temp_rows)
    humidity_range = min_max(humidity_rows)
    median_previous = round(statistics.median(previous), 3) if previous else None

    weather = {}
    try:
        data = ha_get(f"/api/states/{WEATHER_ENTITY}", timeout=15)
        attrs = data.get("attributes", {})
        weather = {
            "condition": WEATHER_PL.get(data.get("state"), data.get("state")),
            "temp": round(float(attrs["temperature"]), 1)
            if attrs.get("temperature") is not None else None,
            "humidity": round(float(attrs["humidity"]), 0)
            if attrs.get("humidity") is not None else None,
            "wind": round(float(attrs["wind_speed"]), 1)
            if attrs.get("wind_speed") is not None else None,
        }
    except Exception as exc:  # noqa: BLE001 - weather is optional
        logging.info("Weather unavailable: %s", sanitize_error(exc))

    weather["forecast"] = collect_weather_forecast()
    people = collect_people(date_)
    cameras = collect_cameras(date_)
    jellyfin = collect_jellyfin(date_)
    trash = collect_trash()
    plants = collect_plants()

    logging.info(
        "Sections: cameras=%s people=%d jellyfin=%s trash=%d plants=%s",
        cameras.get("total") if cameras else None,
        len(people),
        jellyfin.get("total") if jellyfin else None,
        len(trash),
        plants,
    )

    return {
        "date": date_.isoformat(),
        "weekday": WEEKDAYS[date_.weekday()],
        "date_label": f"{date_.day} {MONTHS[date_.month - 1]} {date_.year}",
        "solar_kwh": round(yesterday, 3) if yesterday is not None else None,
        "solar_median_7d_kwh": median_previous,
        "solar_series": [
            {"date": day.isoformat(), "kwh": round(value, 3) if value is not None else None}
            for day, value in series
        ],
        "peak_kw": round(peak[1] / 1000, 3) if peak else None,
        "peak_time": peak[0].astimezone(TZ).strftime("%H:%M") if peak else None,
        "power_points": [
            {"t": dt.astimezone(TZ).isoformat(), "w": round(value, 1)}
            for dt, value in power_rows
        ],
        "temp_min": round(temp_range[0], 1) if temp_range else None,
        "temp_max": round(temp_range[1], 1) if temp_range else None,
        "humidity_min": round(humidity_range[0], 1) if humidity_range else None,
        "humidity_max": round(humidity_range[1], 1) if humidity_range else None,
        "backup_iso": backup_dt.astimezone(TZ).isoformat() if backup_dt else None,
        "backup_local": backup_dt.astimezone(TZ).strftime("%d.%m, %H:%M") if backup_dt else None,
        "backup_age_hours": backup_age_hours,
        "backup_status": backup_status or None,
        "weather": weather,
        "people": people,
        "cameras": cameras,
        "jellyfin": jellyfin,
        "trash": trash,
        "plants": plants,
        "energy_samples": len(energy_rows),
        "power_samples": len(power_rows),
        "temp_samples": len(temp_rows),
        "humidity_samples": len(humidity_rows),
    }


def public_stats(stats: dict) -> dict:
    """Stats sent to the model: aggregates only, no points or identifiers."""
    keys = (
        "date", "weekday", "date_label", "solar_kwh", "solar_median_7d_kwh",
        "peak_kw", "peak_time", "temp_min", "temp_max", "humidity_min",
        "humidity_max", "backup_age_hours", "solar_series",
    )
    return {key: stats.get(key) for key in keys}


# ---------------------------------------------------------------------------
# Chart
# ---------------------------------------------------------------------------

def make_chart_old(stats: dict, path: Path) -> None:
    green = "#2ecc71"
    orange = "#f39c12"
    red = "#e74c3c"
    bg = "#1e1f22"
    panel = "#26272b"
    text = "#e6e6e6"
    muted = "#a8a8ad"
    grid = "#3a3b40"

    plt.rcParams.update({
        "font.family": "DejaVu Sans",
        "text.color": text,
        "axes.labelcolor": text,
        "xtick.color": muted,
        "ytick.color": muted,
        "axes.edgecolor": grid,
    })

    fig = plt.figure(figsize=(12, 7.6), facecolor=bg)
    gs = fig.add_gridspec(2, 1, height_ratios=[2.15, 1], hspace=0.38,
                          left=0.075, right=0.97, top=0.86, bottom=0.11)
    ax1 = fig.add_subplot(gs[0], facecolor=panel)
    ax2 = fig.add_subplot(gs[1], facecolor=panel)

    # --- power curve -------------------------------------------------------
    points = stats.get("power_points") or []
    if points:
        # Plot in local wall-clock time so the axis matches the timestamps.
        times = [datetime.fromisoformat(p["t"]).replace(tzinfo=None) for p in points]
        values = [p["w"] / 1000 for p in points]
        ax1.plot(times, values, color=orange, linewidth=1.8)
        ax1.fill_between(times, values, color=orange, alpha=0.18)
        if stats.get("peak_kw") and stats.get("peak_time"):
            peak_dt = datetime.fromisoformat(f"{stats['date']}T{stats['peak_time']}:00")
            ax1.scatter([peak_dt], [stats["peak_kw"]], color=red, zorder=5, s=42)
            ax1.annotate(
                f"szczyt {pl_number(stats['peak_kw'])} kW\n{stats['peak_time']}",
                xy=(peak_dt, stats["peak_kw"]),
                xytext=(12, 18), textcoords="offset points",
                color=text, fontsize=10, fontweight="bold",
                arrowprops={"arrowstyle": "-", "color": red, "lw": 1},
            )
        day_start = datetime.combine(date.fromisoformat(stats["date"]), dtime.min)
        day_end = day_start + timedelta(days=1)
        active = [t for t, value in zip(times, values) if value > 0.01]
        if active:
            start_plot = max(day_start, min(active) - timedelta(minutes=30))
            end_plot = min(day_end, max(active) + timedelta(minutes=30))
        else:
            start_plot, end_plot = day_start, day_end
        ax1.set_xlim(start_plot, end_plot)
        ax1.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
        ax1.xaxis.set_major_locator(mdates.HourLocator(interval=2))
    else:
        ax1.text(0.5, 0.5, "Brak danych o mocy", ha="center", va="center",
                 transform=ax1.transAxes, color=muted, fontsize=13)

    ax1.set_ylabel("kW", fontsize=10)
    ax1.grid(axis="y", color=grid, linewidth=0.7, alpha=0.7)
    ax1.grid(axis="x", color=grid, linewidth=0.4, alpha=0.35)
    for spine in ax1.spines.values():
        spine.set_color(grid)
    ax1.text(0.012, 0.955, "Moc chwilowa", transform=ax1.transAxes,
             ha="left", va="top", color=muted, fontsize=10)

    # --- daily bars --------------------------------------------------------
    series = stats.get("solar_series") or []
    labels = []
    heights = []
    colors = []
    yesterday_iso = stats["date"]
    for item in series:
        day = date.fromisoformat(item["date"])
        labels.append(day.strftime("%d.%m"))
        value = item["kwh"]
        heights.append(value if value is not None else 0)
        colors.append(orange if item["date"] == yesterday_iso else "#5865f2")
    bars = ax2.bar(range(len(labels)), heights, color=colors, width=0.62)
    for bar, item in zip(bars, series):
        value = item["kwh"]
        if value is None:
            ax2.text(bar.get_x() + bar.get_width() / 2, 0.03, "brak",
                     ha="center", va="bottom", color=muted, fontsize=8)
        else:
            ax2.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.08,
                     pl_number(value, 1), ha="center", va="bottom",
                     color=text, fontsize=9)
    if stats.get("solar_median_7d_kwh") is not None:
        ax2.axhline(stats["solar_median_7d_kwh"], color=green, linestyle="--",
                    linewidth=1.2, alpha=0.85,
                    label=f"mediana 7 dni: {pl_number(stats['solar_median_7d_kwh'])} kWh")
        ax2.legend(loc="upper right", frameon=False, fontsize=8, labelcolor=muted)
    ax2.set_xticks(range(len(labels)))
    ax2.set_xticklabels(labels, fontsize=9)
    ax2.set_ylabel("kWh", fontsize=10)
    ax2.grid(axis="y", color=grid, linewidth=0.7, alpha=0.7)
    for spine in ax2.spines.values():
        spine.set_color(grid)
    ax2.text(0.012, 0.94, "Produkcja dzienna", transform=ax2.transAxes,
             ha="left", va="top", color=muted, fontsize=10)
    ax2.set_ylim(0, max(heights + [1]) * 1.35)

    fig.text(0.075, 0.94, "Produkcja fotowoltaiki", fontsize=20,
             fontweight="bold", color=text)
    subtitle = f"{stats['weekday'].capitalize()}, {stats['date_label']}"
    if stats.get("solar_kwh") is not None:
        subtitle += f"  ·  {pl_number(stats['solar_kwh'])} kWh"
    fig.text(0.075, 0.90, subtitle, fontsize=11, color=muted)
    fig.text(0.075, 0.035,
             "Home Assistant · dane lokalne · wykres wygenerowany automatycznie",
             fontsize=8, color=muted)

    fig.savefig(path, dpi=150, facecolor=bg, bbox_inches="tight")
    plt.close(fig)


def make_chart(stats: dict, path: Path) -> None:
    """Compact seven-day solar chart for the morning briefing."""
    green = "#2ecc71"
    orange = "#f39c12"
    blue = "#5865f2"
    bg = "#1e1f22"
    panel = "#26272b"
    text = "#e6e6e6"
    muted = "#a8a8ad"
    grid = "#3a3b40"

    plt.rcParams.update({
        "font.family": "DejaVu Sans",
        "text.color": text,
        "axes.labelcolor": text,
        "xtick.color": muted,
        "ytick.color": muted,
        "axes.edgecolor": grid,
    })

    fig, ax = plt.subplots(figsize=(10, 4.6), facecolor=bg)
    fig.subplots_adjust(left=0.09, right=0.97, top=0.78, bottom=0.16)
    ax.set_facecolor(panel)
    ax.set_axisbelow(True)

    series = (stats.get("solar_series") or [])[-7:]
    labels, heights, colors = [], [], []
    yesterday_iso = stats["date"]
    median = stats.get("solar_median_7d_kwh")
    for item in series:
        day = date.fromisoformat(item["date"])
        labels.append(day.strftime("%d.%m"))
        value = item["kwh"]
        heights.append(value if value is not None else 0)
        if item["date"] == yesterday_iso:
            colors.append(orange)
        elif median is not None and value is not None and value >= median:
            colors.append(green)
        else:
            colors.append(blue)

    bars = ax.bar(range(len(labels)), heights, color=colors, width=0.62)
    for bar, item in zip(bars, series):
        value = item["kwh"]
        if value is None:
            ax.text(bar.get_x() + bar.get_width() / 2, 0.04, "brak",
                    ha="center", va="bottom", color=muted, fontsize=8)
        else:
            ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.08,
                    pl_number(value, 1), ha="center", va="bottom",
                    color=text, fontsize=10)
    if median is not None:
        ax.axhline(median, color=green, linestyle="--", linewidth=1.2, alpha=0.85,
                   label=f"mediana 7 dni: {pl_number(median)} kWh")
        ax.legend(loc="upper right", frameon=False, fontsize=8, labelcolor=muted)
    ax.set_xticks(range(len(labels)))
    ax.set_xticklabels(labels, fontsize=10)
    ax.set_ylabel("kWh", fontsize=10)
    ax.set_ylim(0, max(heights + [1]) * 1.32)
    ax.grid(axis="y", color=grid, linewidth=0.7, alpha=0.7)
    for spine in ax.spines.values():
        spine.set_color(grid)

    fig.text(0.09, 0.90, "Fotowoltaika · ostatnie 7 dni", fontsize=18,
             fontweight="bold", color=text)
    subtitle = f"{stats['weekday'].capitalize()}, {stats['date_label']}"
    if stats.get("solar_kwh") is not None:
        subtitle += f"  ·  {pl_number(stats['solar_kwh'])} kWh"
    if median is not None:
        subtitle += f"  ·  mediana {pl_number(median)} kWh"
    fig.text(0.09, 0.845, subtitle, fontsize=10.5, color=muted)
    fig.text(0.09, 0.03, "Home Assistant · dane lokalne", fontsize=8, color=muted)

    fig.savefig(path, dpi=150, facecolor=bg, bbox_inches="tight")
    plt.close(fig)


# ---------------------------------------------------------------------------
# Recap
# ---------------------------------------------------------------------------

def fallback_recap(stats: dict) -> str:
    solar = stats.get("solar_kwh")
    median = stats.get("solar_median_7d_kwh")
    peak = stats.get("peak_kw")
    peak_time = stats.get("peak_time")

    if solar is None:
        return (
            "Brak danych o produkcji fotowoltaiki za wczoraj — sprawdź, czy licznik "
            "SolarEdge zapisuje odczyty. Pozostałe statystyki są w raporcie."
        )

    if median and median > 0:
        change = (solar - median) / median * 100
        if change >= 30:
            first = (
                f"Fotowoltaika wyprodukowała {pl_number(solar)} kWh, o "
                f"{pl_number(abs(change), 0)}% więcej niż mediana z ostatnich siedmiu dni."
            )
        elif change <= -30:
            first = (
                f"Fotowoltaika wyprodukowała {pl_number(solar)} kWh, o "
                f"{pl_number(abs(change), 0)}% mniej niż mediana z ostatnich siedmiu dni."
            )
        else:
            first = (
                f"Fotowoltaika wyprodukowała {pl_number(solar)} kWh, blisko mediany "
                "z ostatnich siedmiu dni."
            )
    else:
        first = f"Fotowoltaika wyprodukowała {pl_number(solar)} kWh."

    if peak is not None and peak_time:
        first += f" Szczyt {pl_number(peak)} kW wystąpił o {peak_time}."

    temp_min, temp_max = stats.get("temp_min"), stats.get("temp_max")
    if temp_min is not None and temp_max is not None:
        second = (
            f" W domu temperatura wahała się od {pl_number(temp_min, 1)} do "
            f"{pl_number(temp_max, 1)}°C."
        )
    else:
        second = ""

    return (first + second).strip()


NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?")


def allowed_numbers(stats: dict) -> set[str]:
    allowed: set[str] = set()
    values = [
        stats.get("solar_kwh"), stats.get("solar_median_7d_kwh"),
        stats.get("peak_kw"), stats.get("temp_min"), stats.get("temp_max"),
        stats.get("humidity_min"), stats.get("humidity_max"),
        stats.get("backup_age_hours"),
    ]
    if stats.get("solar_kwh") and stats.get("solar_median_7d_kwh"):
        values.append(stats["solar_kwh"] - stats["solar_median_7d_kwh"])
        values.append(abs(
            (stats["solar_kwh"] - stats["solar_median_7d_kwh"])
            / stats["solar_median_7d_kwh"] * 100
        ))
    for value in values:
        if value is None:
            continue
        for digits in range(0, 4):
            allowed.add(f"{float(value):.{digits}f}".replace(".", ","))
            allowed.add(f"{float(value):.{digits}f}")
    allowed.update(str(n) for n in range(0, 32))
    allowed.add(str(date.fromisoformat(stats["date"]).year))
    if stats.get("peak_time"):
        allowed.update(str(int(part)) for part in stats["peak_time"].split(":"))
    return allowed


def validate_recap(text: str, stats: dict) -> bool:
    text = (text or "").strip()
    if not (20 <= len(text) <= 500):
        return False
    lowered = text.lower()
    if any(bad in lowered for bad in ("przepraszam", "nie mogę", "nie mam dostępu", "błąd")):
        return False
    allowed = allowed_numbers(stats)
    for number in NUMBER_RE.findall(text):
        if number not in allowed and number.replace(",", ".") not in allowed:
            return False
    return True


def recap_prompt(stats: dict) -> str:
    payload = public_stats(stats)
    return (
        "Napisz po polsku dwa krótkie zdania podsumowujące wczorajszy dzień w domu. "
        "W pierwszym podaj produkcję fotowoltaiki z wczoraj i porównaj ją z medianą "
        "z ostatnich siedmiu dni, używając liczb z danych. Jeśli produkcja jest co "
        "najmniej dwukrotnie wyższa lub niższa od mediany, powiedz to wprost. W drugim "
        "opisz zakres temperatury w domu. Liczby podawaj z dokładnością do jednego "
        "miejsca po przecinku i z jednostkami (kWh, kW, °C). Nie komentuj kopii "
        "zapasowej, chyba że jej wiek przekracza 30 godzin. Korzystaj wyłącznie z "
        "podanych danych; nie dodawaj liczb ani faktów spoza danych. Bez list, bez "
        "nagłówków, bez emoji. Jeśli czegoś brakuje, pomiń to."
        "\n\nDANE:\n" + json.dumps(payload, ensure_ascii=False)
    )


def ask_go(stats: dict) -> str | None:
    if not GO_KEY:
        logging.info("No OpenCode Go key; trying local Ollama")
        return None

    prompt = recap_prompt(stats)
    body = {
        "model": GO_MODEL,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Jesteś zwięzłym asystentem domowym. Piszesz naturalną polszczyzną. "
                    "Nie wymyślasz danych."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        "max_tokens": 220,
        "temperature": 0.2,
        "reasoning_effort": "none",
    }
    headers = {
        "Authorization": f"Bearer {GO_KEY}",
        "Content-Type": "application/json",
        "User-Agent": "home-digest/1.0",
        "x-opencode-session": f"home-digest-{stats['date']}",
    }

    for attempt in range(1, 4):
        try:
            response = HTTP.post(GO_URL, json=body, headers=headers, timeout=75)
            if response.status_code == 429 or response.status_code >= 500:
                raise requests.HTTPError(f"HTTP {response.status_code}")
            response.raise_for_status()
            data = response.json()
            choice = (data.get("choices") or [{}])[0]
            content = ((choice.get("message") or {}).get("content") or "").strip()
            usage = data.get("usage") or {}
            billing = (usage.get("opencode") or {}).get("billing_source")
            logging.info(
                "Go recap: finish=%s chars=%d billing=%s",
                choice.get("finish_reason"), len(content), billing,
            )
            if content and validate_recap(content, stats):
                return re.sub(r"\s+", " ", content).strip()
            logging.warning("Go recap rejected or empty: %r", content[:200])
            return None
        except Exception as exc:  # noqa: BLE001 - fall back on any failure
            logging.warning("Go recap attempt %d failed: %s", attempt, sanitize_error(exc))
            if attempt < 3:
                time.sleep(5 * attempt)
    return None


def ask_ollama(stats: dict) -> str | None:
    """Local fallback when OpenCode Go is unavailable.

    The first request may take ~60 seconds while Ollama loads the model; later
    requests are much faster. Only aggregate stats are sent.
    """
    if not OLLAMA_URL or not OLLAMA_MODEL:
        return None

    prompt = recap_prompt(stats)
    body = {
        "model": OLLAMA_MODEL,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Jesteś zwięzłym asystentem domowym. Piszesz naturalną polszczyzną. "
                    "Nie wymyślasz danych."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        "stream": False,
        "options": {"temperature": 0.2, "num_predict": 220},
    }
    started = time.time()
    try:
        response = HTTP.post(f"{OLLAMA_URL}/api/chat", json=body, timeout=OLLAMA_TIMEOUT)
        response.raise_for_status()
        data = response.json()
        content = ((data.get("message") or {}).get("content") or "").strip()
        elapsed = time.time() - started
        logging.info(
            "Ollama recap: model=%s chars=%d elapsed=%.1fs eval_count=%s",
            OLLAMA_MODEL, len(content), elapsed, data.get("eval_count"),
        )
        if content and validate_recap(content, stats):
            return re.sub(r"\s+", " ", content).strip()
        logging.warning("Ollama recap rejected or empty: %r", content[:200])
    except Exception as exc:  # noqa: BLE001 - template is the final fallback
        logging.warning("Ollama recap failed: %s", sanitize_error(exc))
    return None


# ---------------------------------------------------------------------------
# Discord
# ---------------------------------------------------------------------------

def embed_color(stats: dict) -> int:
    solar = stats.get("solar_kwh")
    backup_age = stats.get("backup_age_hours")
    if backup_age is not None and backup_age > 48:
        return 0xE74C3C
    if solar is None:
        return 0xE74C3C
    if backup_age is not None and backup_age > 30:
        return 0xE67E22
    return 0x2ECC71


def build_embed_old(stats: dict, recap: str, preview: bool, ai_source: str = "go") -> dict:
    solar = stats.get("solar_kwh")
    median = stats.get("solar_median_7d_kwh")
    peak = stats.get("peak_kw")
    peak_time = stats.get("peak_time")
    temp_min, temp_max = stats.get("temp_min"), stats.get("temp_max")
    humidity_min, humidity_max = stats.get("humidity_min"), stats.get("humidity_max")
    backup_local = stats.get("backup_local")
    backup_age = stats.get("backup_age_hours")

    solar_lines = []
    if solar is not None:
        solar_lines.append(f"**{pl_number(solar)} kWh**")
    else:
        solar_lines.append("**brak danych**")
    if median is not None:
        solar_lines.append(f"mediana 7 dni: {pl_number(median)} kWh")
    if peak is not None and peak_time:
        solar_lines.append(f"szczyt: **{pl_number(peak)} kW** o {peak_time}")
    solar_value = " · ".join(solar_lines)

    if temp_min is not None and temp_max is not None:
        temp_value = f"**{pl_number(temp_min, 1)}–{pl_number(temp_max, 1)}°C**"
    else:
        temp_value = "**brak danych**"
    if humidity_min is not None and humidity_max is not None:
        temp_value += f"\nwilgotność: **{pl_number(humidity_min, 0)}–{pl_number(humidity_max, 0)}%**"

    if backup_local:
        backup_value = f"ostatnia udana: **{backup_local}**"
        if backup_age is not None:
            if backup_age > 48:
                backup_value += f"\n⚠️ **{pl_number(backup_age, 0)} h temu** — sprawdź"
            elif backup_age > 30:
                backup_value += f"\n**{pl_number(backup_age, 0)} h temu**"
            else:
                backup_value += f"\n**{pl_number(backup_age, 0)} h temu**"
    else:
        backup_value = "**brak danych** o ostatniej kopii"

    title = f"☀️ Dom i serwer · {stats['weekday']}, {stats['date_label']}"
    if preview:
        title = "🔎 PODGLĄD · " + title

    fields: list[dict] = []

    plants = stats.get("plants") or []
    if plants:
        fields.append({
            "name": "Wymaga uwagi",
            "value": "\n".join(f"🪴 **{name}** — problem" for name in plants),
            "inline": False,
        })

    fields.append({"name": "Fotowoltaika", "value": solar_value, "inline": False})
    fields.append({"name": "Komfort w domu", "value": temp_value, "inline": True})
    fields.append({"name": "Kopia Home Assistant", "value": backup_value, "inline": True})

    weather = stats.get("weather") or {}
    forecast = weather.get("forecast") or {}
    weather_lines = []
    if weather.get("temp") is not None:
        weather_lines.append(
            f"Teraz **{pl_number(weather['temp'], 1)}°C**, "
            f"{weather.get('condition') or '—'}"
        )
    if forecast.get("temp_high") is not None and forecast.get("temp_low") is not None:
        line = (
            f"Dziś **{pl_number(forecast['temp_high'], 1)} / "
            f"{pl_number(forecast['temp_low'], 1)}°C**"
        )
        if forecast["temp_low"] < 0:
            line += " · ⚠️ mróz"
        weather_lines.append(line)
    details = []
    if weather.get("wind") is not None:
        details.append(f"wiatr **{pl_number(weather['wind'], 1)} km/h**")
    if weather.get("humidity") is not None:
        details.append(f"wilgotność **{pl_number(weather['humidity'], 0)}%**")
    if details:
        weather_lines.append(" · ".join(details))
    if weather_lines:
        fields.append({"name": "Pogoda", "value": "\n".join(weather_lines), "inline": True})

    cameras = stats.get("cameras")
    if cameras is not None:
        total = cameras.get("total", 0)
        if total:
            breakdown = " · ".join(
                f"{camera}: {count}"
                for camera, count in sorted(cameras.get("by_camera", {}).items())
            )
            camera_value = f"**{total}** zdarzeń z osobą"
            if breakdown:
                camera_value += f"\n{breakdown}"
        else:
            camera_value = "Brak osób na posesji"
        fields.append({"name": "Osoby na posesji", "value": camera_value, "inline": True})

    people = stats.get("people") or []
    if people:
        fields.append({
            "name": "Poza domem (Google Maps)",
            "value": format_people(people),
            "inline": False,
        })

    jellyfin = stats.get("jellyfin") or {}
    if jellyfin.get("total"):
        fields.append({
            "name": "Nowe w Jellyfin (7 dni)",
            "value": "\n".join(jellyfin.get("entries") or []),
            "inline": False,
        })

    trash = stats.get("trash") or []
    if trash:
        trash_lines = []
        for item in trash:
            day = date.fromisoformat(item["date"])
            trash_lines.append(
                f"{day.strftime('%d.%m')} ({WEEKDAYS_SHORT[day.weekday()]}) — {item['summary']}"
            )
        fields.append({"name": "Śmieci", "value": "\n".join(trash_lines), "inline": True})

    footer = f"Home Assistant · {DIGEST_TIME}"
    if ai_source == "ollama":
        footer += " · AI: lokalny"
    elif ai_source == "template":
        footer += " · AI: szablon"
    if preview:
        footer += " · podgląd"

    return {
        "title": title,
        "description": recap,
        "color": embed_color(stats),
        "fields": fields,
        "footer": {"text": footer},
        "timestamp": datetime.now(TZ).isoformat(),
        "image": {"url": "attachment://chart.png"},
    }


def build_embed_onecolumn(stats: dict, recap: str, preview: bool, ai_source: str = "go") -> dict:
    report_day = date.fromisoformat(stats["date"]) + timedelta(days=1)
    title = (
        f"🏠 Poranny raport · {WEEKDAYS[report_day.weekday()]}, "
        f"{report_day.day} {MONTHS[report_day.month - 1]}"
    )
    if preview:
        title = "🔎 PODGLĄD · " + title

    lines: list[str] = []
    if recap:
        lines.append(f"> {recap}")
        lines.append("")

    today: list[str] = []
    weather = stats.get("weather") or {}
    forecast = weather.get("forecast") or {}
    if forecast.get("temp_low") is not None and forecast.get("temp_high") is not None:
        condition = forecast.get("condition") or weather.get("condition") or "—"
        line = (
            f"🌡️ **od {pl_number(forecast['temp_low'], 1)} do "
            f"{pl_number(forecast['temp_high'], 1)}°C** · {condition}"
        )
        if forecast["temp_low"] < 0:
            line += " · ⚠️ mróz"
        today.append(line)
    elif weather.get("temp") is not None:
        today.append(
            f"🌡️ **{pl_number(weather['temp'], 1)}°C**, "
            f"{weather.get('condition') or '—'}"
        )

    trash = stats.get("trash") or []
    if trash:
        parts = []
        for item in trash:
            day = date.fromisoformat(item["date"])
            parts.append(
                f"**{item['summary']}** {day.strftime('%d.%m')} "
                f"({WEEKDAYS_SHORT[day.weekday()]})"
            )
        today.append("🗑️ " + " · ".join(parts))

    plants = stats.get("plants") or []
    if plants:
        today.append("🪴 **Do sprawdzenia:** " + ", ".join(plants))

    backup_local = stats.get("backup_local")
    backup_age = stats.get("backup_age_hours")
    if backup_age is not None and backup_age > 30:
        today.append(
            f"💾 **Kopia HA:** {pl_number(backup_age, 0)} h temu — sprawdź"
        )
    elif not backup_local:
        today.append("💾 **Kopia HA:** brak danych")

    if today:
        lines.append("**Dziś**")
        lines.extend(today)
        lines.append("")

    lines.append("**Wczoraj**")
    solar = stats.get("solar_kwh")
    median = stats.get("solar_median_7d_kwh")
    peak = stats.get("peak_kw")
    peak_time = stats.get("peak_time")
    if solar is not None:
        solar_line = f"☀️ **{pl_number(solar)} kWh**"
        if median:
            ratio = solar / median
            if ratio >= 2:
                solar_line += f" · **ponad 2× mediany** ({pl_number(median)} kWh)"
            elif ratio <= 0.5:
                solar_line += f" · **poniżej 0,5× mediany** ({pl_number(median)} kWh)"
            else:
                solar_line += f" · mediana {pl_number(median)} kWh"
        if peak is not None and peak_time:
            solar_line += f" · szczyt **{pl_number(peak)} kW** o {peak_time}"
        lines.append(solar_line)
    else:
        lines.append("☀️ **Brak danych o produkcji**")

    temp_min, temp_max = stats.get("temp_min"), stats.get("temp_max")
    humidity_min, humidity_max = stats.get("humidity_min"), stats.get("humidity_max")
    if temp_min is not None and temp_max is not None:
        comfort_line = f"🌡️ **{pl_number(temp_min, 1)}–{pl_number(temp_max, 1)}°C**"
        if humidity_min is not None and humidity_max is not None:
            comfort_line += (
                f" · wilgotność **{pl_number(humidity_min, 0)}–"
                f"{pl_number(humidity_max, 0)}%**"
            )
        lines.append(comfort_line)

    cameras = stats.get("cameras")
    if cameras is not None:
        total = cameras.get("total", 0)
        if total:
            breakdown = ", ".join(
                f"{camera} {count}"
                for camera, count in sorted(
                    cameras.get("by_camera", {}).items(),
                    key=lambda item: -item[1],
                )
            )
            camera_line = f"📷 **{total}** zdarzeń z osobą na posesji"
            if breakdown:
                camera_line += f" · {breakdown}"
        else:
            camera_line = "📷 Brak osób na posesji"
        lines.append(camera_line)

    people_line = format_people(stats.get("people") or [])
    if people_line:
        lines.append(people_line)

    jellyfin = stats.get("jellyfin") or {}
    if jellyfin.get("total"):
        lines.append("")
        lines.append("**🎬 Nowe w Jellyfin · 7 dni**")
        lines.extend(jellyfin.get("entries") or [])

    description = "\n".join(lines).strip()

    footer_parts = [f"Home Assistant · {DIGEST_TIME}"]
    if backup_local and (backup_age is None or backup_age <= 30):
        footer_parts.append(f"Kopia HA {backup_local}")
    if ai_source == "ollama":
        footer_parts.append("AI: lokalny")
    elif ai_source == "template":
        footer_parts.append("AI: szablon")
    if preview:
        footer_parts.append("podgląd")

    return {
        "title": title,
        "description": description,
        "color": embed_color(stats),
        "footer": {"text": " · ".join(footer_parts)},
        "timestamp": datetime.now(TZ).isoformat(),
        "image": {"url": "attachment://chart.png"},
    }


def build_embed(stats: dict, recap: str, preview: bool, ai_source: str = "go") -> dict:
    report_day = date.fromisoformat(stats["date"]) + timedelta(days=1)
    title = (
        f"🏠 Poranny raport · {WEEKDAYS[report_day.weekday()]}, "
        f"{report_day.day} {MONTHS[report_day.month - 1]}"
    )
    if preview:
        title = "🔎 PODGLĄD · " + title

    fields: list[dict] = []

    # Today: forecast, trash, plant/backup warnings.
    today: list[str] = []
    weather = stats.get("weather") or {}
    forecast = weather.get("forecast") or {}
    if forecast.get("temp_low") is not None and forecast.get("temp_high") is not None:
        condition = forecast.get("condition") or weather.get("condition") or "—"
        line = (
            f"• 🌡️ od **{pl_number(forecast['temp_low'], 1)} do "
            f"{pl_number(forecast['temp_high'], 1)}°C** · {condition}"
        )
        if forecast["temp_low"] < 0:
            line += " · ⚠️ mróz"
        today.append(line)
    elif weather.get("temp") is not None:
        today.append(
            f"• 🌡️ **{pl_number(weather['temp'], 1)}°C**, "
            f"{weather.get('condition') or '—'}"
        )

    trash = stats.get("trash") or []
    if trash:
        parts = []
        for item in trash:
            day = date.fromisoformat(item["date"])
            parts.append(
                f"**{item['summary']}** {day.strftime('%d.%m')} "
                f"({WEEKDAYS_SHORT[day.weekday()]})"
            )
        today.append("• 🗑️ " + " · ".join(parts))

    plants = stats.get("plants") or []
    if plants:
        today.append("• 🪴 **Do sprawdzenia:** " + ", ".join(plants))

    backup_local = stats.get("backup_local")
    backup_age = stats.get("backup_age_hours")
    if backup_age is not None and backup_age > 30:
        today.append(
            f"• 💾 **Kopia HA:** {pl_number(backup_age, 0)} h temu — sprawdź"
        )
    elif not backup_local:
        today.append("• 💾 **Kopia HA:** brak danych")

    if today:
        fields.append({"name": "Dziś", "value": "\n".join(today), "inline": False})

    # Yesterday: solar.
    solar = stats.get("solar_kwh")
    median = stats.get("solar_median_7d_kwh")
    peak = stats.get("peak_kw")
    peak_time = stats.get("peak_time")
    solar_lines = []
    if solar is not None:
        solar_line = f"• **{pl_number(solar)} kWh**"
        if median:
            ratio = solar / median
            if ratio >= 2:
                solar_line += f" · **ponad 2× mediany** ({pl_number(median)} kWh)"
            elif ratio <= 0.5:
                solar_line += f" · **poniżej 0,5× mediany** ({pl_number(median)} kWh)"
            else:
                solar_line += f" · mediana {pl_number(median)} kWh"
        solar_lines.append(solar_line)
        if peak is not None and peak_time:
            solar_lines.append(f"• szczyt **{pl_number(peak)} kW** o {peak_time}")
    else:
        solar_lines.append("• **Brak danych o produkcji**")
    fields.append({
        "name": "Fotowoltaika · wczoraj",
        "value": "\n".join(solar_lines),
        "inline": False,
    })

    # Yesterday: comfort.
    temp_min, temp_max = stats.get("temp_min"), stats.get("temp_max")
    humidity_min, humidity_max = stats.get("humidity_min"), stats.get("humidity_max")
    comfort = []
    if temp_min is not None and temp_max is not None:
        comfort.append(
            f"• temperatura **{pl_number(temp_min, 1)}–{pl_number(temp_max, 1)}°C**"
        )
    if humidity_min is not None and humidity_max is not None:
        comfort.append(
            f"• wilgotność **{pl_number(humidity_min, 0)}–"
            f"{pl_number(humidity_max, 0)}%**"
        )
    if comfort:
        fields.append({
            "name": "Komfort · wczoraj",
            "value": "\n".join(comfort),
            "inline": False,
        })

    # Yesterday: person events in the property zones.
    cameras = stats.get("cameras")
    if cameras is not None:
        total = cameras.get("total", 0)
        camera_lines = [
            f"• **{total}** zdarzeń z osobą na posesji" if total else "• Brak osób na posesji"
        ]
        if total:
            breakdown = ", ".join(
                f"{camera} {count}"
                for camera, count in sorted(
                    cameras.get("by_camera", {}).items(),
                    key=lambda item: -item[1],
                )
            )
            if breakdown:
                camera_lines.append(f"• {breakdown}")
        fields.append({
            "name": "Kamery · wczoraj",
            "value": "\n".join(camera_lines),
            "inline": False,
        })

    # Yesterday: time away from home.
    people_value = format_people(stats.get("people") or [])
    if people_value:
        fields.append({
            "name": "Poza domem · wczoraj",
            "value": people_value,
            "inline": False,
        })

    # New media.
    jellyfin = stats.get("jellyfin") or {}
    if jellyfin.get("total"):
        entries = [f"• {entry}" for entry in jellyfin.get("entries") or []]
        fields.append({
            "name": "Nowe w Jellyfin · 7 dni",
            "value": "\n".join(entries),
            "inline": False,
        })

    footer_parts = [f"Home Assistant · {DIGEST_TIME}"]
    if backup_local and (backup_age is None or backup_age <= 30):
        footer_parts.append(f"Kopia HA {backup_local}")
    if ai_source == "ollama":
        footer_parts.append("AI: lokalny")
    elif ai_source == "template":
        footer_parts.append("AI: szablon")
    if preview:
        footer_parts.append("podgląd")

    return {
        "title": title,
        "description": recap,
        "color": embed_color(stats),
        "fields": fields,
        "footer": {"text": " · ".join(footer_parts)},
        "timestamp": datetime.now(TZ).isoformat(),
        "image": {"url": "attachment://chart.png"},
    }


def post_discord(embed: dict, chart_path: Path, preview: bool) -> str | None:
    if not WEBHOOK:
        raise RuntimeError("DIGEST_DISCORD_WEBHOOK_URL is not set")

    payload = {
        "username": "Home Digest (podgląd)" if preview else "Home Digest",
        "embeds": [embed],
        "allowed_mentions": {"parse": []},
    }
    if preview:
        payload["content"] = (
            "Podgląd nowego dziennego podsumowania. Liczby pochodzą z Home Assistant; "
            "to jeszcze nie jest wersja produkcyjna."
        )

    with chart_path.open("rb") as handle:
        response = HTTP.post(
            WEBHOOK + "?wait=true",
            data={"payload_json": json.dumps(payload, ensure_ascii=False)},
            files={"files[0]": ("chart.png", handle, "image/png")},
            timeout=60,
        )
    response.raise_for_status()
    data = response.json()
    logging.info(
        "Discord message %s embeds=%d attachments=%d",
        data.get("id"), len(data.get("embeds") or []), len(data.get("attachments") or []),
    )
    return data.get("id")


def notify_failure(message: str) -> None:
    message = sanitize_error(message)
    sent = False

    if FALLBACK_CHANNEL and HA_TOKEN:
        try:
            response = HTTP.post(
                f"{HA_URL}/api/services/notify/homeserver",
                headers={"Authorization": f"Bearer {HA_TOKEN}"},
                json={"message": message, "target": [FALLBACK_CHANNEL]},
                timeout=20,
            )
            response.raise_for_status()
            sent = True
        except Exception as exc:  # noqa: BLE001 - best effort only
            logging.warning("HA fallback notify failed: %s", sanitize_error(exc))

    if not sent and WEBHOOK:
        try:
            response = HTTP.post(
                WEBHOOK,
                json={
                    "username": "Home Digest",
                    "content": message[:1900],
                    "allowed_mentions": {"parse": []},
                },
                timeout=20,
            )
            response.raise_for_status()
        except Exception as exc:  # noqa: BLE001 - best effort only
            logging.warning("Webhook fallback notify failed: %s", sanitize_error(exc))


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

def load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text())
    except Exception:
        return {}


def save_state(state: dict) -> None:
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2))
    os.replace(tmp, STATE_PATH)


def touch_heartbeat() -> None:
    HEARTBEAT_PATH.write_text(datetime.now(TZ).isoformat())


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

def run(date_: date, preview: bool, dry_run: bool, no_ai: bool, force: bool) -> int:
    logging.info("Digest %s preview=%s dry_run=%s no_ai=%s", date_, preview, dry_run, no_ai)

    if not dry_run and not force:
        state = load_state()
        key = "last_preview_date" if preview else "last_posted_date"
        if state.get(key) == date_.isoformat():
            logging.info("Already posted for %s; skipping", date_)
            return 0

    stats = collect(date_)
    logging.info(
        "Solar %s kWh, median %s, peak %s kW %s, temp %s-%s, backup %s h",
        stats["solar_kwh"], stats["solar_median_7d_kwh"], stats["peak_kw"],
        stats["peak_time"], stats["temp_min"], stats["temp_max"], stats["backup_age_hours"],
    )

    chart_path = DATA_DIR / f"chart-{date_.isoformat()}{'-preview' if preview else ''}.png"
    make_chart(stats, chart_path)

    recap = None
    ai_source = "template"
    if not no_ai:
        recap = ask_go(stats)
        if recap:
            ai_source = "go"
        else:
            logging.info("OpenCode Go unavailable; trying local Ollama")
            recap = ask_ollama(stats)
            if recap:
                ai_source = "ollama"
    if not recap:
        recap = fallback_recap(stats)
        ai_source = "template"

    embed = build_embed(stats, recap, preview, ai_source)
    result = {
        "stats": public_stats(stats),
        "recap": recap,
        "ai_source": ai_source,
        "ai_used": ai_source in ("go", "ollama"),
        "embed": embed,
        "chart": str(chart_path),
    }
    (DATA_DIR / f"preview-{date_.isoformat()}.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2)
    )

    if dry_run:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    state = load_state()
    key = "last_preview_date" if preview else "last_posted_date"
    message_id = post_discord(embed, chart_path, preview)
    now = datetime.now(TZ).isoformat()
    state[key] = date_.isoformat()
    state["last_message_id"] = message_id
    state["last_posted_at"] = now
    state["last_status"] = "ok"
    state["last_error"] = None
    state["last_ai_source"] = ai_source
    save_state(state)
    logging.info("Posted %s for %s (message %s)", "preview" if preview else "digest", date_, message_id)
    return 0


def parse_time(value: str) -> dtime:
    hour, minute = value.split(":")
    return dtime(int(hour), int(minute))


def sleep_until(target: datetime) -> None:
    while True:
        remaining = (target - datetime.now(TZ)).total_seconds()
        if remaining <= 0:
            return
        touch_heartbeat()
        time.sleep(min(300, max(30, remaining)))


def loop() -> int:
    logging.info("Home digest loop starting at %s", datetime.now(TZ).isoformat())
    target_time = parse_time(DIGEST_TIME)

    while True:
        touch_heartbeat()
        now = datetime.now(TZ)
        digest_date = now.date() - timedelta(days=1)
        today_target = datetime.combine(now.date(), target_time, tzinfo=TZ)
        within_grace = today_target <= now <= today_target + timedelta(hours=2)
        state = load_state()
        already = state.get("last_posted_date") == digest_date.isoformat()

        if within_grace and not already:
            for attempt in range(1, 4):
                try:
                    run(digest_date, preview=PREVIEW, dry_run=False, no_ai=False, force=False)
                    break
                except Exception as exc:  # noqa: BLE001 - keep the service alive
                    safe = sanitize_error(exc)
                    logging.error(
                        "Digest run attempt %d failed (%s): %s",
                        attempt, type(exc).__name__, safe,
                    )
                    if attempt == 3:
                        notify_failure(f"⚠️ Digest nie został wysłany: {safe}")
                        state = load_state()
                        state["last_status"] = "error"
                        state["last_error"] = safe
                        save_state(state)
                    else:
                        time.sleep(600)
            # One attempt per day; wait for the next scheduled slot.
            now = datetime.now(TZ)
            next_target = datetime.combine(
                now.date() + timedelta(days=1), target_time, tzinfo=TZ
            )
        elif already or now >= today_target:
            next_target = datetime.combine(
                now.date() + timedelta(days=1), target_time, tzinfo=TZ
            )
        else:
            next_target = today_target

        logging.info("Next digest at %s", next_target.isoformat())
        sleep_until(next_target)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", help="YYYY-MM-DD; defaults to yesterday")
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-ai", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--loop", action="store_true")
    args = parser.parse_args()

    setup_logging()
    touch_heartbeat()

    if args.loop:
        return loop()

    date_ = (
        date.fromisoformat(args.date)
        if args.date
        else (datetime.now(TZ).date() - timedelta(days=1))
    )
    preview = args.preview or PREVIEW
    try:
        return run(date_, preview=preview, dry_run=args.dry_run, no_ai=args.no_ai, force=args.force)
    except Exception as exc:  # noqa: BLE001
        safe = sanitize_error(exc)
        logging.error("Digest failed (%s): %s", type(exc).__name__, safe)
        if not args.dry_run:
            notify_failure(f"⚠️ Digest nie został wysłany: {safe}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
