"""Check locally installed distributions without importing them or following .pth files."""

import ast
import csv
import sysconfig
from dataclasses import replace
from pathlib import Path

from .network import CALLS, CLIENTS, Network
from .project import normalize
from .scan import References, Usage

MAX_FILES = 256
MAX_BYTES = 4 * 1024 * 1024
MODULES = {name.partition(".")[0].encode() for name in CALLS | CLIENTS.keys()}
SKIP = {"tests", "test", "examples", "docs", "__pycache__"}


def linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def package_directory(root: Path) -> Path:
    """Prefer a project environment over the interpreter running depkiller."""
    for name in (".venv", "venv", "env"):
        env = root / name
        if linked(env) or not env.is_dir():
            continue
        for folder in ("Lib", "lib", "lib64"):
            lib = env / folder
            if linked(lib) or not lib.is_dir():
                continue
            for base in [lib, *sorted(lib.glob("python3.*"))]:
                if linked(base):
                    continue
                site = base / "site-packages"
                if not linked(site) and site.is_dir():
                    return site
    return Path(sysconfig.get_path("purelib"))


def safe_file(site: Path, relative: Path) -> Path | None:
    # RECORD paths can be absolute or point outside site-packages. Check each
    # component before opening it, including directory symlinks and junctions.
    if relative.anchor or ".." in relative.parts or ":" in str(relative):
        return None
    path = site
    for part in relative.parts:
        path /= part
        if linked(path):
            return None
    return path if path.is_file() else None


def inspect_record(site: Path, metadata: Path) -> Network:
    """Stop at the first positive match. An incomplete negative scan is unknown."""
    record = safe_file(site, Path(metadata.name) / "RECORD")
    if record is None or record.stat().st_size > MAX_BYTES:
        return Network()
    files = size = 0
    partial = False
    with record.open(encoding="utf-8", newline="") as stream:
        for row in csv.reader(stream):
            if not row:
                continue
            relative = Path(row[0].replace("\\", "/"))
            if (
                SKIP.intersection(relative.parts)
                or relative.name.startswith(("test_", "__editable__"))
                or relative.name.endswith("_test.py")
                or relative.name == "conftest.py"
            ):
                continue
            if relative.suffix in {".so", ".pyd", ".dll", ".dylib"}:
                partial = True
            if relative.suffix != ".py":
                continue
            files += 1
            if files > MAX_FILES:
                return Network()
            path = safe_file(site, relative)
            if not path:
                partial = True
                continue
            size += path.stat().st_size
            if size > MAX_BYTES:
                return Network()
            source = path.read_bytes()
            if not any(module in source for module in MODULES):
                continue
            visitor = References(None, relative)
            try:
                visitor.visit(ast.parse(source, filename=str(relative)))
            except SyntaxError, ValueError, RecursionError:
                partial = True
                continue
            if visitor.network.api:
                return visitor.network
    return Network("no match") if files and not partial else Network()


def inspect_installed(site: Path, usages: list[Usage]) -> None:
    """Look up only eligible distributions with no direct call already observed."""
    pending = {usage.name: usage for usage in usages if not usage.network.api}
    if not pending:
        return
    for metadata in sorted(site.glob("*.dist-info")):
        name, _, version = metadata.name.removesuffix(".dist-info").rpartition("-")
        usage = pending.pop(normalize(name), None)
        if usage and version:
            try:
                result = inspect_record(site, metadata)
                usage.network = replace(result, version=version) if result.api else result
            except OSError, ValueError, csv.Error:
                usage.network = Network()
        if not pending:
            break
