"""Optional, bounded HTTPS lookups. Imported only in --popularity mode."""

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from http.client import HTTPException, HTTPSConnection
from pathlib import Path

from .ranking import Candidate, Signals

PYPI = "pypi.org"
STATS = "pypistats.org"
MAX_BYTES = 16 * 1024 * 1024


def request(host: str, name: str) -> dict:
    path = f"/pypi/{name}/json" if host == PYPI else f"/api/packages/{name}/recent"
    conn = HTTPSConnection(host, timeout=4)
    try:
        conn.request(
            "GET",
            path,
            headers={
                "User-Agent": "depkiller/0.1 (+https://github.com/chirale/depkiller)",
                "Accept": "application/json",
            },
        )
        response = conn.getresponse()
        if response.status != 200:
            raise HTTPException(f"HTTP {response.status}")
        data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("response too large")
        return json.loads(data)
    finally:
        conn.close()


def project_data(payload: dict) -> dict:
    info = payload.get("info") or {}
    summary = info.get("summary") or info.get("description")
    text = " ".join(summary.split())[:180] if isinstance(summary, str) else ""
    dates = []
    for file in payload.get("urls") or []:
        if not isinstance(file, dict) or file.get("yanked"):
            continue
        stamp = file.get("upload_time_iso_8601") or file.get("upload_time")
        if isinstance(stamp, str):
            try:
                dates.append(date.fromisoformat(stamp[:10]))
            except ValueError:
                continue
    return {"summary": text, "released": min(dates).isoformat() if dates else None}


def download_data(payload: dict) -> dict:
    count = payload["data"]["last_month"]
    if type(count) is not int or count < 0:
        raise ValueError("invalid download count")
    return {"downloads": count}


def cached(path: Path) -> dict | None:
    try:
        if 0 <= time.time() - path.stat().st_mtime < 86_400:
            record = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(record, dict):
                return record
    except OSError, ValueError:
        pass
    return None


def lookup(host: str, names: list[str], cache: Path) -> dict[str, dict]:
    records = {}
    stopped = False
    failure = ""
    for name in names:
        path = cache / f"{host}-{name}.json"
        if (record := cached(path)) is not None:
            records[name] = record
            continue
        if stopped:
            continue
        try:
            payload = request(host, name)
            record = project_data(payload) if host == PYPI else download_data(payload)
        except (
            OSError,
            HTTPException,
            KeyError,
            ValueError,
            TypeError,
            AttributeError,
            RecursionError,
        ) as error:
            failure = str(error) if isinstance(error, HTTPException) else type(error).__name__
            # Avoid repeated timeouts or sending more requests after rate limiting.
            stopped = isinstance(error, OSError) or failure == "HTTP 429"
            continue
        records[name] = record
        try:
            cache.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(record), encoding="utf-8")
        except OSError:
            pass
    if failure:
        print(f"{host}: {len(names) - len(records)} unavailable ({failure})", file=sys.stderr)
    return records


def enrich(candidates: list[Candidate]) -> None:
    if not candidates:
        return
    base = os.getenv("XDG_CACHE_HOME") or os.getenv("LOCALAPPDATA")
    cache = (Path(base) if base else Path.home() / ".cache") / "depkiller"
    names = [c.usage.name for c in candidates]
    # One sequential queue per service. Both services can progress independently.
    with ThreadPoolExecutor(max_workers=2) as pool:
        pypi = pool.submit(lookup, PYPI, names, cache)
        stats = pool.submit(lookup, STATS, names, cache)
        projects, counts = pypi.result(), stats.result()

    today = datetime.now(UTC).date()
    for candidate in candidates:
        name = candidate.usage.name
        info = projects.get(name, {})
        try:
            age = (today - date.fromisoformat(info["released"])).days
            if age < 0:
                age = None
        except KeyError, TypeError, ValueError:
            age = None
        downloads = counts.get(name, {}).get("downloads")
        summary = info.get("summary")
        candidate.signals = Signals(
            summary if isinstance(summary, str) else "",
            downloads if type(downloads) is int and downloads >= 0 else None,
            age,
        )
