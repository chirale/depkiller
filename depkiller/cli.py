"""Command-line entry point for python -m depkiller."""

import argparse
from pathlib import Path

from .installed import inspect_installed, package_directory
from .project import NAME, declarations, find_sources, normalize
from .ranking import Candidate, rank, underuse
from .report import markdown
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
        default=Path("."),
        help="project directory (default: current directory)",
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
        help="limit results and optional lookups to the first N rows",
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
        help="restrict ranking and lookups to these distributions (repeatable)",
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


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not 0 <= args.threshold <= 100:
        parser.error("--threshold must be between 0 and 100")
    if args.top is not None and args.top < 1:
        parser.error("--top must be positive")
    try:
        root = args.path.resolve()
        if not root.is_dir():
            parser.error(f"not a directory: {root}")
        site = args.site_packages.resolve() if args.site_packages else package_directory(root)
        if args.site_packages and not site.is_dir():
            parser.error(f"not a site-packages directory: {site}")
        declared = declarations(root)
        paths, local = find_sources(root, args.exclude, site)
    except RecursionError:
        parser.error("project metadata is nested too deeply")
    except (OSError, ValueError) as error:
        parser.error("".join(c if c.isprintable() else " " for c in str(error)))
    inventory = Inventory(declared, local, dict(args.map), set(args.ignore))
    skipped = scan(root, paths, inventory)
    files = len(paths) - skipped
    candidates = []
    only = set(args.only)
    for usage in inventory.usage.values():
        if only and usage.name not in only:
            continue
        score = underuse(usage, files)
        if score >= args.threshold:
            candidates.append(Candidate(usage, score))
    # Rank before enrichment so the installed environment and external services
    # cannot change the shortlist or receive names outside the displayed rows.
    shown = rank(candidates)[: args.top]
    inspect_installed(site, [candidate.usage for candidate in shown])
    if args.popularity:
        from .popularity import enrich

        enrich(shown)
    print(
        markdown(
            shown,
            files=files,
            skipped=skipped,
            dependencies=len(declared) if declared else len(inventory.usage),
            inferred=inventory.infer,
            threshold=args.threshold,
            popularity=args.popularity,
            candidate_count=len(candidates),
            plan=args.plan,
        )
    )
    return 0
