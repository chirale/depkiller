# Do the first five rows suggest useful changes?

**One proposal in 15 rows (6.7%) with the default ranking (`--top 5`).** HTTPX had one development dependency worth testing for removal. Rich and Scrapy had none that met the criteria below. This pilot found plenty of uses outside ordinary import statements. A small footprint alone was a poor predictor of easy savings.

This pilot did not evaluate `--replacement-candidates` or measure how much time a reviewer saved finding relevant code. We measured [the size of the first review prompt](evaluation.md) separately.

## What counted

Before reviewing these full checkouts we defined an opportunity as a concrete removal or replacement that could preserve required behavior and reduce maintenance. A reviewer needed to identify the change, its benefit and evidence for preserving the relevant behavior. A missing import, a possible standard library equivalent or a high score alone did not qualify.

One coding agent reviewed the declarations, source, tests, scripts, docs and CI configuration. **Propose** counts as one hit. **Keep** indicates a concrete reason to retain the package. **Unresolved** means more evidence is needed. Both latter outcomes count as zero. Precision@5 is hits divided by five, including ties in the order printed. No upstream maintainers validated these labels and no upstream files were changed.

| Full repository at a fixed revision | Parsed files | Declared | Previous Precision@5 | Revised Precision@5 |
|---|---:|---:|---:|---:|
| [HTTPX 0.28.1](https://github.com/encode/httpx/blob/26d48e0634e6ee9cdc0533996db289ce4b430177/requirements.txt) | 60 | 27 | 1/5 | 1/5 |
| [Rich 14.2.0](https://github.com/Textualize/rich/blob/494f83c923ca54ecc943bf5e60c0004e65fbb54e/pyproject.toml) | 190 | 10 | 0/5 | 0/5 |
| [Scrapy 2.13.3](https://github.com/scrapy/scrapy/blob/155a504f24b9dd180b8786a4fa709f87cfe8fb66/pyproject.toml) | 361 | 18 | 0/5 | 0/5 |

**The only hit came from a tie.** Eleven of the 15 revised rows scored 100. In HTTPX alone, six packages shared that score. Alphabetical order put `trio-typing` fifth and `twine` sixth. The score gave no reason to prefer one over the other.

## Review notes in revised rank order

| HTTPX | Decision | Evidence |
|---|---|---|
| build | Keep | [The release script](https://github.com/encode/httpx/blob/26d48e0634e6ee9cdc0533996db289ce4b430177/scripts/build#L11) runs `python -m build`. |
| mkautodoc | Keep | [The documentation configuration](https://github.com/encode/httpx/blob/26d48e0634e6ee9cdc0533996db289ce4b430177/mkdocs.yml#L58) enables the Markdown extension. |
| mkdocs | Keep | [The build script](https://github.com/encode/httpx/blob/26d48e0634e6ee9cdc0533996db289ce4b430177/scripts/build#L13) builds the documentation. |
| mkdocs-material | Keep | [The site theme](https://github.com/encode/httpx/blob/26d48e0634e6ee9cdc0533996db289ce4b430177/mkdocs.yml#L5-L7) is Material. |
| trio-typing | Propose | Try dropping [one pinned development requirement](https://github.com/encode/httpx/blob/26d48e0634e6ee9cdc0533996db289ce4b430177/requirements.txt#L26-L27). The pinned Trio ships type information. The type checks below passed without the additional stubs. |

| Rich | Decision | Evidence |
|---|---|---|
| black | Keep | [Formatting targets](https://github.com/Textualize/rich/blob/494f83c923ca54ecc943bf5e60c0004e65fbb54e/Makefile#L6-L8) invoke Black directly. |
| pre-commit | Keep | [Contributor instructions](https://github.com/Textualize/rich/blob/494f83c923ca54ecc943bf5e60c0004e65fbb54e/CONTRIBUTING.md#L131-L134) recommend the configured hooks. |
| pytest-cov | Keep | [CI](https://github.com/Textualize/rich/blob/494f83c923ca54ecc943bf5e60c0004e65fbb54e/.github/workflows/pythonpackage.yml#L45) uses the coverage plugin's options. |
| mypy | Keep | [The type check](https://github.com/Textualize/rich/blob/494f83c923ca54ecc943bf5e60c0004e65fbb54e/Makefile#L10) invokes mypy. |
| ipywidgets | Keep | [Jupyter output](https://github.com/Textualize/rich/blob/494f83c923ca54ecc943bf5e60c0004e65fbb54e/rich/live.py#L252-L259) uses the [optional extra](https://github.com/Textualize/rich/blob/494f83c923ca54ecc943bf5e60c0004e65fbb54e/pyproject.toml#L33-L37). Plain output would lose functionality. |

| Scrapy | Decision | Evidence |
|---|---|---|
| cssselect | Unresolved | [Version reporting](https://github.com/scrapy/scrapy/blob/155a504f24b9dd180b8786a4fa709f87cfe8fb66/tests/test_command_version.py#L31) expects it. Check the supported Parsel dependency range and CSS behavior before relying on a transitive installation. |
| pydispatcher | Keep | [CPython marker](https://github.com/scrapy/scrapy/blob/155a504f24b9dd180b8786a4fa709f87cfe8fb66/pyproject.toml#L27) for [signal dispatch](https://github.com/scrapy/scrapy/blob/155a504f24b9dd180b8786a4fa709f87cfe8fb66/scrapy/signalmanager.py#L5). |
| pypydispatcher | Keep | [PyPy marker](https://github.com/scrapy/scrapy/blob/155a504f24b9dd180b8786a4fa709f87cfe8fb66/pyproject.toml#L28) for the same import. [Installation notes](https://github.com/scrapy/scrapy/blob/155a504f24b9dd180b8786a4fa709f87cfe8fb66/docs/intro/install.rst#L230-L234) describe the failure when it is missing. |
| defusedxml | Keep | [XML-RPC initialization](https://github.com/scrapy/scrapy/blob/155a504f24b9dd180b8786a4fa709f87cfe8fb66/scrapy/http/request/rpc.py#L13-L18) applies a module-level patch. One reference changes subsequent behavior. |
| service-identity | Keep | [TLS handling](https://github.com/scrapy/scrapy/blob/155a504f24b9dd180b8786a4fa709f87cfe8fb66/scrapy/core/downloader/tls.py#L72-L74) catches a specific certificate exception. |

The [previous version](https://github.com/chirale/depkiller/tree/9b05e8b) placed `pyopenssl` third in Scrapy and omitted `service-identity`. **Keep** applies to both. After mapping [`OpenSSL`](https://github.com/scrapy/scrapy/blob/155a504f24b9dd180b8786a4fa709f87cfe8fb66/scrapy/core/downloader/tls.py#L4) to `pyopenssl`, the scanner attributed 52 references in seven files. The revised report also marks the shared `pydispatch` import and Rich's Jupyter extra. These corrections improved the evidence without increasing Precision@5.

## Checking the HTTPX proposal

[trio-typing provides stubs](https://pypi.org/project/trio-typing/0.10.0/) that mypy can use without an explicit import. HTTPX uses [`trio.Event`](https://github.com/encode/httpx/blob/26d48e0634e6ee9cdc0533996db289ce4b430177/httpx/_transports/asgi.py#L12-L14) and [`trio.sleep`](https://github.com/encode/httpx/blob/26d48e0634e6ee9cdc0533996db289ce4b430177/tests/concurrency.py#L13). We compared the same environment with and without `trio-typing==0.10.0`, using mypy 1.13.0 and Trio 0.27.0 on CPython 3.12.16 for Windows.

Both runs passed on all 60 files for each mypy target from 3.8 through 3.12. With the stubs removed, Trio had a `py.typed` marker and mypy still resolved concrete types for both APIs. Since HTTPX sets `ignore_missing_imports = true`, we also checked that mypy caught two deliberately invalid calls. It rejected both calls on every target with and without the stubs.

The target flags simulate Python versions on one interpreter. A maintainer should repeat the check on the project's [actual CI matrix](https://github.com/encode/httpx/blob/26d48e0634e6ee9cdc0533996db289ce4b430177/.github/workflows/test-suite.yml) before merging a change. We did not run the upstream application test suites.

To repeat this comparison, create a disposable Python 3.12 environment. Install the following dependencies with the package resolver limited to releases before 2024-12-10, as in this run. From the pinned HTTPX checkout, run the type check for each target, remove only `trio-typing` from that environment and repeat.

```sh
uv pip install --only-binary=:all: --exclude-newer 2024-12-10 \
  "httpx[brotli,cli,http2,socks,zstd]==0.28.1" chardet==5.2.0 "coverage[toml]==7.6.1" \
  cryptography==44.0.0 mypy==1.13.0 pytest==8.3.4 trio==0.27.0 trio-typing==0.10.0 \
  trustme==1.2.0 uvicorn==0.32.1
for target in 3.8 3.9 3.10 3.11 3.12
do
  python -I -m mypy --no-incremental --python-version "$target" httpx tests
  # Expect two errors here, call-arg and arg-type.
  python -I -m mypy --no-incremental --python-version "$target" -c "import trio
async def probe() -> None:
    trio.Event(1)
    await trio.sleep('invalid')"
done
```

Run `uv pip uninstall trio-typing` in the disposable environment, then repeat just the loop.

## Reproduce the shortlists

Use the full repository revisions linked above. The [token measurements](evaluation.md) used smaller PyPI source archives with different contents. Run from each depkiller checkout with CPython 3.14 and an empty directory for installed packages.

```sh
mkdir ../empty-site
python -m depkiller ../httpx --top 5 --site-packages ../empty-site
python -m depkiller ../rich --top 5 --site-packages ../empty-site
python -m depkiller ../scrapy --top 5 --site-packages ../empty-site
```

This comparison isolates repository evidence. It does not measure the effect of live PyPI data or installed packages. The two versions were assessed on the same small sample, and two projects had already been examined in the token study. Validate any future weights on separate repositories with independently reviewed labels.
