"""Optional, bounded HTTPS lookups. Imported only in --popularity mode."""

import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from tempfile import TemporaryDirectory

from .project import NAME, linked, normalize
from .ranking import Candidate, Signals

PYPI = "pypi.org"
STATS = "pypistats.org"
MAX_BYTES = 16 * 1024 * 1024
MAX_CACHE_BYTES = 8 * 1024  # Records include at most 180 escaped summary characters.


def valid_target(host: str, name: str) -> bool:
    return host in (PYPI, STATS) and bool(NAME.fullmatch(name)) and name == normalize(name)


def request(host: str, name: str) -> dict:
    if not valid_target(host, name):
        raise ValueError("invalid lookup target")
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


def maintainer_count(roles: object) -> int | None:
    """Count direct publishing accounts without retaining their usernames."""
    if not isinstance(roles, list):
        return None
    accounts = set()
    for entry in roles:
        # A partial roster could make a team look like a single maintainer.
        if not isinstance(entry, dict) or entry.get("role") not in ("Owner", "Maintainer"):
            return None
        user = entry.get("user")
        if not isinstance(user, str) or not user.strip():
            return None
        accounts.add(user.strip().casefold())
    return len(accounts)


def project_data(payload: dict) -> dict:
    info = payload.get("info") or {}
    text = ""
    for field in ("summary", "description"):
        summary = info.get(field)
        if isinstance(summary, str) and summary.strip():
            text = " ".join(summary.split())[:180]
            break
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
    ownership = payload.get("ownership")
    if not isinstance(ownership, dict):
        ownership = {}
    return {
        "summary": text,
        "released": min(dates).isoformat() if dates else None,
        "maintainers": maintainer_count(ownership.get("roles")),
        "organization_owned": ownership.get("organization") is not None,
    }


def valid_count(value: object) -> bool:
    return type(value) is int and value >= 0


def download_data(payload: dict) -> dict:
    count = payload["data"]["last_month"]
    if not valid_count(count):
        raise ValueError("invalid download count")
    return {"downloads": count}


def cached(path: Path, host: str) -> dict | None:
    try:
        if not path.is_file(follow_symlinks=False):
            return None
        if not 0 <= time.time() - path.stat().st_mtime < 86_400:
            return None
        with path.open("rb") as stream:
            data = stream.read(MAX_CACHE_BYTES + 1)
        if len(data) > MAX_CACHE_BYTES:
            return None
        record = json.loads(data)
        if host == STATS:
            return record if valid_count(record["downloads"]) else None
        # Refresh incomplete records, including those from before ownership data.
        if not isinstance(record["summary"], str) or len(record["summary"]) > 180:
            return None
        if record["released"] is not None:
            date.fromisoformat(record["released"])
        count = record["maintainers"]
        if count is not None and not valid_count(count):
            return None
        if type(record["organization_owned"]) is not bool:
            return None
        return record
    except OSError, KeyError, TypeError, ValueError, RecursionError:
        return None


def save(path: Path, record: dict) -> None:
    # A failed write must never truncate another process's record or a linked file.
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as folder:
        temporary = Path(folder) / "record.json"
        temporary.write_text(json.dumps(record), encoding="utf-8")
        temporary.replace(path)


def lookup(host: str, names: list[str], cache: Path | None) -> dict[str, dict]:
    if cache and linked(cache):
        cache = None
    records = {}
    stopped = False
    failure = ""
    for name in names:
        if not valid_target(host, name):
            raise ValueError("invalid lookup target")
        path = cache / f"{host}-{name}.json" if cache else None
        record = cached(path, host) if path else None
        if record is not None:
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
            failure = type(error).__name__
            if isinstance(error, HTTPException) and re.fullmatch(r"HTTP [0-9]{3}", str(error)):
                failure = str(error)
            # Avoid repeated timeouts or sending more requests after rate limiting.
            stopped = isinstance(error, OSError) or failure == "HTTP 429"
            continue
        records[name] = record
        if path and not linked(path):
            try:
                save(path, record)
            except OSError:
                pass
    if failure:
        print(f"{host}: {len(names) - len(records)} unavailable ({failure})", file=sys.stderr)
    return records


def cache_directory() -> Path | None:
    # Relative paths could place cache files in the repository under review.
    for key in ("XDG_CACHE_HOME", "LOCALAPPDATA"):
        base = os.getenv(key)
        if base and Path(base).is_absolute():
            return Path(base) / "depkiller"
    try:
        home = Path.home()
    except RuntimeError:
        return None
    return home / ".cache" / "depkiller" if home.is_absolute() else None


def enrich(candidates: list[Candidate]) -> None:
    if not candidates:
        return
    cache = cache_directory()
    # Multiple projects can display the same distribution.
    names = list(dict.fromkeys(c.usage.name for c in candidates))
    # One sequential queue per service. Both services can progress independently.
    with ThreadPoolExecutor(max_workers=2) as pool:
        pypi = pool.submit(lookup, PYPI, names, cache)
        stats = pool.submit(lookup, STATS, names, cache)
        projects, counts = pypi.result(), stats.result()

    today = datetime.now(UTC).date()
    for candidate in candidates:
        name = candidate.usage.name
        info = projects.get(name, {})
        released = info.get("released")
        age = (today - date.fromisoformat(released)).days if released else -1
        candidate.signals = Signals(
            summary=info.get("summary", ""),
            downloads=counts.get(name, {}).get("downloads"),
            age_days=age if age >= 0 else None,
            maintainers=info.get("maintainers"),
            organization_owned=info.get("organization_owned", False),
        )
