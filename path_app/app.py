from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import threading
import time
from datetime import datetime, timezone
from functools import wraps
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from flask import Flask, Response, jsonify, render_template, request

from .config import AppConfig, load_config
from .path_data import (
    DestinationLine,
    DirectionGroup,
    StationData,
    TrainMessage,
    parse_panynj_response,
    parse_razza_response,
)

try:
    from zoneinfo import ZoneInfo
except ImportError:
    from backports.zoneinfo import ZoneInfo  # type: ignore

_EASTERN = ZoneInfo("America/New_York")


def setup_logging(log_file: str) -> None:
    log_path = Path(log_file)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    fh = RotatingFileHandler(log_path, maxBytes=5 * 1024 * 1024, backupCount=3)
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(fh)
    root.addHandler(sh)


log = logging.getLogger(__name__)


def _serialize_train(t: TrainMessage) -> Dict[str, Any]:
    return {
        "time_str": t.time_str,
        "seconds": t.seconds,
        "color": t.color,
        "estimated": t.estimated,
        "status": t.status,
    }


def _serialize_destination(d: DestinationLine) -> Dict[str, Any]:
    return {
        "headsign": d.headsign,
        "color": d.color,
        "trains": [_serialize_train(t) for t in d.trains],
    }


def _serialize_direction(d: DirectionGroup) -> Dict[str, Any]:
    return {
        "direction": d.direction,
        "label": d.label,
        "destinations": [_serialize_destination(dest) for dest in d.destinations],
    }


def _hash_directions(directions: List[DirectionGroup]) -> str:
    data = json.dumps(
        [_serialize_direction(d) for d in directions], sort_keys=True
    )
    return hashlib.md5(data.encode()).hexdigest()


def _nearest_real_seconds(directions: List[DirectionGroup]) -> Optional[int]:
    nearest: Optional[int] = None
    for dg in directions:
        for dest in dg.destinations:
            for train in dest.trains:
                if not train.estimated:
                    if nearest is None or train.seconds < nearest:
                        nearest = train.seconds
    return nearest


class DashboardState:
    def __init__(self, cfg: AppConfig) -> None:
        self._lock = threading.RLock()
        self._cfg = cfg
        self._directions: List[DirectionGroup] = []
        self._source: str = ""
        self._last_fetched: Optional[datetime] = None
        self._last_updated_display: str = "\u2014"
        self._consecutive_failures: int = 0
        self._no_change_count: int = 0
        self._last_payload_hash: str = ""

    def update_data(self, station_data: StationData) -> None:
        with self._lock:
            new_hash = _hash_directions(station_data.directions)
            if new_hash == self._last_payload_hash:
                self._no_change_count += 1
            else:
                self._no_change_count = 0
                self._last_payload_hash = new_hash

            self._directions = station_data.directions
            self._source = station_data.source
            self._last_fetched = datetime.now(timezone.utc)
            self._consecutive_failures = 0

            now_et = self._last_fetched.astimezone(_EASTERN)
            # %-I is Linux-specific (no leading zero); use %I and lstrip on Windows
            self._last_updated_display = now_et.strftime("%-I:%M:%S %p ET")

    def mark_failure(self) -> None:
        with self._lock:
            self._consecutive_failures += 1

    @property
    def is_stale(self) -> bool:
        with self._lock:
            return self._is_stale_locked()

    def _is_stale_locked(self) -> bool:
        if not self._last_fetched:
            return True
        age = (datetime.now(timezone.utc) - self._last_fetched).total_seconds()

        # Adaptive TTL
        nearest = _nearest_real_seconds(self._directions)
        if nearest is not None and nearest < self._cfg.aggressive_threshold_seconds:
            ttl = self._cfg.ttl_aggressive_seconds
        else:
            ttl = self._cfg.ttl_seconds

        if age > ttl:
            return True
        if self._no_change_count >= self._cfg.stale_no_change_polls:
            return True
        if self._consecutive_failures >= self._cfg.stale_failure_polls:
            return True
        return False

    def get_api_response(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "is_live": not self._is_stale_locked(),
                "source": self._source,
                "last_updated": self._last_updated_display,
                "directions": [_serialize_direction(d) for d in self._directions],
            }


