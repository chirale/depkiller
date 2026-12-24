"""Small offline views over the same project records as --json."""

import json
from argparse import Namespace
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

from .project import NAME, normalize
from .report import GAP_CHECK, code

type Use = tuple[dict, dict]


def saved_view(path: Path, args: Namespace) -> str:
    """Only read the explicitly named report. Never open paths found inside it."""
    try:
        data = json.loads(path.read_bytes())
        return query(data, args)
    except KeyError, TypeError, AttributeError, IndexError, json.JSONDecodeError, UnicodeError:
        raise ValueError(
            "invalid depkiller report. Save with --json --threshold 0 --plan."
        ) from None


def query(data: dict, args: Namespace) -> str:
    if data["schema_version"] != 1 or "view" in data:
        raise ValueError("expected a full depkiller JSON report (schema 1)")
    projects = data["projects"]
    if not isinstance(projects, list) or not all(
        isinstance(p["candidates"], list) for p in projects
    ):
        raise ValueError("expected an array of projects with candidate lists")
    if (
        data["threshold"] != 0
        or data["only"]
        or data["replacement_candidates"]
        or any(len(p["candidates"]) != p["candidate_count"] for p in projects)
    ):
        raise ValueError("save an unfiltered report with --json --threshold 0, without --top")
    if args.plan and not data["plan"]:
        raise ValueError("save the report with --json --threshold 0 --plan for review checks")
    return compact(projects, args, restricted=data.get("restricted", False))


def example(path: str, api: dict) -> tuple:
    """Prefer a direct call outside tests, then a test call, then a reference."""
    call = api.get("calls")
    if call:
        site = call["non_test_site"] or call["test_site"]
        priority = 0 if call["non_test_count"] else 1
    else:
        site = api["site"]
        priority = 2
    return priority, -api["references"], path, api["name"], site


def summarize(name: str, uses: list[Use], *, detail: bool) -> dict:
    flags, symbols = set(), set()
    tests = other = referenced = 0
    examples = []
    for project, row in uses:
        path = project["path"]
        flags.update(row["flags"])
        if project["incomplete"]:
            flags.add("incomplete")
        if row["tool"]:
            flags.add("tool")
        if row["shared_import"]:
            flags.add("shared import")
        if row["network"]["source"] == "repo":
            flags.add("network")
        if not row["apis"]:
            if row["files"]:
                flags.add("import only")
            elif not project["incomplete"]:
                flags.add("no import")
            fallback = row["first_import"] or next(iter(row["origins"]), "")
            examples.append((3, 0, path, "", fallback))
            continue
        referenced += 1
        for api in row["apis"]:
            symbols.add(api["name"])
            examples.append(example(path, api))
            call = api.get("calls")
            if call:
                tests += call["test_count"]
                other += call["non_test_count"]
                if call["unpacked"]:
                    flags.add("**")
            if not call or call["count"] < api["references"]:
                flags.add("non-call")
    if tests and not other:
        flags.add("calls only in tests")
        if any(row["files"] and not row["tests_only"] for _, row in uses):
            flags.add("imports elsewhere")
    elif not tests and any(row["tests_only"] for _, row in uses):
        flags.add("test-only imports in some projects")
    _, _, path, symbol, site = min(examples)
    item = {
        "name": name,
        "projects": len(uses),
        "with_refs": referenced,
        "apis": len(symbols),
        "test_calls": tests,
        "non_test_calls": other,
        "flags": sorted(flags),
        "api": symbol,
        "project": path,
        "site": site,
    }
    if detail:
        project, row = uses[0]
        item["underuse"] = row["underuse"]
        item["origin"] = next(iter(row["origins"]), "")
        item["check"] = GAP_CHECK if project["incomplete"] else row["check"]
        if "imports elsewhere" in flags:
            item["non_test_import"] = row["first_import"]
        if not project["incomplete"] and "compare" in row:
            item["compare"] = row["compare"]
        # Keep the example's keyword names only. Full evidence stays in the source JSON.
        for api in row["apis"]:
            if api["name"] == symbol and "calls" in api:
                keys = api["calls"]["keywords"]
                item["keywords"] = keys[:6]
                item["more_keywords"] = max(0, len(keys) - 6)
    return item


def ranking(projects: list[dict], args: Namespace) -> list[tuple[tuple, dict, list[Use]]]:
    groups = defaultdict(list)
    allowed, ignored = set(args.only), set(args.ignore)
    for project in projects:
        for row in project["candidates"]:
            name = row["name"]
            if not NAME.fullmatch(name) or normalize(name) != name:
                raise ValueError("invalid distribution in report")
            if not isinstance(row["underuse"], int) or not 0 <= row["underuse"] <= 100:
                raise ValueError("invalid underuse score in report")
            if name not in ignored and (not allowed or name in allowed):
                groups[name].append((project, row))
    ranked = []
    for name, uses in groups.items():
        # One qualifying project admits a name. Keep evidence from every other
        # project, even when its score is low or it has no API references.
        best = max(
            (row["underuse"] for _, row in uses if row["apis"] or not args.replacement_candidates),
            default=-1,
        )
        if best < args.threshold:
            continue
        item = summarize(name, uses, detail=False)
        if args.replacement_candidates:
            key = (item["apis"] > 2, -item["with_refs"], item["apis"], -best, name)
        else:
            key = (-best, name)
        ranked.append((key, item, uses))
    return sorted(ranked)


