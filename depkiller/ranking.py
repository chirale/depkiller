"""Local eligibility and optional ecosystem weighting are separate decisions."""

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

    @property
    def matrix_adjustment(self) -> int:
        if self.downloads is None or self.age_days is None:
            return 0
        # Rows: low, medium, high monthly downloads. Columns: fresh, aging, stale.
        matrix = ((0, 5, 15), (-5, 0, 5), (-10, -5, 0))
        row = (self.downloads >= 1_000) + (self.downloads >= 100_000)
        column = (self.age_days >= 365) + (self.age_days >= 730)
        return matrix[row][column]

    @property
    def maintainer_bonus(self) -> int:
        # Organization teams can have publishing rights outside the direct roster.
        if self.organization_owned:
            return 0
        return {1: 5, 2: 2}.get(self.maintainers, 0)

    @property
    def adjustment(self) -> int:
        return self.matrix_adjustment + self.maintainer_bonus


@dataclass
class Candidate:
    usage: Usage
    local: int
    signals: Signals = Signals()

    @property
    def score(self) -> int:
        return max(0, self.local + self.usage.network.bonus + self.signals.adjustment)

    @property
    def risk(self) -> str:
        # Network access and concentrated publishing rights raise review priority only.
        removal_score = self.local + self.signals.matrix_adjustment
        if removal_score < 60 or self.usage.flags or self.usage.tool:
            return "high"
        if removal_score < 80:
            return "medium"
        return "low"


def underuse(usage: Usage, total_files: int) -> int:
    files = len(usage.files)
    cost = (
        min(36, 12 * log2(1 + files))
        + min(36, 10 * log2(1 + usage.symbols.total()))
        + min(20, 7 * log2(1 + len(usage.symbols)))
        + 8 * files / max(1, total_files)
    )
    # Configured tools can be essential even if the Python code never imports them.
    return max(0, 100 - round(cost) - (25 if usage.tool else 0))


def rank(candidates: list[Candidate]) -> list[Candidate]:
    return sorted(candidates, key=lambda c: (-c.score, -c.local, c.usage.name))
