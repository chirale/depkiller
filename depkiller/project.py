"""Read dependency names and find sources without loading the target project."""

import os
import re
import tomllib
from collections import defaultdict, deque
from collections.abc import Iterator
from configparser import ConfigParser
from configparser import Error as ConfigError
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path

NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
REQUIREMENT = re.compile(rf"({NAME.pattern})\s*(?=$|\[|[<>=!~;@(#])")
MANIFESTS = {os.path.normcase(name) for name in ("pyproject.toml", "setup.cfg", "Pipfile")}
SKIP = {
    "__pycache__",
    "__pypackages__",
    "build",
    "dist",
    "env",
    "node_modules",
    "site-packages",
    "venv",
    "vendor",
    "vendored",
}


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def safe_file(base: Path, relative: Path) -> Path | None:
    """Keep local includes and RECORD entries below their containing directory."""
    if (
        relative.anchor
        or ".." in relative.parts
        or ":" in str(relative)
        or "\0" in str(relative)
        or (os.name == "nt" and os.path.isreserved(relative))
    ):
        return None
    # Check each component before probing anything below a link or junction.
    path = base
    for part in relative.parts:
        path /= part
        if linked(path):
            return None
    return path if path.is_file(follow_symlinks=False) else None


def requirement_lines(path: Path) -> Iterator[tuple[int, str]]:
    """Join pip continuations before extracting a name, keeping the first line number."""
    parts = []
    with path.open(encoding="utf-8-sig") as stream:
        for number, line in enumerate(stream, 1):
            if not parts:
                start = number
            line = line.rstrip()
            if line.endswith("\\") and not line.lstrip().startswith("#"):
                parts.append(line[:-1])
                continue
            parts.append(line)
            yield start, "".join(parts).partition("#")[0].strip()
            parts.clear()
    if parts:
        yield start, "".join(parts).partition("#")[0].strip()


def requirement_entries(root: Path) -> Iterator[tuple[str, str]]:
    """Follow local -r includes once each, including deep chains and cycles."""
    pending = deque()
    for folder in (root, root / "requirements"):
        if linked(folder):
            continue
        for path in sorted(folder.glob("requirements*" if folder == root else "*")):
            if os.path.normcase(path.suffix) in {".txt", ".in"}:
                pending.append(path)

    seen = set()
    while pending:
        path = pending.popleft()
        if path in seen or not path.is_file(follow_symlinks=False):
            continue
        seen.add(path)
        for number, line in requirement_lines(path):
            include = re.fullmatch(r"(?:-r\s*|--requirement[=\s]+)(.+)", line)
            if include:
                relative = Path(include[1].strip("'\""))
                if child := safe_file(path.parent, relative):
                    pending.append(child)
                continue
            # A bare archive filename can look like a distribution name.
            if line.lower().endswith((".whl", ".tar.gz", ".tar.bz2", ".zip")) and NAME.fullmatch(
                line
            ):
                continue
            yield line, f"{path.relative_to(root).as_posix()}:{number}"


@dataclass
class Declaration:
    origins: list[str] = field(default_factory=list)
    tool: str = ""


class MetadataError(ValueError):
    """A project manifest contains invalid dependency metadata."""


def declarations(root: Path) -> dict[str, Declaration]:
    """Keep provenance, but never expand variables or follow remote requirements."""
    sources = defaultdict(Declaration)
    tool = {}
    project = {}
    poetry = {}

    def add(requirement: str, origin: str) -> None:
        if match := REQUIREMENT.match(requirement.strip()):
            origins = sources[normalize(match[1])].origins
            if origin not in origins:
                origins.append(origin)

    def add_list(requirements: list, origin: str, *, group: bool = False) -> None:
        if not isinstance(requirements, list):
            raise MetadataError(f"Expected a list of dependencies in {origin}")
        for req in requirements:
            if group and isinstance(req, dict) and isinstance(req.get("include-group"), str):
                # All dependency groups are scanned separately.
                continue
            if not isinstance(req, str):
                raise MetadataError(f"Expected a dependency name in {origin}")
            add(req, origin)

    def table(data: dict, key: str) -> dict:
        value = data.get(key, {})
        if not isinstance(value, dict):
            raise MetadataError(f"Expected a table for {key}")
        return value

    manifest = root / "pyproject.toml"
    if manifest.is_file(follow_symlinks=False):
        with manifest.open("rb") as stream:
            config = tomllib.load(stream)
        project = table(config, "project")
        tool = table(config, "tool")
        poetry = table(tool, "poetry")
        add_list(project.get("dependencies", []), manifest.name)
        for extra, requirements in table(project, "optional-dependencies").items():
            add_list(requirements, f"extra:{extra}")
        for group, requirements in table(config, "dependency-groups").items():
            add_list(requirements, f"group:{group}", group=True)
        add_list(table(tool, "uv").get("dev-dependencies", []), "group:dev")
        # Index explicit Poetry extras by distribution, preserving declaration order.
        optional_origins = defaultdict(list)
        for extra, members in table(poetry, "extras").items():
            if isinstance(members, list):
                for member in members:
                    if isinstance(member, str):
                        optional_origins[normalize(member)].append(f"extra:{extra}")
        for name, spec in table(poetry, "dependencies").items():
            if name.lower() == "python":
                continue
            if isinstance(spec, dict) and spec.get("optional") is True:
                for origin in optional_origins.get(normalize(name), ["pyproject.toml (optional)"]):
                    add(name, origin)
            else:
                add(name, manifest.name)
        for name in table(poetry, "dev-dependencies"):
            add(name, "group:dev")
        groups = table(poetry, "group")
        for group in groups:
            for name in table(table(groups, group), "dependencies"):
                add(name, f"group:{group}")

    setup = root / "setup.cfg"
    setup_name = None
    if setup.is_file(follow_symlinks=False):
        cfg = ConfigParser(interpolation=None, strict=False)
        try:
            cfg.read_string(setup.read_text(encoding="utf-8-sig"), source=setup.name)
        except ConfigError as error:
            raise MetadataError(f"Invalid setup.cfg ({type(error).__name__})") from error
        setup_name = cfg.get("metadata", "name", fallback=None)

        def add_setup(value: str, origin: str) -> None:
            if value.startswith("file:"):
                for filename in value.removeprefix("file:").split(","):
                    if path := safe_file(root, Path(filename.strip())):
                        for _, line in requirement_lines(path):
                            add(line, origin)
                return
            # Setuptools allows semicolon-separated lists only on a single line.
            if "\n" in value or '"' in value or "'" in value:
                add_list(value.splitlines(), origin)
            else:
                add_list(value.partition("#")[0].split(";"), origin)

        add_setup(cfg.get("options", "install_requires", fallback=""), setup.name)
        if cfg.has_section("options.extras_require"):
            for extra, requirements in cfg.items("options.extras_require"):
                add_setup(requirements, f"extra:{extra}")

    pipfile = root / "Pipfile"
    if pipfile.is_file(follow_symlinks=False):
        with pipfile.open("rb") as stream:
            config = tomllib.load(stream)
        for section in ("packages", "dev-packages"):
            for name in table(config, section):
                add(name, f"Pipfile:{section}")

    for requirement, origin in requirement_entries(root):
        add(requirement, origin)

    for own_name in [project.get("name"), poetry.get("name"), setup_name]:
        if isinstance(own_name, str):
            sources.pop(normalize(own_name), None)
    for key in tool:
        if normalize(key) in sources:
            sources[normalize(key)].tool = f"tool.{key}"
    return dict(sources)


