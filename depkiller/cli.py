"""Command-line entry point for python -m depkiller."""

import argparse
import sys
from pathlib import Path

from .compact import compact, saved_view
from .installed import inspect_installed, package_directory
from .project import NAME, Declaration, declarations, discover_projects, find_sources, normalize
from .ranking import Candidate, rank, underuse
from .report import Omission, Report, ReportOptions, json_report, markdown, project_data
from .scan import Inventory, scan


def distribution(value: str) -> str:
    # A malformed exclusion must not silently allow a private name online.
    if not NAME.fullmatch(value):
        raise argparse.ArgumentTypeError("expected a distribution name without extras or versions")
    return normalize(value)


def mapping(value: str) -> tuple[str, str]:
    dist, _, module = value.partition("=")
    if not NAME.fullmatch(dist) or not all(p.isidentifier() for p in module.split(".")):
        raise argparse.ArgumentTypeError("expected DIST=IMPORT, e.g. Pillow=PIL")
    return module, normalize(dist)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m depkiller",
        allow_abbrev=False,
        description="Rank direct Python dependencies by observed usage footprint. "
        "Replacement cost and removal risk remain unknown. "
        "Offline by default. Never runs, rewrites or removes code. "
        "Does not resolve transitive dependencies.",
    )
    parser.add_argument(
        "path",
        nargs="?",
        type=Path,
        help="project directory (default: current directory)",
    )
    parser.add_argument(
        "--monorepo",
        action="store_true",
        help="scan each project with declared dependencies separately",
    )
    parser.add_argument(
        "--replacement-candidates",
        action="store_true",
        help="require observed API references and prioritize one or two distinct APIs",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit one JSON document instead of Markdown",
    )
    parser.add_argument(
        "--site-packages",
        type=Path,
        metavar="DIR",
        help="inspect installed Python sources in DIR for network calls "
        "(default: project virtual environment, then this interpreter)",
    )
    parser.add_argument(
        "--popularity",
        action="store_true",
        help="send displayed names to PyPI and PyPI Stats for context only "
        "(24h cache, no effect on ranking)",
    )
    parser.add_argument(
        "--threshold",
        type=int,
        default=50,
        metavar="N",
        help="minimum local underuse, 0 to 100 (default: 50)",
    )
    parser.add_argument(
        "--top",
        type=int,
        metavar="N",
        help="limit results and optional lookups to the first N rows per project",
    )
    parser.add_argument(
        "--top-global",
        type=int,
        metavar="N",
        help="show a compact offline index of N distinct names across the scanned projects",
    )
    parser.add_argument(
        "--max-bytes",
        type=int,
        metavar="N",
        help="use compact output and fit complete rows within N UTF-8 bytes",
    )
    parser.add_argument(
        "--from-json",
        type=Path,
        metavar="FILE",
        help="query a saved --json --threshold 0 report offline without rescanning",
    )
    parser.add_argument(
        "--project",
        metavar="PATH",
        help="restrict --from-json to one exact project path in the report",
    )
    parser.add_argument(
        "--plan",
        action="store_true",
        help="add verification steps for the displayed candidates before changing dependencies",
    )
    parser.add_argument(
        "--only",
        action="append",
        type=distribution,
        default=[],
        metavar="DIST",
        help="restrict ranking and lookups to these distributions (repeatable, "
        "threshold still applies)",
    )
    parser.add_argument(
        "--ignore",
        action="append",
        type=distribution,
        default=[],
        metavar="DIST",
        help="skip a distribution, including lookups (repeatable)",
    )
    parser.add_argument(
        "--map",
        type=mapping,
        action="append",
        default=[],
        metavar="DIST=IMPORT",
        help="map an import to its distribution (repeatable)",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="skip matching relative source paths or directories (repeatable)",
    )
    return parser


def read_projects(args: argparse.Namespace) -> dict[Path, dict[str, Declaration]]:
    if not args.monorepo:
        return {args.path: declarations(args.path)}
    projects = {}
    for path in discover_projects(args.path, args.exclude, args.site_packages):
        try:
            # A configuration-only manifest should not split its parent's sources.
            if deps := declarations(path):
                projects[path] = deps
        except (OSError, ValueError) as error:
            relative = path.relative_to(args.path).as_posix()
            raise ValueError(f"project {relative!r}: {error}") from error
    return projects


