"""Rank by observed usage. Network and registry data provide context only."""

from dataclasses import dataclass
from math import log2

from .scan import Usage


@dataclass(frozen=True)
class Signals:
    summary: str = ""
    downloads: int | None = None
    age_days: int | None = None
    maintainers: int | None = None
    organization_owned: bool = False


@dataclass
class Candidate:
    usage: Usage
    score: int
    signals: Signals = Signals()


def underuse(usage: Usage, total_files: int) -> int:
    """Higher values indicate a smaller observed footprint, regardless of replacement cost."""
    files = len(usage.files)
    cost = (
        min(36, 12 * log2(1 + files))
        + min(36, 10 * log2(1 + usage.symbols.total()))
        + min(20, 7 * log2(1 + len(usage.symbols)))
        + 8 * files / max(1, total_files)
    )
    # Configured tools can be essential even if the Python code never imports them.
    return max(0, 100 - round(cost) - (25 if usage.tool else 0))


def rank(candidates: list[Candidate], *, replacements: bool = False) -> list[Candidate]:
    # Keep the score interpretable even when prioritizing narrow interfaces.
    return sorted(
        candidates,
        key=lambda c: (replacements and len(c.usage.symbols) > 2, -c.score, c.usage.name),
    )
