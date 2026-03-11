from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict


STATION_CODES: Dict[str, str] = {
    "GRV": "grove_street",
    "HOB": "hoboken",
    "JSQ": "journal_square",
    "NWK": "newark",
    "EWR": "newark_airport",
    "HAR": "harrison",
    "KLS": "kearny",
    "SEC": "secaucus_upper_level",
    "WTC": "world_trade_center",
    "CHR": "christopher_street",
    "09S": "ninth_street",
    "14S": "fourteenth_street",
    "23S": "twenty_third_street",
    "33S": "thirty_third_street",
}

DEFAULT_CONFIG: Dict[str, Any] = {
    "station": "GRV",
    "razza_api_url": "https://path.api.razza.dev/v1/stations/{station}/realtime",
    "panynj_api_url": "https://www.panynj.gov/bin/portauthority/ridepath.json",
    "api_timeout": 5,
    "poll_baseline_seconds": 30,
    "poll_aggressive_seconds": 15,
    "poll_relaxed_seconds": 90,
    "poll_background_seconds": 300,
    "aggressive_threshold_seconds": 300,
    "relaxed_threshold_seconds": 900,
    "jitter_ratio": 0.1,
    "ttl_seconds": 45,
    "ttl_aggressive_seconds": 20,
    "stale_no_change_polls": 3,
    "stale_failure_polls": 3,
    "stale_after_seconds": 120,
    "max_cards": 10,
    "trains_per_line": 3,
    "host": "127.0.0.1",
    "port": 5000,
    "debug": False,
    "log_file": "logs/path-dashboard.log",
}


@dataclass
class AppConfig:
    station: str
    razza_api_url: str
    panynj_api_url: str
    api_timeout: int
    poll_baseline_seconds: int
    poll_aggressive_seconds: int
    poll_relaxed_seconds: int
    poll_background_seconds: int
    aggressive_threshold_seconds: int
    relaxed_threshold_seconds: int
    jitter_ratio: float
    ttl_seconds: int
    ttl_aggressive_seconds: int
    stale_no_change_polls: int
    stale_failure_polls: int
    stale_after_seconds: int
    max_cards: int
    trains_per_line: int
    host: str
    port: int
    debug: bool
    log_file: str

    @property
    def razza_station_name(self) -> str:
        return STATION_CODES.get(self.station, self.station.lower())

    @property
    def razza_realtime_url(self) -> str:
        return self.razza_api_url.format(station=self.razza_station_name)


def _merge_with_defaults(raw: Dict[str, Any]) -> Dict[str, Any]:
    merged = DEFAULT_CONFIG.copy()
    merged.update({k: v for k, v in raw.items() if v is not None})
    return merged


def load_config(path: Path | None = None) -> AppConfig:
    config_path = path or Path("config.json")
    if not config_path.exists():
        config_path.write_text(json.dumps(DEFAULT_CONFIG, indent=2))
        data: Dict[str, Any] = DEFAULT_CONFIG
    else:
        try:
            data = json.loads(config_path.read_text())
        except json.JSONDecodeError:
            data = DEFAULT_CONFIG
    merged = _merge_with_defaults(data)
    return AppConfig(
        station=str(merged["station"]),
        razza_api_url=str(merged["razza_api_url"]),
        panynj_api_url=str(merged["panynj_api_url"]),
        api_timeout=int(merged["api_timeout"]),
        poll_baseline_seconds=int(merged["poll_baseline_seconds"]),
        poll_aggressive_seconds=int(merged["poll_aggressive_seconds"]),
        poll_relaxed_seconds=int(merged["poll_relaxed_seconds"]),
        poll_background_seconds=int(merged["poll_background_seconds"]),
        aggressive_threshold_seconds=int(merged["aggressive_threshold_seconds"]),
        relaxed_threshold_seconds=int(merged["relaxed_threshold_seconds"]),
        jitter_ratio=float(merged["jitter_ratio"]),
        ttl_seconds=int(merged["ttl_seconds"]),
        ttl_aggressive_seconds=int(merged["ttl_aggressive_seconds"]),
        stale_no_change_polls=int(merged["stale_no_change_polls"]),
        stale_failure_polls=int(merged["stale_failure_polls"]),
        stale_after_seconds=int(merged["stale_after_seconds"]),
        max_cards=int(merged["max_cards"]),
        trains_per_line=int(merged["trains_per_line"]),
        host=str(merged["host"]),
        port=int(merged["port"]),
        debug=bool(merged["debug"]),
        log_file=str(merged["log_file"]),
    )


__all__ = ["AppConfig", "DEFAULT_CONFIG", "STATION_CODES", "load_config"]
