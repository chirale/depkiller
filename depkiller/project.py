"""Read dependency names and find sources without loading the target project."""

import os
import re
import tomllib
from collections import defaultdict
from configparser import ConfigParser
from configparser import Error as ConfigError
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path

NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
REQUIREMENT = re.compile(rf"({NAME.pattern})\s*(?=$|\[|[<>=!~;@(#])")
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


@dataclass
class Declaration:
    origins: list[str] = field(default_factory=list)
    tool: str = ""


def declarations(root: Path) -> dict[str, Declaration]:
    """Keep provenance, but never expand variables or follow remote requirements."""
    sources = defaultdict(Declaration)
    tool = {}
    project = {}
    poetry = {}

    def add(requirement: str, origin: str) -> None:
        if isinstance(requirement, str) and (match := REQUIREMENT.match(requirement.strip())):
            origins = sources[normalize(match[1])].origins
            if origin not in origins:
                origins.append(origin)

    def add_list(requirements: list, origin: str) -> None:
        if not isinstance(requirements, list):
            raise ValueError(f"Expected a list of dependencies in {origin}")
        for req in requirements:
            add(req, origin)

    def table(data: dict, key: str) -> dict:
        value = data.get(key, {})
        if not isinstance(value, dict):
            raise ValueError(f"Expected a table for {key}")
        return value

    manifest = root / "pyproject.toml"
    if manifest.is_file() and not manifest.is_symlink():
        with manifest.open("rb") as stream:
            config = tomllib.load(stream)
        project = table(config, "project")
        tool = table(config, "tool")
        poetry = table(tool, "poetry")
        add_list(project.get("dependencies", []), manifest.name)
        for extra, requirements in table(project, "optional-dependencies").items():
            add_list(requirements, f"extra:{extra}")
        for group, requirements in table(config, "dependency-groups").items():
            add_list(requirements, f"group:{group}")
        add_list(table(tool, "uv").get("dev-dependencies", []), "group:dev")
        for name in table(poetry, "dependencies"):
            if name.lower() != "python":
                add(name, manifest.name)
        for name in table(poetry, "dev-dependencies"):
            add(name, "group:dev")
        groups = table(poetry, "group")
        for group in groups:
            for name in table(table(groups, group), "dependencies"):
                add(name, f"group:{group}")

    setup = root / "setup.cfg"
    if setup.is_file() and not setup.is_symlink():
        cfg = ConfigParser(interpolation=None, strict=False)
        try:
            cfg.read_string(setup.read_text(encoding="utf-8-sig"), source=setup.name)
        except ConfigError as error:
            raise ValueError(f"Invalid setup.cfg: {error}") from error
        for line in cfg.get("options", "install_requires", fallback="").splitlines():
            add(line, setup.name)
        if cfg.has_section("options.extras_require"):
            for extra, requirements in cfg.items("options.extras_require"):
                add_list(requirements.splitlines(), f"extra:{extra}")

    pipfile = root / "Pipfile"
    if pipfile.is_file() and not pipfile.is_symlink():
        with pipfile.open("rb") as stream:
            config = tomllib.load(stream)
        for section in ("packages", "dev-packages"):
            for name in table(config, section):
                add(name, f"Pipfile:{section}")

    seen = set()

    def read_requirements(path: Path) -> None:
        if path.is_symlink() or not path.is_file():
            return
        path = path.resolve()
        if path in seen or not path.is_relative_to(root):
            return
        seen.add(path)
        for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
            line = line.partition("#")[0].strip()
            include = re.fullmatch(r"(?:-r\s*|--requirement[=\s]+)(.+)", line)
            if include:
                relative = Path(include[1].strip("'\""))
                if not relative.anchor and ".." not in relative.parts:
                    read_requirements(path.parent / relative)
            else:
                add(
                    line.removesuffix("\\").strip(), f"{path.relative_to(root).as_posix()}:{number}"
                )

    for folder in (root, root / "requirements"):
        if folder.is_symlink() or folder.is_junction():
            continue
        for path in sorted(folder.glob("requirements*" if folder == root else "*")):
            if path.suffix in {".txt", ".in"}:
                read_requirements(path)
    for own_name in [project.get("name"), poetry.get("name")]:
        if isinstance(own_name, str):
            sources.pop(normalize(own_name), None)
    for key in tool:
        if normalize(key) in sources:
            sources[normalize(key)].tool = f"tool.{key}"
    return dict(sources)


def find_sources(
    root: Path, exclude: list[str], site: Path | None = None
) -> tuple[list[Path], set[str]]:
    """Recognize local modules in both flat and src layouts."""
    files = []
    local = set()

    def excluded(path: Path) -> bool:
        return (
            path == site
            or path.name.startswith(".")
            or path.is_symlink()
            or path.is_junction()
            or any(fnmatchcase(path.relative_to(root).as_posix(), pat) for pat in exclude)
        )

    def fail(error: OSError) -> None:
        raise error

    for directory, dirs, names in os.walk(root, onerror=fail):
        base = Path(directory)
        if "pyvenv.cfg" in names:
            dirs.clear()
            continue
        dirs[:] = sorted(d for d in dirs if d not in SKIP and not excluded(base / d))
        for name in sorted(names):
            if not name.endswith(".py") or excluded(path := base / name):
                continue
            files.append(path)
            parts = path.relative_to(root).with_suffix("").parts
            local.add(parts[1] if parts[0] == "src" and len(parts) > 1 else parts[0])
            if name == "__init__.py" and base == root:
                local.add(root.name)
    return files, local
