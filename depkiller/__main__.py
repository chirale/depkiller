"""Support invocation from a checkout before any version-specific imports."""

import sys

if __name__ == "__main__":
    if sys.version_info < (3, 14):  # noqa: UP036 - a checkout bypasses Requires-Python
        sys.exit(f"depkiller requires Python 3.14+ (running {sys.version.split()[0]}).")

    from .cli import main

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
