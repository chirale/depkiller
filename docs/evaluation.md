# What fits in the first review prompt?

We counted the input tokens a shortlist would add to the first review prompt. The counts exclude follow-up questions, code inspection and testing. The [Precision@5 review](precision.md) asks a separate question about how often the default ranking led to a concrete proposal.

The first experiment uses the default ranking (`--top 5`) on two published packages. The [independent Python control](#independent-python-control) compares a small script with depkiller's compact report (`--replacement-candidates --threshold 0 --top-global 5`) as synthetic projects grow.

## Published packages

We scanned the source distributions of [HTTPX 0.28.1](https://pypi.org/project/httpx/0.28.1/#files) and [Rich 14.2.0](https://pypi.org/project/rich/14.2.0/#files) offline. We measured the text a reviewer could send to a model for initial triage. No model was called and neither package was installed or run.

| Project | Python files | All Python + manifest | Import lines + manifest | All rows | Top 5 | Top 5 with plan |
|---|---:|---:|---:|---:|---:|---:|
| HTTPX | 60 | 135,053 | 3,178 | 646 | 280 | 432 |
| Rich | 78 | 235,517 | 6,068 | 473 | 244 | 322 |

The last five columns count input tokens using `o200k_base`. Compared with just the import lines and `pyproject.toml`, the five-row report was **91.2% shorter for HTTPX** and **96.0% shorter for Rich**. A full ranking with `--threshold 0` covered all 12 and 10 declared dependencies respectively. The full repositories used for Precision@5 also include development tools, scripts and CI configuration.

The inputs carry different information. The shortlist omits lower-ranked packages, branches and argument values. The plan includes direct call locations and keyword names where available. Opening files, testing a change and generating a response can add more tokens. An agent already reading just a few relevant lines may gain little. These measurements do not establish an end-to-end energy or emissions saving.

### What the rows reveal

- **HTTPX** checks for `h2` when HTTP/2 is enabled. The import at `httpx/_client.py:678` has no later API references. The `guarded` flag points to an optional feature. Removing the extra could break HTTP/2 while ordinary requests keep working.
- **Rich** imports `markdown_it` from the distribution `markdown-it-py`. The scanner found 11 references in one file. Its local score of 41 falls below the default threshold. Use `--only markdown-it-py --threshold 0` to see why it was left out.

These are checks of concrete behavior on two releases. They cannot establish precision across all Python projects. To evaluate a proposed removal, record the affected feature, compare baseline and changed tests on supported interpreters, inspect both resolved environments and estimate who would own the replacement. Keeping a library is a useful outcome.

### Reproduce the counts

1. Download the two source archives from the linked PyPI pages, verify their published SHA-256 digests and unpack them outside this checkout.
2. Save the script below outside the checkout as `measure.py`. Use a separate environment with `tiktoken==0.14.0` to run it. The tokenizer may download its vocabulary on first use. depkiller itself uses only the standard library.
3. From the depkiller checkout run the command below, replacing the interpreter paths as needed. The first interpreter runs the measurement script. The second runs depkiller with an empty installed-package directory. We used CPython 3.14.11 for the scan.

```sh
python ../measure.py python3.14 ../httpx-0.28.1 ../rich-14.2.0
```

The import baseline selects individual lines starting with `import` or `from`, including indented ones. It omits continuation lines. All counts use LF newlines and exclude prompt instructions.

```python
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import tiktoken

encoding = tiktoken.get_encoding("o200k_base")


def tokens(text):
    return len(encoding.encode_ordinary(text))


def measure(root, python, empty):
    manifest = (root / "pyproject.toml").read_text(encoding="utf-8")
    files = sorted(root.rglob("*.py"), key=lambda p: p.as_posix().casefold())
    sources = [p.read_text(encoding="utf-8") for p in files]
    imports = [
        line
        for source in sources
        for line in source.splitlines()
        if re.match(r"^\s*(from|import)\s+", line)
    ]

    def report(*options):
        command = [python, "-m", "depkiller", root, "--site-packages", empty, *options]
        output = subprocess.check_output(command, encoding="utf-8")
        assert f"{len(files)} files |" in output and "Incomplete scan" not in output
        return tokens(output)

    print(
        root.name,
        len(files),
        tokens("\n".join([manifest, *sources])),
        tokens("\n".join([manifest, *imports])),
        report("--threshold", "0"),
        report("--top", "5"),
        report("--top", "5", "--plan"),
    )


with tempfile.TemporaryDirectory() as empty:
    for folder in sys.argv[2:]:
        measure(Path(folder), sys.argv[1], empty)
```

## Independent Python control

An independent Python script also kept the initial report size nearly constant on the [three synthetic projects in the README](../README.md#initial-report-size). With five names per report, its output took 147–148 tokens. With all names included, it grew from 147 to 12,523 tokens.

The script uses Python's `ast` module to count direct calls and groups the results by distribution. Each dependency appears in two files, with six calls to the same function in each file. All dependencies tie on usage, so both tools select the same five names in alphabetical order. We checked that the names, project counts, call counts, APIs and first call locations agree.

Each pair gives input tokens for **Muse Glimmer 1.5 / Mistral 5 Nano Preview**. The baseline includes `pyproject.toml` and the unique import lines. The remaining columns count each tool's complete output, including headers, for either all names or the first five.

| Python files | Dependencies | Manifest + unique imports | Script, all | Script, first 5 | depkiller, all | depkiller, first 5 |
|---:|---:|---:|---:|---:|---:|---:|
| 10 | 5 | 78 / 78 | 147 / 147 | 147 / 147 | 231 / 229 | 231 / 229 |
| 100 | 50 | 708 / 708 | 1,272 / 1,272 | 147 / 147 | 1,761 / 1,714 | 231 / 229 |
| 1,000 | 500 | 7,008 / 7,008 | 12,523 / 12,523 | 148 / 148 | 17,061 / 16,564 | 231 / 229 |

Limiting the number of names kept both reports roughly constant. The script prints fewer fields. depkiller also reports the selection criteria, flags and separate counts for calls inside and outside tests. The generated files contain no aliases, callbacks, conditional imports or tests, so these results tell us little about the quality of candidate selection in real projects.

In this comparison, `--top-global 5` limits the report to five names. Longer paths or API names can still increase the token count. Both tools read all source files even when showing only five names. The counts exclude writing the script, instructions to the model, follow-up inspections and responses. No inference was run.

<details>
<summary>Additional controls with repeated dependencies and multiple projects</summary>

When we kept the same five dependencies and added files to a single project, deduplicating imports alone kept the input at 58 tokens. We also distributed 1,000 files across projects with either the same five dependencies in every project or five distinct dependencies per project. In these runs we deduplicated import lines within each project and grouped calls across projects before selecting five names.

| Dependencies | Files | Projects | Distinct names | Manifests + unique imports | Script, first 5 | depkiller, first 5 |
|---|---:|---:|---:|---:|---:|---:|
| Fixed | 10 | 1 | 5 | 58 / 58 | 127 / 127 | 211 / 209 |
| Fixed | 100 | 1 | 5 | 58 / 58 | 127 / 127 | 211 / 209 |
| Fixed | 1,000 | 1 | 5 | 58 / 58 | 133 / 133 | 216 / 214 |
| Shared | 1,000 | 1 | 5 | 58 / 58 | 148 / 148 | 231 / 229 |
| Shared | 1,000 | 10 | 5 | 660 / 660 | 148 / 148 | 231 / 229 |
| Shared | 1,000 | 100 | 5 | 6,600 / 6,600 | 148 / 148 | 231 / 229 |
| Distinct | 1,000 | 1 | 5 | 78 / 78 | 168 / 168 | 251 / 249 |
| Distinct | 1,000 | 10 | 50 | 860 / 860 | 163 / 163 | 246 / 244 |
| Distinct | 1,000 | 100 | 500 | 8,600 / 8,600 | 163 / 163 | 246 / 244 |

The shared and distinct cases include the project directory in each example path, even with one project. This accounts for the difference between the fixed and shared cases with 1,000 files and one project.

</details>

### Reproduce the synthetic comparison

Save the two scripts below together outside the checkout. The first runs independently with Python 3.11+ and the standard library. The second generates the projects in a temporary directory, runs both tools and checks the five selected rows against depkiller's JSON output. Only the Markdown output contributes to depkiller's token counts.

<details>
<summary>Independent script (control.py)</summary>

Each generated file starts with one `from module import function` statement. The script assumes that layout and one API per dependency. Run `python control.py PROJECT 5` to print five names, or omit the limit to print all names.

```python
import ast
import sys
import tomllib
from collections import Counter, defaultdict
from pathlib import Path


def scan(root, limit):
    manifests = sorted(root.rglob("pyproject.toml"))
    projects = defaultdict(set)
    calls = Counter()
    examples = {}
    files = 0
    for manifest in manifests:
        declared = set(tomllib.loads(manifest.read_text("utf-8"))["project"]["dependencies"])
        for path in sorted(manifest.parent.glob("*.py")):
            files += 1
            tree = ast.parse(path.read_bytes())
            statement = tree.body[0]
            name = statement.module.replace("_", "-")
            symbol = statement.names[0].name
            if name not in declared:
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                    continue
                if node.func.id != symbol:
                    continue
                projects[name].add(manifest.parent)
                calls[name] += 1
                site = f"{path.relative_to(root).as_posix()}:{node.lineno}"
                examples.setdefault(name, (f"{statement.module}.{symbol}", site))

    names = sorted(calls, key=lambda n: (-len(projects[n]), n))
    print(f"{files} files | {len(manifests)} projects | {len(names)} names")
    print("Name | projects | calls | API | first call")
    for name in names[:limit]:
        api, site = examples[name]
        print(f"{name} | {len(projects[name])} | {calls[name]} | {api} | {site}")


if __name__ == "__main__":
    scan(Path(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else None)
```

</details>

Run the measurement script from the depkiller checkout. We used Python 3.12 with `tokenizers==1.0.0` and `tiktoken==0.14.0` for counting, and Python 3.14.11 for both scans. Supply local copies of [Muse Glimmer 1.5's tokenizer.json](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B/tree/main) and [Mistral 5 Nano Preview's tekken.json](https://huggingface.co/mistralai/NemoChonk-Nano-95B-A7B-Preview/tree/main). No model weights are needed.

```sh
python ../measure_scale.py python3.14 ../tokenizer.json ../tekken.json
```

The script counts plain text with LF newlines, without chat templates or special tokens. It tokenizes the manifests and sorted unique import lines separately and adds their counts. When several projects are present, each list includes the project names. Both scans use the same files. The full depkiller index sets `--top-global` to the number of distinct distributions so the report format stays the same.

<details>
<summary>Project generator and token counts (measure_scale.py)</summary>

The tokenizer files used for these counts had the following SHA-256 digests.

| File | SHA-256 |
|---|---|
| `tokenizer.json` | `c9dbee66967b58f31a7c27f723c3760da3526ccd0427578e8905b0abb0031c4d` |
| `tekken.json` | `27aeaa4a09f008272de4fb4636d39e11822ac0fe6b6c7431344a191d8f1bb70c` |

```python
import base64
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import tiktoken
from tokenizers import Tokenizer

python, muse_path, tekken_path = sys.argv[1:]
control = Path(__file__).with_name("control.py")
muse = Tokenizer.from_file(muse_path).compile()
tekken = json.loads(Path(tekken_path).read_bytes())
mistral = tiktoken.Encoding(
    "mistral5",
    pat_str=tekken["config"]["pattern"],
    mergeable_ranks={base64.b64decode(v["token_bytes"]): v["rank"] for v in tekken["vocab"]},
    special_tokens={},
)


def tokens(*texts):
    a = sum(len(muse.encode(s, add_special_tokens=False).ids) for s in texts)
    b = sum(len(mistral.encode_ordinary(s)) for s in texts)
    return f"{a:,} / {b:,}"


body = "".join(
    f"""
def transform_{j:02d}(rows):
    result = []
    for row in rows:
        value = row.get("quantity")
        if value is not None:
            result.append(encode(value, strict=True))
    return result
"""
    for j in range(6)
)


def measure(root, case, files, projects):
    multi = case in ("shared", "distinct")
    names, manifests, imports = set(), [], []
    for p in range(projects):
        project = root / f"app_{p:03d}" if multi else root
        project.mkdir(exist_ok=True)
        declared, lines = set(), set()
        for i in range(p * files // projects, (p + 1) * files // projects):
            if case == "growing":
                suffix = f"x{i // 2:04d}"
            elif case == "distinct":
                suffix = f"x{p * 5 + i % 5:04d}"
            else:
                suffix = "abcde"[i % 5]
            declared.add(f"demo-{suffix}")
            line = f"from demo_{suffix} import encode"
            lines.add(line)
            path = project / f"job_{i:04d}.py"
            path.write_text(line + "\n" + body, encoding="utf-8", newline="\n")
        manifest = '[project]\nname="demo"\ndependencies=' + json.dumps(sorted(declared)) + "\n"
        (project / "pyproject.toml").write_text(manifest, encoding="utf-8", newline="\n")
        names.update(declared)
        if projects > 1:
            manifests.append(project.name)
            imports.append(project.name)
        manifests.append(manifest)
        imports.extend(sorted(lines))

    baseline = tokens("\n".join(manifests) + "\n", "\n".join(imports) + "\n")
    script = [python, "-I", control, root]
    cli = [python, "-X", "utf8", "-m", "depkiller", root, "--replacement-candidates"]
    if multi:
        cli.append("--monorepo")
    cli.extend(["--threshold", "0", "--top-global"])

    def run(*args):
        return subprocess.check_output(args, encoding="utf-8")

    short = run(*script, "5")
    rows = json.loads(run(*cli, "5", "--json"))["candidates"]
    assert len(rows) == 5
    for line, row in zip(short.splitlines()[2:], rows, strict=True):
        name, count, calls, api, site = line.split(" | ")
        assert (name, int(count), int(calls), api, site) == (
            row["name"],
            row["with_refs"],
            row["non_test_calls"],
            row["api"],
            (Path(row["project"]) / row["site"]).as_posix(),
        )
    print(
        case,
        files,
        projects,
        len(names),
        baseline,
        tokens(run(*script)),
        tokens(short),
        tokens(run(*cli, str(len(names)))),
        tokens(run(*cli, "5")),
        sep=" | ",
    )


print("Case | Files | Projects | Names | Imports + manifests | Script all | Script 5 | All | Top 5")
for case in ("growing", "fixed", "shared", "distinct"):
    for scale in (1, 10, 100):
        files, projects = (10 * scale, 1) if case in ("growing", "fixed") else (1000, scale)
        with tempfile.TemporaryDirectory() as directory:
            measure(Path(directory), case, files, projects)
```

</details>
