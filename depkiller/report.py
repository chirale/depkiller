"""Compact Markdown with enough local evidence to start a review."""

from .ranking import Candidate
from .scan import Usage

# Pair each comparison with behavior to verify before accepting a replacement.
JSON = ("json", "Compare return types, numeric precision, custom encoders and invalid input.")
HTTP = ("urllib.request", "Test timeouts, redirects, authentication, retries and HTTP errors.")
ALTERNATIVES = {
    "attrs": ("dataclasses", "Check validators, converters, defaults and equality."),
    "click": ("argparse", "Compare subcommands, help text, environment defaults and exit codes."),
    "mock": ("unittest.mock", "Run tests for patch targets, call assertions and async behavior."),
    "orjson": JSON,
    "pytz": ("zoneinfo", "Test ambiguous local times, DST transitions and time zone data."),
    "simplejson": JSON,
    "tomli": ("tomllib", "Confirm all targets run Python 3.11+. Test TOML syntax and errors."),
    "typing-extensions": ("typing", "Check each symbol on the oldest supported Python version."),
    "ujson": JSON,
}
API_ALTERNATIVES = {
    ("python-dateutil", "dateutil.parser.isoparse"): (
        "datetime.fromisoformat",
        "Compare accepted timestamps, offsets and invalid inputs across Python versions.",
    ),
    ("requests", "requests.get"): HTTP,
    ("requests", "requests.post"): HTTP,
}


def comparison(usage: Usage) -> tuple[str, str] | None:
    if not usage.symbols:
        return None
    if len(usage.symbols) == 1:
        key = (usage.name, next(iter(usage.symbols)))
        if key in API_ALTERNATIVES:
            return API_ALTERNATIVES[key]
    return ALTERNATIVES.get(usage.name)


def review_check(usage: Usage) -> str:
    """Choose one specific next check per row, prioritizing missing evidence."""
    if usage.tool:
        return "Find which CI or developer commands read this tool configuration."
    if usage.shared_import:
        return "Check platform markers and use `--map` for the provider in each environment."
    if not usage.files:
        return "Check entry points, plugins, scripts and CI before assuming it is unused."
    if "guarded" in usage.flags:
        return "Test the optional feature with and without this package, including the fallback."
    if "dynamic" in usage.flags or "wildcard" in usage.flags:
        return "Trace dynamically loaded names and exports to their consumers."
    if usage.tests_only:
        return "Check test collection and fixtures before changing test dependencies."
    if not usage.symbols:
        return "Check import-time registration, side effects and re-exports."
    if alternative := comparison(usage):
        return alternative[1]
    if usage.network.api:
        return "Trace the network path and test failures and timeouts with a local stub."
    return "Cover the observed APIs, including error cases, before changing their implementation."


def review_plan(shown: list[Candidate], incomplete: bool, inferred: bool) -> list[str]:
    lines = ["", "## Review plan", ""]
    if incomplete:
        return [*lines, "Resolve source coverage gaps and rerun before proposing changes."]
    if inferred:
        lines += ["Confirm each import maps to a direct dependency first.", ""]
    checks: dict[str, list[str]] = {}
    for row in shown:
        checks.setdefault(review_check(row.usage), []).append(f"**{row.usage.name}**")
    for check, names in checks.items():
        lines.append(f"- {', '.join(names)} — {check}")
    lines += [
        "",
        "Keep the library if the replacement would cost more to maintain.",
        "Compare test results and resolved dependencies before and after any change.",
    ]
    return lines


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
    if usage.shared_import:
        parts.append(f"shared import {code(usage.shared_import)}, check markers")
        if not usage.files:
            return " ".join(parts)
    if not usage.files:
        parts.append(
            "verify source coverage" if incomplete else "no import match, check CLI/plugins/aliases"
        )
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
    if not incomplete and (alternative := comparison(usage)):
        parts.append(f"compare {code(alternative[0])}")
    return " ".join(parts)


def network_cell(usage: Usage, incomplete: bool) -> str:
    call = usage.network
    if not call.api:
        return "?" if incomplete else call.source
    label = call.source
    # Avoid repeating the API and location already shown in the evidence column.
    if call.source == "repo" and usage.symbols:
        symbol = usage.symbols.most_common(1)[0][0]
        if symbol == call.api and usage.sites[symbol] == call.site:
            return label
    if call.version:
        label += f" {code('v' + call.version)}"
    return f"{label} {code(call.api)} {code(call.site)}"


def markdown(
    shown: list[Candidate],
    *,
    files: int,
    skipped: int,
    dependencies: int,
    inferred: bool,
    threshold: int,
    popularity: bool,
    candidate_count: int,
    plan: bool = False,
) -> str:
    source = "inferred" if inferred else "declared"
    mode = "PyPI + PyPI Stats" if popularity else "offline"
    incomplete = skipped > 0 or not files
    lines = [
        "# depkiller",
        "",
        (
            f"{files} {'file' if files == 1 else 'files'} | {dependencies} {source} | "
            f"{len(shown)}/{candidate_count} {'candidate' if candidate_count == 1 else 'candidates'} "
            f"(underuse >= {threshold}) | {mode}"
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
    if shown and plan:
        lines.extend(review_plan(shown, incomplete, inferred))
    lines += ["", "## Usage footprint", ""]
    if not shown:
        lines.append("No candidates." if dependencies else "No third-party dependencies found.")
        return "\n".join(lines)
    lines += ["Higher underuse means less observed use. Removal risk is **unknown**.", ""]
    columns = ["#", "Dependency", "Underuse", "Files", "Refs", "APIs", "Network"]
    if popularity:
        columns.extend(["DL/mo", "Age (d)", "Maintainers"])
    columns.append("Evidence / next check")
    lines.append("|" + "|".join(columns) + "|")
    lines.append("|" + "---|" * len(columns))
    for index, row in enumerate(shown, 1):
        usage = row.usage
        cells = [
            index,
            usage.name,
            row.score,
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
            cells.extend([data.downloads, data.age_days, maintainers])
        cells.append(evidence(usage, incomplete))
        lines.append("|" + "|".join("?" if v is None else str(v) for v in cells) + "|")
    return "\n".join(lines)
