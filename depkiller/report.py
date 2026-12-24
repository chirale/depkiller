"""Markdown and structured evidence for a dependency review."""

import json
from dataclasses import asdict, dataclass

from .ranking import Candidate
from .scan import Usage


@dataclass(frozen=True)
class ReportOptions:
    threshold: int
    top: int | None
    only: bool
    popularity: bool
    monorepo: bool
    replacement_candidates: bool
    plan: bool
    restricted: bool = False


@dataclass(frozen=True)
class Omission:
    """Why an explicitly selected name did not appear in the report."""

    reason: str
    underuse: int | None = None


@dataclass
class Report:
    path: str
    files: int
    skipped: int
    dependencies: int
    inferred: bool
    nested_projects: list[str]
    omitted: dict[str, Omission]
    candidate_count: int
    shown: list[Candidate]

    @property
    def incomplete(self) -> bool:
        return self.skipped > 0 or not self.files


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
    if usage.calls_only_in_tests:
        return "Trace imports outside tests for callbacks, exports and side effects."
    if not usage.symbols:
        return "Check import-time registration, side effects and re-exports."
    if alternative := comparison(usage):
        return alternative[1]
    if usage.network.api:
        return "Trace the network path and test failures and timeouts with a local stub."
    if not usage.calls:
        return "Trace these references to their consumers, including callbacks and exports."
    if any(call.unpacked for call in usage.calls.values()):
        return "Trace forwarded keyword arguments to their source and test the options in use."
    if any(call.keywords for call in usage.calls.values()):
        return "Compare defaults and explicit keyword options, including return values and errors."
    return "Test the observed calls with typical inputs, edge cases and errors."


def call_details(usage: Usage) -> str:
    """Show aggregate call evidence without printing any argument values."""
    parts = []
    for symbol in sorted(usage.calls, key=lambda s: -usage.calls[s].count)[:3]:
        call = usage.calls[symbol]
        if call.count > 1:
            text = f"{code(symbol)} ({call.count} calls, first at {code(call.site)})"
        else:
            text = f"{code(symbol)} at {code(call.site)}"
        if call.test_count == call.count:
            text += " (test calls only)"
        elif call.test_count:
            text += (
                f" · {call.test_count} in tests at {code(call.test_site)}, "
                f"{call.count - call.test_count} elsewhere at {code(call.non_test_site)}"
            )
        names = sorted(call.keywords)
        keywords = [code(name) for name in names[:6]]
        if len(names) > 6:
            keywords.append(f"+{len(names) - 6} more")
        if call.unpacked:
            keywords.append("`**` (unknown keys)")
        if keywords:
            text += " · keywords " + ", ".join(keywords)
        parts.append(text)
    if len(usage.calls) > 3:
        parts.append(f"+{len(usage.calls) - 3} more called APIs")
    return " · ".join(parts)


GAP_CHECK = "Resolve source coverage gaps and rerun before proposing changes."
IMPORT_CHECK = "Confirm each import maps to a direct dependency first."
RISK_NOTE = "Higher underuse means less observed use. Removal risk is **unknown**."
FINAL_CHECKS = (
    "Keep the library if the replacement would cost more to maintain.",
    "Compare test results and resolved dependencies before and after any change.",
)


def review_plan(report: Report, heading: str) -> list[str]:
    lines = ["", f"{heading} Review plan", ""]
    if report.incomplete:
        return [*lines, GAP_CHECK]
    if report.inferred:
        lines += [IMPORT_CHECK, ""]
    checks: dict[str, list[str]] = {}
    for row in report.shown:
        checks.setdefault(review_check(row.usage), []).append(f"**{row.usage.name}**")
    for check, names in checks.items():
        lines.append(f"- {', '.join(names)} — {check}")
    calls = [
        f"- **{row.usage.name}** — {call_details(row.usage)}"
        for row in report.shown
        if row.usage.calls
    ]
    if calls:
        lines += ["", f"{heading}# Observed calls", "", *calls]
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
    elif usage.calls_only_in_tests:
        parts.append("calls only in tests, imports elsewhere")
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


def filter_notes(report: Report, threshold: int) -> list[str]:
    notes = []
    for name, omission in sorted(report.omitted.items()):
        match omission.reason:
            case "below_threshold":
                reason = (
                    f"underuse {omission.underuse} is below threshold {threshold}. "
                    "Use `--threshold 0` to inspect it."
                )
            case "no_api_references":
                reason = "no API references observed in parsed files."
                if not report.incomplete:
                    reason += " Run without `--replacement-candidates`."
            case "outside_top":
                reason = "outside the displayed rows. Increase or omit `--top`."
            case "not_found":
                reason = "no matching import inferred." if report.inferred else "not declared here."
        notes.append(f"- {code(name)} — {reason}")
    return notes


def markdown(reports: list[Report], options: ReportOptions) -> str:
    lines = ["# depkiller"]
    if not reports:
        return (
            "# depkiller\n\nNo projects with dependency declarations found. "
            "Run without `--monorepo` to infer dependencies from imports."
        )
    if options.replacement_candidates:
        lines += [
            "",
            "Only dependencies with observed API references. One or two distinct APIs rank first.",
        ]
    # Keep common guidance once, even in a workspace with many projects.
    if options.monorepo:
        lines += ["", "Rankings are separate for each project with declarations.", RISK_NOTE]
        if options.plan and any(r.shown and not r.incomplete for r in reports):
            lines += ["", *FINAL_CHECKS]
    for report in reports:
        if options.monorepo:
            lines += ["", f"## Project {code(report.path)}"]
        lines.extend(project_lines(report, options))
    return "\n".join(lines)


