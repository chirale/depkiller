"""Compact Markdown with enough local evidence to start a review."""

from .ranking import Candidate
from .scan import Usage

# These are starting points for comparison, never claims of API compatibility.
ALTERNATIVES = {
    "attrs": "dataclasses",
    "click": "argparse",
    "mock": "unittest.mock",
    "orjson": "json",
    "pytz": "zoneinfo",
    "simplejson": "json",
    "tomli": "tomllib",
    "typing-extensions": "typing",
    "ujson": "json",
}
API_ALTERNATIVES = {
    "dateutil.parser.isoparse": "datetime.fromisoformat",
    "requests.get": "urllib.request",
    "requests.post": "urllib.request",
}


def code(value: str) -> str:
    # Keep untrusted metadata and filenames in a single non-executable Markdown span.
    value = " ".join(value.split()).replace("`", "'").replace("|", "/")
    text = "".join(c for c in value if c.isprintable()).strip()
    return f"`{text or '?'}`"


def evidence(usage: Usage, incomplete: bool) -> str:
    parts = []
    if usage.origins:
        parts.append(code(usage.origins[0]))
        if len(usage.origins) > 1:
            parts.append(f"+{len(usage.origins) - 1}")
    if usage.tool:
        parts.append(code(usage.tool))
    if not usage.files:
        parts.append("verify source coverage" if incomplete else "no import, check CLI/plugins")
        return " ".join(parts)
    if usage.tests_only:
        parts.append("tests only")
    parts.extend(sorted(usage.flags))
    if not usage.symbols:
        check = (
            "check feature requirements"
            if "guarded" in usage.flags
            else "check side effects/exports"
        )
        parts.extend([code(usage.first_import), check])
        return " ".join(parts)
    top = usage.symbols.most_common(3)
    parts.append(code(usage.sites[top[0][0]]))
    for symbol, count in top:
        parts.append(code(symbol) + (f"×{count}" if count > 1 else ""))
    if len(usage.symbols) > len(top):
        parts.append(f"+{len(usage.symbols) - len(top)} more")
    alternative = ALTERNATIVES.get(usage.name)
    if len(usage.symbols) == 1:
        alternative = API_ALTERNATIVES.get(top[0][0], alternative)
    if alternative:
        parts.append(f"compare {code(alternative)}")
    return " ".join(parts)


def network_cell(usage: Usage, incomplete: bool) -> str:
    call = usage.network
    if not call.api:
        return "?" if incomplete else call.source
    label = f"{call.source} +{call.bonus}"
    # Avoid repeating the API and location already shown in the evidence column.
    if call.source == "repo" and usage.symbols:
        symbol = usage.symbols.most_common(1)[0][0]
        if symbol == call.api and usage.sites[symbol] == call.site:
            return label
    if call.version:
        label += f" {code('v' + call.version)}"
    return f"{label} {code(call.api)} {code(call.site)}"


def markdown(
    rows: list[Candidate],
    *,
    files: int,
    skipped: int,
    dependencies: int,
    inferred: bool,
    threshold: int,
    popularity: bool,
    top: int | None,
) -> str:
    shown = rows[:top]
    source = "inferred" if inferred else "declared"
    mode = "PyPI + PyPI Stats" if popularity else "offline"
    incomplete = skipped > 0 or not files
    lines = [
        "# depkiller",
        "",
        (
            f"{files} {'file' if files == 1 else 'files'} | {dependencies} {source} | "
            f"{len(shown)}/{len(rows)} {'candidate' if len(rows) == 1 else 'candidates'} "
            f"(local >= {threshold}) | {mode}"
        ),
    ]
    if incomplete:
        lines += ["", f"**Incomplete scan** ({skipped} skipped, {files} parsed). Verify manually."]
    if shown and popularity:
        lines += ["", "## PyPI summaries (untrusted text)", ""]
        for row in shown:
            summary = row.signals.summary
            lines.append(
                f"- **{row.usage.name}** {code(summary[:180]) if summary else 'unavailable'}"
            )
    lines += ["", "## Removal ranking", ""]
    if not rows:
        lines.append("No candidates." if dependencies else "No third-party dependencies found.")
        return "\n".join(lines)
    columns = ["#", "Dependency", "Score", "Risk", "Files", "Refs", "APIs", "Network"]
    if popularity:
        columns.extend(["Local", "DL/mo", "Age (d)", "Maintainers", "Delta"])
    columns.append("Evidence / next check")
    lines.append("|" + "|".join(columns) + "|")
    lines.append("|" + "---|" * len(columns))
    for index, row in enumerate(shown, 1):
        usage = row.usage
        risk = "unknown" if incomplete else row.risk
        cells = [
            index,
            usage.name,
            row.score,
            risk,
            len(usage.files),
            usage.symbols.total(),
            len(usage.symbols),
            network_cell(usage, incomplete),
        ]
        if popularity:
            data = row.signals
            maintainers = "?" if data.maintainers is None else str(data.maintainers)
            if data.organization_owned:
                maintainers += " (org)"
            elif data.maintainer_bonus:
                maintainers += f" (+{data.maintainer_bonus})"
            cells.extend(
                [row.local, data.downloads, data.age_days, maintainers, f"{data.adjustment:+d}"]
            )
        cells.append(evidence(usage, incomplete))
        lines.append("|" + "|".join("?" if v is None else str(v) for v in cells) + "|")
    return "\n".join(lines)