def _excluded(path: Path, root: Path, exclude: list[str]) -> bool:
    if not exclude:
        return False
    relative = path.relative_to(root).as_posix()
    return any(fnmatchcase(relative, pat) for pat in exclude)


def _walk(
    root: Path,
    exclude: list[str],
    site: Path | None,
    *,
    prune: set[Path] | None = None,
    exclude_root: Path | None = None,
) -> Iterator[tuple[Path, list[str], list[Path]]]:
    """Share traversal boundaries between project discovery and source scans."""

    def fail(error: OSError) -> None:
        raise error

    for base, dirs, names in root.walk(on_error=fail):
        if "pyvenv.cfg" in names:
            dirs.clear()
            continue
        keep = []
        omitted = []
        for name in sorted(dirs):
            folder = base / name
            if name in SKIP or name.startswith(".") or folder == site or linked(folder):
                continue
            if prune and folder in prune:
                continue
            if _excluded(folder, exclude_root or root, exclude):
                omitted.append(folder)
            else:
                keep.append(name)
        dirs[:] = keep
        yield base, names, omitted


def _manifest_roots(root: Path, base: Path, names: list[str]) -> Iterator[Path]:
    """Identify candidate roots by filename without reading nested metadata."""
    for name in names:
        owner = base
        filename = os.path.normcase(name)
        if filename not in MANIFESTS:
            if not filename.endswith((".txt", ".in")) or filename in {".txt", ".in"}:
                continue
            if base != root and os.path.normcase(base.name) == "requirements":
                owner = base.parent
            elif not filename.startswith("requirements"):
                continue
        if (base / name).is_file(follow_symlinks=False):
            yield owner


def discover_projects(root: Path, exclude: list[str], site: Path | None = None) -> list[Path]:
    """Find directories with supported manifests without parsing project files."""
    projects = set()
    for base, names, _ in _walk(root, exclude, site):
        projects.update(_manifest_roots(root, base, names))
    return sorted(projects, key=lambda path: path.as_posix())


def find_sources(
    root: Path,
    exclude: list[str],
    site: Path | None = None,
    *,
    projects: set[Path] | None = None,
    prune: set[Path] | None = None,
    exclude_root: Path | None = None,
) -> tuple[list[Path], set[str]]:
    """Recognize local modules and optionally collect manifest roots in the same walk."""
    files = []
    local = set()

    def remember_local(path: Path) -> None:
        parts = path.relative_to(root).parts
        local.add(parts[1] if parts[0] == "src" and len(parts) > 1 else parts[0])

    for base, names, omitted in _walk(root, exclude, site, prune=prune, exclude_root=exclude_root):
        if projects is not None:
            projects.update(_manifest_roots(root, base, names))
        # Skipping local code must not turn its imports into PyPI lookups.
        for folder in omitted:
            remember_local(folder)
            if folder == root / "src":
                # The import roots live one level below src. Inspect names
                # only, without opening files or descending into packages.
                for child in folder.glob("*"):
                    if child.is_dir(follow_symlinks=False):
                        local.add(child.name)
                    elif child.suffix == ".py":
                        local.add(child.stem)
        for name in sorted(names):
            if not name.endswith(".py") or name.startswith("."):
                continue
            path = base / name
            if not path.is_file(follow_symlinks=False):
                continue
            remember_local(path.with_suffix(""))
            if name == "__init__.py" and base == root:
                local.add(root.name)
            if not _excluded(path, exclude_root or root, exclude):
                files.append(path)
    return files, local
