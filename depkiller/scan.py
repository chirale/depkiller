"""Associate AST references with distributions, without importing any of them."""

import ast
import sys
import warnings
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .network import CLIENTS, Network, is_network_call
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
    "markdown_it": "markdown-it-py",
    "multipart": "python-multipart",
    "OpenSSL": "pyopenssl",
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
class CallInfo:
    """Direct calls to one imported API, retaining only keyword names."""

    site: str
    count: int = 0
    keywords: set[str] = field(default_factory=set)
    unpacked: bool = False
    test_count: int = 0
    test_site: str = ""
    non_test_site: str = ""

    def record(self, site: str, test: bool) -> None:
        self.count += 1
        if test:
            self.test_count += 1
            self.test_site = self.test_site or site
        else:
            self.non_test_site = self.non_test_site or site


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
    network: Network = field(default_factory=Network)
    shared_import: str = ""
    calls: dict[str, CallInfo] = field(default_factory=dict)

    @property
    def calls_only_in_tests(self) -> bool:
        return bool(self.calls) and all(c.count == c.test_count for c in self.calls.values())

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
        self.mappings = mappings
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
        # Both packages provide pydispatch, often under different platform markers.
        # Do not let an ignore filter decide which one owns the imports.
        self.shared: dict[str, set[str]] = {}
        providers = {"pydispatcher", "pypydispatcher"} & declared.keys()
        if providers and "pydispatch" not in declared:
            if len(providers) == 1:
                self.aliases["pydispatch"] = next(iter(providers))
            else:
                self.shared["pydispatch"] = providers
        for name in declared:
            if "-" in name and name.partition("-")[0] not in declared:
                self.aliases.setdefault(name.replace("-", "."), name)
        self.aliases.update(mappings)

    def resolve(self, module: str) -> Usage | None:
        top = module.partition(".")[0]
        prefix = module
        while prefix and prefix not in self.aliases:
            prefix = prefix.rpartition(".")[0]
        # A local namespace can also contain third-party subpackages.
        if top in self.local and prefix not in self.mappings:
            return None
        if not prefix and top in self.shared:
            for provider in self.shared[top]:
                if provider in self.usage:
                    self.usage[provider].shared_import = top
            return None
        name = self.aliases.get(prefix, normalize(top))
        if name in self.ignored:
            return None
        if self.infer and name not in self.usage:
            if top in sys.stdlib_module_names or not NAME.fullmatch(name):
                return None
            self.usage[name] = Usage(name, [])
        return self.usage.get(name)


def is_test(path: Path) -> bool:
    return (
        bool({"tests", "test"} & set(path.parts))
        or path.name.startswith("test_")
        or path.name.endswith("_test.py")
        or path.name in {"test.py", "tests.py", "conftest.py"}
    )


def attributes(node: ast.expr) -> tuple[ast.expr, str]:
    attrs = []
    while isinstance(node, ast.Attribute):
        attrs.append(node.attr)
        node = node.value
    return node, "".join(f".{attr}" for attr in reversed(attrs))


def catches_import_error(node: ast.expr | None) -> bool:
    if isinstance(node, ast.Tuple):
        return any(catches_import_error(item) for item in node.elts)
    if isinstance(node, ast.Name):
        return node.id in {"ImportError", "ModuleNotFoundError"}
    return False