def row_text(row: dict) -> str:
    location = row["site"]
    if row["project"] != ".":
        location = f"{row['project']}/{location}"
    evidence = [code(row["api"])] if row["api"] else []
    evidence.append(code(location))
    if "check" in row:
        if row["origin"]:
            evidence.append(code(row["origin"]))
        if "non_test_import" in row:
            evidence.append("import outside tests " + code(row["non_test_import"]))
        if keys := row.get("keywords"):
            evidence.append("keywords " + ", ".join(map(code, keys)))
            if row["more_keywords"]:
                evidence.append(f"+{row['more_keywords']}")
        if "compare" in row:
            evidence.append("compare " + code(row["compare"]))
        evidence.append(code(row["check"]))
    flags = code(", ".join(row["flags"])) if row["flags"] else "-"
    scope = row.get("underuse", f"{row['with_refs']}/{row['projects']}")
    return (
        f"|{row['name']}|{scope}|{row['apis']}|{row['test_calls']}/{row['non_test_calls']}|"
        f"{flags}|{' '.join(evidence)}|"
    )


def compact(projects: list[dict], args: Namespace, *, restricted: bool = False) -> str:
    if args.project is not None:
        projects = [p for p in projects if p["path"] == args.project]
        if not projects:
            raise ValueError("--project must match a project path in the saved report")
    ranked = ranking(projects, args)
    selected = ranked[: args.top_global]
    warnings = []
    if not projects:
        warnings.append("No projects with declarations")
    if gaps := sum(p["incomplete"] for p in projects):
        warnings.append(f"Incomplete scans: {gaps}. Verify coverage first")
    if any(p["inferred"] for p in projects):
        warnings.append("Inferred names. Verify manifests")
    if any(p["nested_projects"] for p in projects):
        warnings.append("Nested manifests. Try --monorepo")
    if restricted or args.exclude or args.ignore:
        warnings.append("Exclusions applied")
    if args.only and not ranked:
        warnings.append("No match in scope. Check filters or use --threshold 0")
    meta = {
        "schema_version": 1,
        "view": "details" if args.plan else "global",
        "projects": len(projects),
        "threshold": args.threshold,
        "replacement_candidates": args.replacement_candidates,
        "eligible": len(ranked),
        "selected": len(selected),
        "rows": sum(len(uses) for _, _, uses in selected) if args.plan else len(selected),
        "removal_risk": "unknown",
        "warnings": warnings,
    }

    def rows():
        for _, item, uses in selected:
            if args.plan:
                for use in uses:
                    yield summarize(item["name"], [use], detail=True)
            else:
                yield item

    return render(meta, rows(), args.json, args.max_bytes)


def render(meta: dict, rows: Iterable[dict], as_json: bool, budget: int | None) -> str:
    """Fit whole rows, including coverage, count digits, delimiters and the final LF."""
    if as_json:
        prefix = json.dumps(meta, separators=(",", ":"))[:-1] + ',"shown":'
        middle, separator, end = ',"candidates":[', ",", "]}"
    else:
        scope = "Underuse" if meta["view"] == "details" else "Projects with refs/seen"
        count = meta["projects"]
        prefix = (
            f"# depkiller · {count} {'project' if count == 1 else 'projects'} · "
            f"{meta['selected']}/{meta['eligible']} names · "
        )
        notes = "".join(f"**{w}**\n" for w in meta["warnings"])
        order = "Narrow APIs first" if meta["replacement_candidates"] else "Highest underuse first"
        middle = (
            f"/{meta['rows']} rows\n\n{notes}{order} (underuse >= {meta['threshold']}). "
            "Removal risk unknown.\n\n"
            f"|Dependency|{scope}|APIs|Calls tests/other|Flags|Example|\n"
            "|---|---|---|---|---|---|\n"
        )
        separator, end = "\n", ""
    size = len((prefix + middle + end + "\n").encode("utf-8"))
    if budget is not None and size + 1 > budget:
        raise ValueError("increase --max-bytes to include the header and coverage warnings")
    lines = []
    for row in rows:
        line = json.dumps(row, separators=(",", ":")) if as_json else row_text(row)
        size += len(line.encode("utf-8")) + (len(separator) if lines else 0)
        if budget is not None and size + len(str(len(lines) + 1)) > budget:
            break
        lines.append(line)
    return prefix + str(len(lines)) + middle + separator.join(lines) + end