def analyze(
    root: Path,
    declared: dict[str, Declaration],
    roots: set[Path],
    args: argparse.Namespace,
    *,
    global_view: bool = False,
) -> Report:
    site = args.site_packages or package_directory(root)
    nested: set[Path] = set()
    paths, local = find_sources(
        root,
        args.exclude,
        site,
        projects=None if declared else nested,
        prune=roots,
        exclude_root=args.path,
    )
    inventory = Inventory(declared, local, dict(args.map), set(args.ignore))
    skipped = scan(root, paths, inventory, diagnostic_root=args.path)
    files = len(paths) - skipped
    candidates = []
    only = set(args.only)
    omitted = {
        name: Omission("not_found")
        for name in sorted(only.difference(args.ignore, inventory.usage))
    }
    for usage in inventory.usage.values():
        if only and usage.name not in only:
            continue
        if not global_view and args.replacement_candidates and not usage.symbols:
            if only:
                omitted[usage.name] = Omission("no_api_references")
            continue
        score = underuse(usage, files)
        if global_view or score >= args.threshold:
            candidates.append(Candidate(usage, score))
        elif only:
            omitted[usage.name] = Omission("below_threshold", score)
    # Rank before enrichment so the installed environment and external services
    # cannot change the shortlist or receive names outside the displayed rows.
    ordered = (
        candidates if global_view else rank(candidates, replacements=args.replacement_candidates)
    )
    shown = ordered[: args.top]
    if only:
        for row in ordered[len(shown) :]:
            omitted[row.usage.name] = Omission("outside_top")
    if not global_view:
        inspect_installed(site, [candidate.usage for candidate in shown])
    return Report(
        path=root.relative_to(args.path).as_posix(),
        files=files,
        skipped=skipped,
        dependencies=len(declared) if declared else len(inventory.usage),
        inferred=inventory.infer,
        nested_projects=sorted(path.relative_to(root).as_posix() for path in nested - {root}),
        omitted=omitted,
        candidate_count=len(candidates),
        shown=shown,
    )


def check_view(parser: argparse.ArgumentParser, args: argparse.Namespace) -> bool:
    if args.top_global is not None and args.top_global < 1:
        parser.error("--top-global must be positive")
    if args.max_bytes is not None and args.max_bytes < 1:
        parser.error("--max-bytes must be positive")
    if args.project is not None and not args.from_json:
        parser.error("--project requires --from-json")
    if args.from_json and (
        args.path or args.monorepo or args.site_packages or args.map or args.exclude
    ):
        parser.error("--from-json already has a scan scope. Use --project to narrow it.")
    enabled = bool(args.from_json or args.top_global or args.max_bytes)
    if enabled and (args.top or args.popularity):
        parser.error("compact reports cannot use per-project --top or online --popularity")
    return enabled


def scan_report(args: argparse.Namespace, global_view: bool) -> str:
    args.path = (args.path or Path(".")).resolve()
    if not args.path.is_dir():
        raise ValueError(f"not a directory: {args.path}")
    if args.site_packages:
        args.site_packages = args.site_packages.resolve()
        if not args.site_packages.is_dir():
            raise ValueError(f"not a site-packages directory: {args.site_packages}")
    projects = read_projects(args)
    roots = set(projects)
    options = ReportOptions(
        threshold=args.threshold,
        top=args.top,
        only=bool(args.only),
        popularity=args.popularity,
        monorepo=args.monorepo,
        replacement_candidates=args.replacement_candidates,
        plan=args.plan,
        restricted=bool(args.exclude or args.ignore),
    )
    reports = (
        analyze(root, deps, roots, args, global_view=global_view) for root, deps in projects.items()
    )
    if global_view:
        return compact([project_data(report, options) for report in reports], args)
    results = list(reports)
    if args.popularity:
        from .popularity import enrich

        enrich([row for report in results for row in report.shown])
    render = json_report if args.json else markdown
    return render(results, options)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not 0 <= args.threshold <= 100:
        parser.error("--threshold must be between 0 and 100")
    if args.top is not None and args.top < 1:
        parser.error("--top must be positive")
    global_view = check_view(parser, args)
    try:
        result = (
            saved_view(args.from_json, args) if args.from_json else scan_report(args, global_view)
        )
    except RecursionError:
        parser.error("project metadata or report is nested too deeply")
    except (OSError, ValueError) as error:
        parser.error("".join(c if c.isprintable() else " " for c in str(error)))
    # Bypass CRLF conversion on Windows when counting the exact output bytes.
    if args.max_bytes and hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write((result + "\n").encode("utf-8"))
    else:
        print(result)
    return 0
