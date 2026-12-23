# What fits in the first review prompt?

We scanned the source distributions of [HTTPX 0.28.1](https://pypi.org/project/httpx/0.28.1/#files) and [Rich 14.2.0](https://pypi.org/project/rich/14.2.0/#files) offline. We measured the text a reviewer could send to a model for initial triage. No model was called and neither package was installed or run.

| Project | Python files | All Python + manifest | Import lines + manifest | All rows | Top 5 | Top 5 with plan |
|---|---:|---:|---:|---:|---:|---:|
| HTTPX | 60 | 135,053 | 3,178 | 646 | 280 | 374 |
| Rich | 78 | 235,517 | 6,068 | 473 | 244 | 322 |

The last five columns count input tokens using `o200k_base`. Compared with just the import lines and `pyproject.toml`, the five-row report was **91.2% shorter for HTTPX** and **96.0% shorter for Rich**. A full ranking with `--threshold 0` covered all 12 and 10 declared dependencies respectively. The [Precision@5 review](precision.md) uses full repositories, which also include development tools, scripts and CI configuration.

The inputs carry different information. The shortlist omits lower-ranked packages, branches and call arguments. Opening files, testing a change and generating a response can add more tokens. An agent already reading just a few relevant lines may gain little. These measurements do not establish an end-to-end energy or emissions saving.

## What the rows reveal

- **HTTPX** checks for `h2` when HTTP/2 is enabled. The import at `httpx/_client.py:678` has no later API references. The `guarded` flag points to an optional feature. Removing the extra could break HTTP/2 while ordinary requests keep working.
- **Rich** imports `markdown_it` from the distribution `markdown-it-py`. The scanner found 11 references in one file. Its local score of 41 falls below the default threshold. Use `--only markdown-it-py --threshold 0` to see why it was left out.

These are checks of concrete behavior on two releases. They cannot establish precision across all Python projects. To evaluate a proposed removal, record the affected feature, compare baseline and changed tests on supported interpreters, inspect both resolved environments and estimate who would own the replacement. Keeping a library is a useful outcome.

## Reproduce the counts

1. Download the two source archives from the linked PyPI pages, verify their published SHA-256 digests and unpack them outside this checkout.
2. Save the script below outside the checkout as `measure.py`. Use a separate environment with `tiktoken==0.14.0` to run it. The tokenizer may download its vocabulary on first use. depkiller itself uses only the standard library.
3. From the depkiller checkout run the command below, replacing the interpreter paths as needed. The first interpreter runs the measurement script. The second runs depkiller with an empty installed-package directory. We used CPython 3.14.11 for the scan.

```sh
python ../measure.py python3.14 ../httpx-0.28.1 ../rich-14.2.0
```

The import baseline selects individual lines starting with `import` or `from`, including indented ones. It omits continuation lines. All counts use LF newlines and exclude prompt instructions.

```python
from pathlib import Path
import re
import subprocess
import sys
import tempfile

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
