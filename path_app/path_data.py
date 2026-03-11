from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo


ARRIVAL_LEAD_SECONDS = 0
MIN_SECONDS_TO_SHOW = 0

_EASTERN = ZoneInfo("America/New_York")


@dataclass
class TrainMessage:
    time_str: str
    seconds: int
    color: str
    estimated: bool
    status: str


@dataclass
class DestinationLine:
    headsign: str
    color: str
    trains: List[TrainMessage] = field(default_factory=list)


@dataclass
class DirectionGroup:
    direction: str
    label: str
    destinations: List[DestinationLine] = field(default_factory=list)


@dataclass
class StationData:
    directions: List[DirectionGroup]
    source: str
    last_fetched: datetime


def _get_estimated_frequency(now: datetime) -> int:
    now_et = now.astimezone(_EASTERN)
    h = now_et.hour + now_et.minute / 60.0
    is_weekend = now_et.weekday() >= 5

    if is_weekend:
        if 10.0 <= h < 21.0:
            return 600   # 10 min
        return 1200      # 20 min

    # Weekday
    rush = (7.0 <= h < 9.0) or (16.5 <= h < 19.0)
    if rush:
        return 360       # 6 min
    if 9.0 <= h < 16.5:
        return 720       # 12 min midday
    if 19.0 <= h < 23.0:
        return 720       # 12 min evening
    return 2100          # 35 min overnight


def _estimate_next_trains(
    trains: List[TrainMessage], trains_per_line: int
) -> List[TrainMessage]:
    freq = _get_estimated_frequency(datetime.now(timezone.utc))
    needed = trains_per_line - len(trains)
    if needed <= 0:
        return []

    last_seconds = trains[-1].seconds if trains else 0
    estimates: List[TrainMessage] = []
    for _ in range(needed):
        last_seconds += freq
        minutes = last_seconds // 60
        estimates.append(
            TrainMessage(
                time_str=f"~{minutes} min",
                seconds=last_seconds,
                color="#999999",
                estimated=True,
                status="",
            )
        )
    return estimates


def _normalize_hex_color(raw: str) -> str:
    value = raw.strip().lstrip("#")
    if not value:
        return "#999999"
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    return f"#{value.upper()}"


def _build_directions(
    messages: List[Dict[str, Any]], trains_per_line: int
) -> List[DirectionGroup]:
    direction_order = ["TO_NY", "TO_NJ"]
    direction_labels = {
        "TO_NY": "\u2192 TO NEW YORK",
        "TO_NJ": "\u2190 TO NEW JERSEY",
    }

    # Collect destinations per direction, preserving insertion order
    buckets: Dict[str, Dict[str, List[Dict[str, Any]]]] = {
        "TO_NY": {},
        "TO_NJ": {},
    }
    for msg in messages:
        direction = msg.get("direction", "")
        if direction not in buckets:
            continue
        headsign = msg.get("headsign", "")
        buckets[direction].setdefault(headsign, []).append(msg)

    groups: List[DirectionGroup] = []
    for direction in direction_order:
        headsign_map = buckets[direction]
        if not headsign_map:
            continue
        destinations: List[DestinationLine] = []
        for headsign, msgs in headsign_map.items():
            # Build real trains, sorted by seconds
            real_trains = sorted(
                [
                    TrainMessage(
                        time_str=m["time_str"],
                        seconds=m["seconds"],
                        color=m["color"],
                        estimated=False,
                        status=m.get("status", ""),
                    )
                    for m in msgs
                ],
                key=lambda t: t.seconds,
            )[:trains_per_line]

            # Determine destination color from first real train
            dest_color = real_trains[0].color if real_trains else "#999999"

            # Pad with estimates
            estimates = _estimate_next_trains(real_trains, trains_per_line)
            for est in estimates:
                est.color = dest_color

            destinations.append(
                DestinationLine(
                    headsign=headsign,
                    color=dest_color,
                    trains=real_trains + estimates,
                )
            )
        groups.append(
            DirectionGroup(
                direction=direction,
                label=direction_labels[direction],
                destinations=destinations,
            )
        )
    return groups


def parse_razza_response(
    payload: Dict[str, Any], trains_per_line: int
) -> Optional[StationData]:
    upcoming = payload.get("upcomingTrains", [])
    if not upcoming:
        return None

    now_utc = datetime.now(timezone.utc)
    messages: List[Dict[str, Any]] = []

    for train in upcoming:
        try:
            projected = train.get("projectedArrival", "")
            arrival_dt = datetime.fromisoformat(projected)
            if arrival_dt.tzinfo is None:
                arrival_dt = arrival_dt.replace(tzinfo=timezone.utc)
            seconds = int((arrival_dt - now_utc).total_seconds())
        except (ValueError, TypeError):
            continue

        if seconds < 0:
            continue

        status = str(train.get("status", ""))
        if status == "DELAYED":
            time_str = "Delayed"
        elif seconds < 60:
            time_str = "Now"
        else:
            time_str = f"{seconds // 60} min"

        line_colors: Any = train.get("lineColors", [])
        if isinstance(line_colors, list) and line_colors:
            raw_color = str(line_colors[0])
        elif isinstance(line_colors, str):
            raw_color = line_colors
        else:
            raw_color = ""
        color = _normalize_hex_color(raw_color)

        messages.append(
            {
                "direction": str(train.get("direction", "")),
                "headsign": str(train.get("headsign", "")),
                "seconds": seconds,
                "time_str": time_str,
                "color": color,
                "status": status,
                "estimated": False,
            }
        )

    directions = _build_directions(messages, trains_per_line)
    return StationData(
        directions=directions,
        source="RAZZA",
        last_fetched=now_utc,
    )


_DIRECTION_MAP = {
    "ToNY": "TO_NY",
    "ToNJ": "TO_NJ",
}


def parse_panynj_response(
    payload: Dict[str, Any], station_code: str, trains_per_line: int
) -> Optional[StationData]:
    results = payload.get("results", [])
    if not isinstance(results, list):
        return None

    station_entry = next(
        (e for e in results if e.get("consideredStation") == station_code),
        None,
    )
    if not station_entry:
        return None

    now_utc = datetime.now(timezone.utc)
    messages: List[Dict[str, Any]] = []

    for destination in station_entry.get("destinations", []):
        raw_label = str(destination.get("label", ""))
        direction = _DIRECTION_MAP.get(raw_label, raw_label)

        for msg in destination.get("messages", []):
            try:
                seconds = int(msg.get("secondsToArrival", 0))
            except (TypeError, ValueError):
                continue

            if seconds < MIN_SECONDS_TO_SHOW:
                continue

            headsign = str(msg.get("headSign", "")).strip()
            raw_color = str(msg.get("lineColor", "")).strip()
            color = _normalize_hex_color(raw_color)

            arrival_msg = str(msg.get("arrivalTimeMessage", "")).strip()
            if seconds < 60:
                time_str = "Now"
            elif arrival_msg:
                time_str = arrival_msg
            else:
                time_str = f"{seconds // 60} min"

            messages.append(
                {
                    "direction": direction,
                    "headsign": headsign,
                    "seconds": seconds,
                    "time_str": time_str,
                    "color": color,
                    "status": "",
                    "estimated": False,
                }
            )

    directions = _build_directions(messages, trains_per_line)
    return StationData(
        directions=directions,
        source="PANYNJ",
        last_fetched=now_utc,
    )


__all__ = [
    "TrainMessage",
    "DestinationLine",
    "DirectionGroup",
    "StationData",
    "parse_razza_response",
    "parse_panynj_response",
    "_get_estimated_frequency",
    "_estimate_next_trains",
]
