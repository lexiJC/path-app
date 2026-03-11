from __future__ import annotations

from datetime import datetime, timezone, timedelta

import pytest

from path_app.path_data import (
    _get_estimated_frequency,
    _estimate_next_trains,
    parse_razza_response,
    parse_panynj_response,
    TrainMessage,
)


# ── Frequency estimation ───────────────────────────────────────


def test_get_estimated_frequency_weekday_rush_morning() -> None:
    # Monday 8:00 AM Eastern = 13:00 UTC (not DST-sensitive for this test)
    from zoneinfo import ZoneInfo
    eastern = ZoneInfo("America/New_York")
    now = datetime(2025, 1, 6, 8, 0, 0, tzinfo=eastern)  # Monday 8am
    assert _get_estimated_frequency(now) == 360  # 6 min


def test_get_estimated_frequency_weekday_rush_afternoon() -> None:
    from zoneinfo import ZoneInfo
    eastern = ZoneInfo("America/New_York")
    now = datetime(2025, 1, 6, 17, 0, 0, tzinfo=eastern)  # Monday 5pm
    assert _get_estimated_frequency(now) == 360  # 6 min


def test_get_estimated_frequency_weekday_midday() -> None:
    from zoneinfo import ZoneInfo
    eastern = ZoneInfo("America/New_York")
    now = datetime(2025, 1, 6, 12, 0, 0, tzinfo=eastern)  # Monday noon
    assert _get_estimated_frequency(now) == 720  # 12 min


def test_get_estimated_frequency_overnight() -> None:
    from zoneinfo import ZoneInfo
    eastern = ZoneInfo("America/New_York")
    now = datetime(2025, 1, 6, 1, 0, 0, tzinfo=eastern)  # Monday 1am
    assert _get_estimated_frequency(now) == 2100  # 35 min


def test_get_estimated_frequency_weekend_day() -> None:
    from zoneinfo import ZoneInfo
    eastern = ZoneInfo("America/New_York")
    now = datetime(2025, 1, 4, 14, 0, 0, tzinfo=eastern)  # Saturday 2pm
    assert _get_estimated_frequency(now) == 600  # 10 min


def test_get_estimated_frequency_weekend_offpeak() -> None:
    from zoneinfo import ZoneInfo
    eastern = ZoneInfo("America/New_York")
    now = datetime(2025, 1, 4, 22, 0, 0, tzinfo=eastern)  # Saturday 10pm
    assert _get_estimated_frequency(now) == 1200  # 20 min


# ── Estimate padding ──────────────────────────────────────────


def test_estimate_fills_to_trains_per_line() -> None:
    real = [
        TrainMessage(time_str="5 min", seconds=300, color="#D93A30", estimated=False, status="")
    ]
    estimates = _estimate_next_trains(real, trains_per_line=3)
    assert len(estimates) == 2
    for est in estimates:
        assert est.estimated is True
        assert est.time_str.startswith("~")
        assert est.seconds > real[-1].seconds


def test_estimate_from_empty_train_list() -> None:
    estimates = _estimate_next_trains([], trains_per_line=3)
    assert len(estimates) == 3
    for est in estimates:
        assert est.estimated is True
        assert est.seconds > 0


def test_estimate_no_fill_when_full() -> None:
    real = [
        TrainMessage(time_str="3 min", seconds=180, color="#D93A30", estimated=False, status=""),
        TrainMessage(time_str="9 min", seconds=540, color="#D93A30", estimated=False, status=""),
        TrainMessage(time_str="15 min", seconds=900, color="#D93A30", estimated=False, status=""),
    ]
    estimates = _estimate_next_trains(real, trains_per_line=3)
    assert estimates == []


def test_estimate_rush_hour_math() -> None:
    """At rush hour (6 min freq), 1 train at 5 min → estimates at ~11 min and ~17 min."""
    from unittest.mock import patch
    from datetime import timezone

    # Patch _get_estimated_frequency to return rush-hour value
    with patch("path_app.path_data._get_estimated_frequency", return_value=360):
        real = [TrainMessage(time_str="5 min", seconds=300, color="#D93A30", estimated=False, status="")]
        estimates = _estimate_next_trains(real, trains_per_line=3)

    assert len(estimates) == 2
    assert estimates[0].seconds == 660   # 300 + 360
    assert estimates[0].time_str == "~11 min"
    assert estimates[1].seconds == 1020  # 660 + 360
    assert estimates[1].time_str == "~17 min"


# ── Razza parser ─────────────────────────────────────────────


def _future_iso(seconds: int) -> str:
    dt = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    return dt.isoformat()


def test_parse_razza_response_basic() -> None:
    payload = {
        "upcomingTrains": [
            {
                "projectedArrival": _future_iso(300),
                "headsign": "World Trade Center",
                "direction": "TO_NY",
                "lineColors": ["#D93A30"],
                "status": "ON_TIME",
                "route": "NWK_WTC",
                "routeDisplayName": "Newark - World Trade Center",
            }
        ]
    }
    result = parse_razza_response(payload, trains_per_line=3)
    assert result is not None
    assert result.source == "RAZZA"
    assert len(result.directions) == 1
    assert result.directions[0].direction == "TO_NY"
    dest = result.directions[0].destinations[0]
    assert dest.headsign == "World Trade Center"
    assert dest.color == "#D93A30"
    assert len(dest.trains) == 3  # 1 real + 2 estimated
    assert dest.trains[0].estimated is False
    assert dest.trains[1].estimated is True
    assert dest.trains[2].estimated is True