def _poll_interval(directions: List[DirectionGroup], cfg: AppConfig) -> float:
    nearest = _nearest_real_seconds(directions)
    if nearest is None:
        interval = float(cfg.poll_background_seconds)
    elif nearest < cfg.aggressive_threshold_seconds:
        interval = float(cfg.poll_aggressive_seconds)
    elif nearest < cfg.relaxed_threshold_seconds:
        interval = float(cfg.poll_baseline_seconds)
    else:
        interval = float(cfg.poll_relaxed_seconds)
    jitter = interval * cfg.jitter_ratio
    return interval + random.uniform(-jitter, jitter)


class Poller(threading.Thread):
    def __init__(self, state: DashboardState, cfg: AppConfig) -> None:
        super().__init__(daemon=True, name="path-poller")
        self._state = state
        self._cfg = cfg
        self._failure_count = 0

    def run(self) -> None:
        while True:
            try:
                station_data = self._fetch()
                if station_data is not None:
                    self._state.update_data(station_data)
                    self._failure_count = 0
                    interval = _poll_interval(station_data.directions, self._cfg)
                    log.info(
                        "Fetched from %s; next poll in %.1fs", station_data.source, interval
                    )
                    time.sleep(interval)
                else:
                    self._on_failure()
            except Exception:
                log.exception("Unexpected error in poller")
                self._on_failure()

    def _fetch(self) -> Optional[StationData]:
        # Try Razza first
        try:
            resp = requests.get(
                self._cfg.razza_realtime_url,
                timeout=self._cfg.api_timeout,
            )
            resp.raise_for_status()
            data = parse_razza_response(resp.json(), self._cfg.trains_per_line)
            if data is not None:
                return data
            log.info("Razza returned empty response; falling back to PANYNJ")
        except Exception as exc:
            log.warning("Razza fetch failed: %s; falling back to PANYNJ", exc)

        # Fallback: PANYNJ
        try:
            resp = requests.get(
                self._cfg.panynj_api_url,
                timeout=self._cfg.api_timeout,
            )
            resp.raise_for_status()
            data = parse_panynj_response(
                resp.json(), self._cfg.station, self._cfg.trains_per_line
            )
            if data is not None:
                return data
            log.warning("PANYNJ returned no data for station %s", self._cfg.station)
        except Exception as exc:
            log.warning("PANYNJ fetch failed: %s", exc)

        return None

    def _on_failure(self) -> None:
        self._state.mark_failure()
        backoff = min(5 * (2 ** self._failure_count), 60)
        self._failure_count += 1
        log.info("Backing off for %ds after failure #%d", backoff, self._failure_count)
        time.sleep(backoff)


def _require_auth(f: Any) -> Any:
    @wraps(f)
    def decorated(*args: Any, **kwargs: Any) -> Any:
        user = os.environ.get("DASHBOARD_USER", "")
        pw = os.environ.get("DASHBOARD_PASS", "")
        if user and pw:
            auth = request.authorization
            if not auth or auth.username != user or auth.password != pw:
                return Response(
                    "Authentication required.",
                    401,
                    {"WWW-Authenticate": 'Basic realm="PATH Dashboard"'},
                )
        return f(*args, **kwargs)
    return decorated


def create_app(state: DashboardState) -> Flask:
    app = Flask(__name__, template_folder="../templates")

    @app.route("/")
    @_require_auth
    def index() -> str:
        return render_template("index.html", initial_data=state.get_api_response())

    @app.route("/api/arrivals")
    @_require_auth
    def api_arrivals() -> Response:
        return jsonify(state.get_api_response())

    return app


def main() -> None:
    cfg = load_config()
    setup_logging(cfg.log_file)
    log.info(
        "Starting PATH dashboard for station %s (%s)",
        cfg.station,
        cfg.razza_station_name,
    )
    state = DashboardState(cfg)
    poller = Poller(state, cfg)
    poller.start()
    app = create_app(state)
    app.run(host=cfg.host, port=cfg.port, debug=cfg.debug, use_reloader=False)


__all__ = ["main", "create_app", "DashboardState", "Poller"]
