# Review a status checker offline

From the depkiller checkout, use Python 3.14+ and a fresh sibling directory.
The sample project supports Python 3.11+. You can scan it without installing
dependencies or running the application.

```sh
mkdir ../depkiller-demo
mkdir ../depkiller-demo/empty
```

Save these two files in `../depkiller-demo/`.

### `pyproject.toml`

```toml
[project]
name = "status-checker"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = ["tomli", "requests"]

[project.optional-dependencies]
color = ["rich"]

[dependency-groups]
dev = ["ruff"]
```

### `app.py`

```python
import requests
import tomli

try:
    from rich import print as display
except ImportError:
    display = print


def check(config):
    timeout = tomli.loads(config)["timeout"]
    response = requests.get("https://example.invalid/status", timeout=timeout)
    display(response.status_code)
```

## Run the scan

Keep `empty/` empty so locally installed packages cannot change the results.
The scanner reads the source without contacting the URL.

```sh
python -m depkiller ../depkiller-demo --site-packages ../depkiller-demo/empty
```

```md
# depkiller

1 file | 4 declared | 4/4 candidates (underuse >= 50) | offline

## Usage footprint

Higher underuse means less observed use. Removal risk is **unknown**.

|#|Dependency|Underuse|Files|Refs|APIs|Network|Evidence / next check|
|---|---|---|---|---|---|---|---|
|1|ruff|100|0|0|0|?|`group:dev` no import match, check CLI/plugins/aliases|
|2|requests|63|1|1|1|repo|`pyproject.toml` `app.py:12` `requests.get` compare `urllib.request`|
|3|rich|63|1|1|1|?|`extra:color` guarded `app.py:13` `rich.print`|
|4|tomli|63|1|1|1|?|`pyproject.toml` `app.py:11` `tomli.loads` compare `tomllib`|
```

## Decide what to check

- **Investigate Ruff.** Look for `ruff check` in CI, hooks and developer scripts. A CLI can be essential with zero imports.
- **Keep Requests** until tests cover timeouts, redirects and HTTP errors. The network column identifies a call site without changing the order. A `?` means installed sources were unavailable.
- **Keep Rich** while the `color` extra is supported. The fallback keeps plain output working, so test both modes.
- **Compare Tomli with [`tomllib`](https://docs.python.org/3/library/tomllib.html).** The Python version floor allows the standard library parser. Check valid and invalid configuration files on each supported Python version before changing the dependency.

For a small language model, pair the `check` function and Python version floor
with just the Tomli row.

```sh
python -m depkiller ../depkiller-demo --site-packages ../depkiller-demo/empty --only tomli --plan
```

The plan asks you to verify the supported interpreters and test TOML parsing and errors.
If you try a change in a separate branch, run the same tests before and after.
Compare the resolved environments as well. Another dependency may still install Tomli.