class References(ast.NodeVisitor):
    """Track imports in the repository or inspect one installed source in isolation."""

    def __init__(self, inventory: Inventory | None, path: Path):
        self.inventory = inventory
        self.network = Network()
        self.path = path.as_posix()
        self.test = is_test(path)
        self.guarded = False
        self.names: dict[str, tuple[str, Usage | None]] = {}

    def imported(self, module: str, line: int) -> Usage | None:
        dep = self.inventory.resolve(module) if self.inventory else None
        if dep:
            dep.imported(self.path, line, self.test)
            if self.guarded:
                dep.flags.add("guarded")
        return dep

    def bind(self, module: str, local: str, target: str, line: int) -> None:
        dep = self.imported(module, line)
        if module != target:
            # "import a.b" binds a. Keep a.b and a.c separate for namespaces
            # shared by multiple distributions, including ignored siblings.
            self.names[module] = (module, dep)
            if self.names.get(local, ("", None))[0] == target:
                return
        self.names[local] = (target, dep)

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
                if dep := self.imported(node.module, alias.lineno):
                    dep.flags.add("wildcard")
            else:
                self.bind(target, local, target, alias.lineno)

    def binding(self, name: str, suffix: str) -> tuple[str, Usage | None]:
        target, dep = self.names.get(name, ("", None))
        if self.inventory and target == name and suffix:
            prefix = name + suffix
            while prefix and prefix not in self.names:
                prefix = prefix.rpartition(".")[0]
            dep = self.names[prefix][1]
        return target, dep

    def load(self, name: str, line: int, suffix: str = "") -> None:
        target, dep = self.binding(name, suffix)
        # A local client variable is tracked only for network matching.
        if dep and not target.endswith("()"):
            dep.reference(target + suffix, self.path, line)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self.load(node.id, node.lineno)
        else:
            self.names.pop(node.id, None)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        # Count a.b.c once. For a.b().c, keep walking to find the call to a.b.
        base, suffix = attributes(node)
        if isinstance(base, ast.Name):
            self.load(base.id, base.lineno, suffix)
        else:
            self.visit(base)

    def qualified(self, node: ast.expr) -> tuple[str, Usage | None]:
        """Resolve a callee through imports and simple client construction."""
        node, suffix = attributes(node)
        if isinstance(node, ast.Name):
            target, dep = self.binding(node.id, suffix)
        elif isinstance(node, ast.Call):
            target, dep = self.client(node)
        else:
            return "", None
        if not target:
            return "", None
        return target + suffix, dep

    def client(self, value: ast.expr) -> tuple[str, Usage | None]:
        if isinstance(value, ast.Call):
            target, dep = self.qualified(value.func)
            if target == "socket.socket":
                family = (
                    value.args[0]
                    if value.args
                    else next((kw.value for kw in value.keywords if kw.arg == "family"), None)
                )
                if family and self.qualified(family)[0] == "socket.AF_UNIX":
                    return "", None
            if target in CLIENTS:
                return target + "()", dep
        return "", None

    def visit_Call(self, node: ast.Call) -> None:
        function, dep = self.qualified(node.func)
        # Client methods resolved via a constructor are network evidence only.
        # The normal AST walk below still counts the callee reference exactly once.
        if dep and "()" not in function:
            site = f"{self.path}:{node.lineno}"
            if function not in dep.calls:
                dep.calls[function] = CallInfo(site)
            call = dep.calls[function]
            call.record(site, self.test)
            for keyword in node.keywords:
                if keyword.arg is None:
                    call.unpacked = True
                else:
                    call.keywords.add(keyword.arg)
        if function and is_network_call(function, node):
            site = f"{self.path}:{node.lineno}"
            if dep and not dep.network.api:
                dep.network = Network("repo", function, site)
            elif self.inventory is None and not self.network.api:
                self.network = Network("pkg", function, site)

        if self.inventory and (
            function == "importlib.import_module"
            or (isinstance(node.func, ast.Name) and node.func.id == "__import__")
        ):
            arg = (
                node.args[0]
                if node.args
                else next((kw.value for kw in node.keywords if kw.arg == "name"), None)
            )
            if (
                isinstance(arg, ast.Constant)
                and isinstance(arg.value, str)
                and not arg.value.startswith(".")
                and (dep := self.imported(arg.value, node.lineno))
            ):
                dep.reference(arg.value, self.path, node.lineno)
                dep.flags.add("dynamic")
        self.generic_visit(node)

    def assign(self, target: ast.expr, value: ast.expr) -> None:
        if (
            isinstance(target, ast.Name)
            and target.id == "__all__"
            and isinstance(value, (ast.List, ast.Tuple))
        ):
            for item in value.elts:
                if isinstance(item, ast.Constant) and isinstance(item.value, str):
                    self.load(item.value, item.lineno)
        binding = self.client(value)
        self.visit(target)
        if isinstance(target, ast.Name) and binding[0]:
            self.names[target.id] = binding

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        for target in node.targets:
            self.assign(target, node.value)

    def visit_withitem(self, node: ast.withitem) -> None:
        self.visit(node.context_expr)
        if node.optional_vars:
            self.assign(node.optional_vars, node.context_expr)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.visit(node.annotation)
        if node.value:
            self.visit(node.value)
            self.assign(node.target, node.value)

    def visit_Try(self, node: ast.Try | ast.TryStar) -> None:
        handlers = {h for h in node.handlers if catches_import_error(h.type)}
        if not handlers:
            self.generic_visit(node)
            return
        outer = self.guarded
        before = self.names.copy()
        self.guarded = True
        for statement in node.body:
            self.visit(statement)
        self.guarded = outer
        for statement in node.orelse:
            self.visit(statement)
        success = self.names
        for handler in node.handlers:
            self.guarded = outer or handler in handlers
            self.names = before.copy()
            self.visit(handler)
            # Keep successful imports across a fallback like "pkg = None".
            # Prefer a third-party fallback if the first choice is stdlib.
            for name, binding in self.names.items():
                if before.get(name) is not binding and (
                    name not in success or not success[name][1]
                ):
                    success[name] = binding
        self.guarded = outer
        self.names = success
        for statement in node.finalbody:
            self.visit(statement)

    visit_TryStar = visit_Try

    def visit_For(self, node: ast.For | ast.AsyncFor) -> None:
        self.visit(node.iter)
        self.visit(node.target)
        for statement in node.body + node.orelse:
            self.visit(statement)

    visit_AsyncFor = visit_For

    def visit_ListComp(
        self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp
    ) -> None:
        # The AST stores the expression first, but iteration and binding
        # happen before it. The loop targets do not escape the comprehension.
        outer = self.names
        self.names = outer.copy()
        for generator in node.generators:
            self.visit(generator.iter)
            self.visit(generator.target)
            for condition in generator.ifs:
                self.visit(condition)
        if isinstance(node, ast.DictComp):
            self.visit(node.key)
            self.visit(node.value)
        else:
            self.visit(node.elt)
        self.names = outer

    visit_SetComp = visit_DictComp = visit_GeneratorExp = visit_ListComp

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda) -> None:
        if not isinstance(node, ast.Lambda):
            for decorator in node.decorator_list:
                self.visit(decorator)
            for param in node.type_params:
                self.visit(param)
            if node.returns:
                self.visit(node.returns)
        self.visit(node.args)
        if not isinstance(node, ast.Lambda):
            self.names.pop(node.name, None)
        outer = self.names
        guarded = self.guarded
        self.guarded = False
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
        self.guarded = guarded

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_Lambda = visit_FunctionDef

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        outer = self.names
        self.names = outer.copy()
        self.generic_visit(node)
        self.names = outer
        self.names.pop(node.name, None)


def parse_source(source: bytes, path: Path) -> ast.Module:
    # Syntax warnings can echo the contents of a source line to stderr.
    with warnings.catch_warnings(action="ignore", category=SyntaxWarning):
        return ast.parse(source, filename=str(path))


def scan(
    root: Path, files: list[Path], inventory: Inventory, *, diagnostic_root: Path | None = None
) -> int:
    skipped = 0
    for path in files:
        relative = path.relative_to(root)
        try:
            source = path.read_bytes()
            tree = parse_source(source, relative)
            if b"import" in source:
                References(inventory, relative).visit(tree)
        except (OSError, SyntaxError, UnicodeError, ValueError, RecursionError) as error:
            # Parser messages can include source text and raw control characters.
            site = repr(path.relative_to(diagnostic_root or root).as_posix())[1:-1]
            if isinstance(error, SyntaxError) and error.lineno:
                site += f":{error.lineno}"
            print(f"Skipped {site}: {type(error).__name__}", file=sys.stderr)
            skipped += 1
    return skipped