def test_parse_razza_response_empty_returns_none() -> None:
    result = parse_razza_response({"upcomingTrains": []}, trains_per_line=3)
    assert result is None


def test_parse_razza_response_skips_past_arrivals() -> None:
    payload = {
        "upcomingTrains": [
            {
                "projectedArrival": _future_iso(-60),  # already departed
                "headsign": "World Trade Center",
                "direction": "TO_NY",
                "lineColors": ["#D93A30"],
                "status": "ON_TIME",
            },
            {
                "projectedArrival": _future_iso(180),
                "headsign": "World Trade Center",
                "direction": "TO_NY",
                "lineColors": ["#D93A30"],
                "status": "ON_TIME",
            },
        ]
    }
    result = parse_razza_response(payload, trains_per_line=3)
    assert result is not None
    # Only 1 real train (past one skipped), padded to 3
    real_trains = [t for t in result.directions[0].destinations[0].trains if not t.estimated]
    assert len(real_trains) == 1


def test_parse_razza_response_delayed_chip() -> None:
    payload = {
        "upcomingTrains": [
            {
                "projectedArrival": _future_iso(600),
                "headsign": "33rd Street",
                "direction": "TO_NY",
                "lineColors": ["#FF9900"],
                "status": "DELAYED",
            }
        ]
    }
    result = parse_razza_response(payload, trains_per_line=3)
    assert result is not None
    assert result.directions[0].destinations[0].trains[0].time_str == "Delayed"


def test_parse_razza_response_now_chip() -> None:
    payload = {
        "upcomingTrains": [
            {
                "projectedArrival": _future_iso(30),
                "headsign": "World Trade Center",
                "direction": "TO_NY",
                "lineColors": ["#D93A30"],
                "status": "ARRIVING_NOW",
            }
        ]
    }
    result = parse_razza_response(payload, trains_per_line=3)
    assert result is not None
    assert result.directions[0].destinations[0].trains[0].time_str == "Now"


def test_parse_razza_response_groups_by_direction() -> None:
    payload = {
        "upcomingTrains": [
            {
                "projectedArrival": _future_iso(300),
                "headsign": "World Trade Center",
                "direction": "TO_NY",
                "lineColors": ["#D93A30"],
                "status": "ON_TIME",
            },
            {
                "projectedArrival": _future_iso(200),
                "headsign": "Newark",
                "direction": "TO_NJ",
                "lineColors": ["#D93A30"],
                "status": "ON_TIME",
            },
        ]
    }
    result = parse_razza_response(payload, trains_per_line=3)
    assert result is not None
    assert len(result.directions) == 2
    assert result.directions[0].direction == "TO_NY"
    assert result.directions[1].direction == "TO_NJ"


# ── PANYNJ parser ─────────────────────────────────────────────


def test_parse_panynj_response_basic() -> None:
    payload = {
        "results": [
            {
                "consideredStation": "GRV",
                "destinations": [
                    {
                        "label": "ToNY",
                        "messages": [
                            {
                                "secondsToArrival": 420,
                                "headSign": "World Trade Center",
                                "lineColor": "D93A30",
                                "arrivalTimeMessage": "7 min",
                            }
                        ],
                    }
                ],
            }
        ]
    }
    result = parse_panynj_response(payload, station_code="GRV", trains_per_line=3)
    assert result is not None
    assert result.source == "PANYNJ"
    assert result.directions[0].direction == "TO_NY"
    dest = result.directions[0].destinations[0]
    assert dest.color == "#D93A30"
    assert len(dest.trains) == 3  # 1 real + 2 estimated


def test_parse_panynj_response_direction_normalization() -> None:
    payload = {
        "results": [
            {
                "consideredStation": "GRV",
                "destinations": [
                    {
                        "label": "ToNJ",
                        "messages": [
                            {
                                "secondsToArrival": 300,
                                "headSign": "Journal Square",
                                "lineColor": "FF9900",
                                "arrivalTimeMessage": "5 min",
                            }
                        ],
                    }
                ],
            }
        ]
    }
    result = parse_panynj_response(payload, station_code="GRV", trains_per_line=3)
    assert result is not None
    assert result.directions[0].direction == "TO_NJ"


def test_parse_panynj_response_missing_station_returns_none() -> None:
    payload = {"results": [{"consideredStation": "HOB", "destinations": []}]}
    result = parse_panynj_response(payload, station_code="GRV", trains_per_line=3)
    assert result is None


def test_parse_panynj_response_now_chip() -> None:
    payload = {
        "results": [
            {
                "consideredStation": "GRV",
                "destinations": [
                    {
                        "label": "ToNY",
                        "messages": [
                            {
                                "secondsToArrival": 45,
                                "headSign": "World Trade Center",
                                "lineColor": "D93A30",
                                "arrivalTimeMessage": "Arriving",
                            }
                        ],
                    }
                ],
            }
        ]
    }
    result = parse_panynj_response(payload, station_code="GRV", trains_per_line=3)
    assert result is not None
    assert result.directions[0].destinations[0].trains[0].time_str == "Now"
