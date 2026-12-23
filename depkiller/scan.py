"""Associate AST references with distributions, without importing any of them."""

import ast
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .project import NAME, Declaration, normalize

# Import aliases are independent of what's installed in the current interpreter.
ALIASES = {
    "attr": "attrs",
    "bs4": "beautifulsoup4",
    "Crypto": "pycryptodome",
    "cv2": "opencv-python",
    "dateutil": "python-dateutil",
    "dotenv": "python-dotenv",
    "fitz": "pymupdf",
    "google.cloud.storage": "google-cloud-storage",
    "google.protobuf": "protobuf",
    "jwt": "pyjwt",
    "magic": "python-magic",
    "multipart": "python-multipart",
    "PIL": "pillow",
    "psycopg2": "psycopg2-binary",
    "serial": "pyserial",
    "sklearn": "scikit-learn",
    "skimage": "scikit-image",
    "slugify": "python-slugify",
    "tomli_w": "tomli-w",
    "yaml": "pyyaml",
}


@dataclass
class Usage:
    name: str
    origins: list[str]
    files: set[str] = field(default_factory=set)
    symbols: Counter[str] = field(default_factory=Counter)
    sites: dict[str, str] = field(default_factory=dict)
    flags: set[str] = field(default_factory=set)
    tool: str = ""
    first_import: str = ""
    tests_only: bool = True

    def imported(self, path: str, line: int, test: bool) -> None:
        self.files.add(path)
        if not self.first_import or (self.tests_only and not test):
            self.first_import = f"{path}:{line}"
        self.tests_only &= test

    def reference(self, symbol: str, path: str, line: int) -> None:
        self.symbols[symbol] += 1
        self.sites.setdefault(symbol, f"{path}:{line}")


class Inventory:
    def __init__(
        self,
        declared: dict[str, Declaration],
        local: set[str],
        mappings: dict[str, str],
        ignored: set[str],
    ):
        self.infer = not declared
        self.local = local
        self.ignored = ignored
        self.usage = {
            name: Usage(name, dep.origins, tool=dep.tool)
            for name, dep in declared.items()
            if name not in ignored
        }
        self.aliases = {
            mod: name
            for mod, name in ALIASES.items()
            if (self.infer or name in declared) and normalize(mod) not in declared
        }
        if "opencv-python-headless" in declared and "opencv-python" not in declared:
            self.aliases["cv2"] = "opencv-python-headless"
        for name in declared:
            if "-" in name and name.partition("-")[0] not in declared:
                self.aliases.setdefault(name.replace("-", "."), name)
        self.aliases.update(mappings)

    def resolve(self, module: str) -> Usage | None:
        top = module.partition(".")[0]
        if top in self.local:
            return None
        prefix = module
        while prefix and prefix not in self.aliases:
            prefix = prefix.rpartition(".")[0]
        name = self.aliases.get(prefix, normalize(top))
        if name in self.ignored:
            return None
        if self.infer and name not in self.usage:
            if top in sys.stdlib_module_names or not NAME.fullmatch(name):
                return None
            self.usage[name] = Usage(name, [])
        return self.usage.get(name)


class References(ast.NodeVisitor):
    def __init__(self, inventory: Inventory, path: Path):
        self.inventory = inventory
        self.path = path.as_posix()
        self.test = (
            bool({"tests", "test"} & set(path.parts))
            or path.name.startswith("test_")
            or path.name.endswith("_test.py")
            or path.name == "conftest.py"
        )
        self.names: dict[str, tuple[str, Usage | None]] = {}

    def bind(self, module: str, local: str, target: str, line: int) -> None:
        dep = self.inventory.resolve(module)
        if dep:
            dep.imported(self.path, line, self.test)
        if dep or target in {"importlib", "importlib.import_module"}:
            self.names[local] = (target, dep)
        else:
            self.names.pop(local, None)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            root = alias.name.partition(".")[0]
            self.bind(
                alias.name, alias.asname or root, alias.name if alias.asname else root, alias.lineno
            )

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            local = alias.asname or alias.name
            if node.level or not node.module:
                self.names.pop(local, None)
                continue
            target = f"{node.module}.{alias.name}"
            if alias.name == "*":
                if dep := self.inventory.resolve(node.module):
                    dep.imported(self.path, alias.lineno, self.test)
                    dep.flags.add("wildcard")
            else:
                self.bind(target, local, target, alias.lineno)

    def load(self, name: str, line: int, suffix: str = "") -> None:
        if name in self.names:
            target, dep = self.names[name]
            if dep:
                dep.reference(target + suffix, self.path, line)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self.load(node.id, node.lineno)
        else:
            self.names.pop(node.id, None)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        # Count a.b.c once. For a.b().c, keep walking to find the call to a.b.
        attrs = []
        base = node
        while isinstance(base, ast.Attribute):
            attrs.append(base.attr)
            base = base.value
        if isinstance(base, ast.Name):
            self.load(base.id, base.lineno, "." + ".".join(reversed(attrs)))
        else:
            self.visit(base)

    def visit_Call(self, node: ast.Call) -> None:
        if (
            node.args
            and isinstance(arg := node.args[0], ast.Constant)
            and isinstance(arg.value, str)
        ):
            func = node.func
            if isinstance(func, ast.Name):
                function = self.names.get(func.id, (func.id, None))[0]
            elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                function = self.names.get(func.value.id, ("", None))[0] + "." + func.attr
            else:
                function = ""
            if (
                function in {"__import__", "importlib.import_module"}
                and not arg.value.startswith(".")
                and (dep := self.inventory.resolve(arg.value))
            ):
                dep.imported(self.path, node.lineno, self.test)
                dep.reference(arg.value, self.path, node.lineno)
                dep.flags.add("dynamic")
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        for target in node.targets:
            if (
                isinstance(target, ast.Name)
                and target.id == "__all__"
                and isinstance(node.value, (ast.List, ast.Tuple))
            ):
                for item in node.value.elts:
                    if isinstance(item, ast.Constant) and isinstance(item.value, str):
                        self.load(item.value, item.lineno)
            self.visit(target)

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda) -> None:
        if not isinstance(node, ast.Lambda):
            for decorator in node.decorator_list:
                self.visit(decorator)
            for param in node.type_params:
                self.visit(param)
            if node.returns:
                self.visit(node.returns)
            self.names.pop(node.name, None)
        self.visit(node.args)
        outer = self.names
        self.names = outer.copy()
        args = node.args
        for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
            if arg:
                self.names.pop(arg.arg, None)
        if isinstance(node, ast.Lambda):
            self.visit(node.body)
        else:
            for statement in node.body:
                self.visit(statement)
        self.names = outer

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_Lambda = visit_FunctionDef

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        outer = self.names
        self.names = outer.copy()
        self.generic_visit(node)
        self.names = outer
        self.names.pop(node.name, None)


def scan(root: Path, files: list[Path], inventory: Inventory) -> int:
    skipped = 0
    for path in files:
        relative = path.relative_to(root)
        try:
            source = path.read_bytes()
            tree = ast.parse(source, filename=str(relative))
            if b"import" in source:
                References(inventory, relative).visit(tree)
        except (OSError, SyntaxError, UnicodeError, ValueError, RecursionError) as error:
            print(f"Skipped {relative.as_posix()}: {error}", file=sys.stderr)
            skipped += 1
    return skipped