def project_lines(report: Report, options: ReportOptions) -> list[str]:
    shown, files = report.shown, report.files
    candidate_count = report.candidate_count
    incomplete = report.incomplete
    source = "inferred" if report.inferred else "declared"
    heading = "###" if options.monorepo else "##"
    mode = "PyPI + PyPI Stats" if options.popularity else "offline"
    if options.only:
        mode += " | filtered by `--only`"
    lines = [
        "",
        (
            f"{files} {'file' if files == 1 else 'files'} | {report.dependencies} {source} | "
            f"{len(shown)}/{candidate_count} {'candidate' if candidate_count == 1 else 'candidates'} "
            f"(underuse >= {options.threshold}) | {mode}"
        ),
    ]
    if incomplete:
        lines += [
            "",
            f"**Incomplete scan** ({report.skipped} skipped, {files} parsed). Verify manually.",
        ]
    if nested := report.nested_projects:
        paths = ", ".join(code(path) for path in nested[:5])
        if len(nested) > 5:
            paths += f" (+{len(nested) - 5} more)"
        lines += [
            "",
            (
                f"**Possible monorepo** — nested manifests in {paths}. "
                "Inferred names may include local modules. "
                "Use `--monorepo` to scan projects with declarations separately."
            ),
        ]
    if report.omitted:
        lines += ["", f"{heading} Omitted selections", "", *filter_notes(report, options.threshold)]
    if shown and options.popularity:
        lines += ["", f"{heading} PyPI summaries (untrusted text)", ""]
        for row in shown:
            summary = row.signals.summary
            lines.append(
                f"- **{row.usage.name}** {code(summary[:180]) if summary else 'unavailable'}"
            )
    if options.plan and (shown or incomplete):
        lines.extend(review_plan(report, heading))
        if not options.monorepo and not incomplete:
            lines += ["", *FINAL_CHECKS]
    lines += ["", f"{heading} Usage footprint", ""]
    if not shown:
        if report.dependencies:
            lines.append("No candidates.")
        elif incomplete:
            lines.append("No third-party dependencies found in the available sources.")
        else:
            lines.append("No third-party dependencies found.")
        return lines
    if not options.monorepo:
        lines += [RISK_NOTE, ""]
    columns = ["#", "Dependency", "Underuse", "Files", "Refs", "APIs", "Network"]
    if options.popularity:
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
        if options.popularity:
            data = row.signals
            maintainers = "?" if data.maintainers is None else str(data.maintainers)
            if data.organization_owned:
                maintainers += " (org)"
            cells.extend([data.downloads, data.age_days, maintainers])
        cells.append(evidence(usage, incomplete))
        lines.append("|" + "|".join("?" if v is None else str(v) for v in cells) + "|")
    return lines


def candidate_data(row: Candidate, *, incomplete: bool, plan: bool, popularity: bool) -> dict:
    usage = row.usage
    network = asdict(usage.network)
    if incomplete and not usage.network.api:
        network["source"] = "?"
    apis = []
    for symbol, count in usage.symbols.most_common():
        api = {"name": symbol, "references": count, "site": usage.sites[symbol]}
        if call := usage.calls.get(symbol):
            api["calls"] = {
                "count": call.count,
                "site": call.site,
                "test_count": call.test_count,
                "non_test_count": call.count - call.test_count,
                "test_site": call.test_site,
                "non_test_site": call.non_test_site,
                "keywords": sorted(call.keywords),
                "unpacked": call.unpacked,
            }
        apis.append(api)
    data = {
        "name": usage.name,
        "underuse": row.score,
        "origins": usage.origins,
        "files": len(usage.files),
        "references": usage.symbols.total(),
        "apis": apis,
        "first_import": usage.first_import,
        "tests_only": bool(usage.files) and usage.tests_only,
        "flags": sorted(usage.flags),
        "tool": usage.tool,
        "shared_import": usage.shared_import,
        "network": network,
    }
    if not incomplete:
        if alternative := comparison(usage):
            data["compare"] = alternative[0]
        if plan:
            data["check"] = review_check(usage)
    if popularity:
        data["popularity"] = asdict(row.signals)
    return data


def project_data(report: Report, options: ReportOptions) -> dict:
    data = {
        "path": report.path,
        "files": report.files,
        "skipped": report.skipped,
        "incomplete": report.incomplete,
        "dependencies": report.dependencies,
        "inferred": report.inferred,
        "nested_projects": report.nested_projects,
        "omitted": {name: asdict(reason) for name, reason in sorted(report.omitted.items())},
        "candidate_count": report.candidate_count,
        "candidates": [
            candidate_data(
                row, incomplete=report.incomplete, plan=options.plan, popularity=options.popularity
            )
            for row in report.shown
        ],
    }
    if options.plan and (report.shown or report.incomplete):
        checks = [IMPORT_CHECK] if report.inferred else []
        data["checks"] = [GAP_CHECK] if report.incomplete else [*checks, *FINAL_CHECKS]
    return data


def json_report(reports: list[Report], options: ReportOptions) -> str:
    data = {
        "schema_version": 1,
        **asdict(options),
        "removal_risk": "unknown",
        "projects": [project_data(report, options) for report in reports],
    }
    return json.dumps(data, separators=(",", ":"))
