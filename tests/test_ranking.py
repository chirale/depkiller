import unittest
from collections import Counter

from depkiller.ranking import Candidate, Signals, rank, underuse
from depkiller.scan import Usage


class RankingTests(unittest.TestCase):
    def test_local_cost_is_bounded_and_monotone(self):
        dep = Usage("lib", [])
        self.assertEqual(underuse(dep, 0), 100)
        dep.files.add("a.py")
        self.assertEqual(underuse(dep, 1), 80)
        dep.symbols["lib.a"] = 1
        self.assertEqual(underuse(dep, 1), 63)
        self.assertEqual(underuse(dep, 10), 70)
        dep.symbols["lib.a"] = 2
        repeated = underuse(dep, 10)
        self.assertLess(repeated, 70)
        dep.symbols = Counter(["lib.a", "lib.b"])
        broader = underuse(dep, 10)
        self.assertLess(broader, repeated)
        dep.files.add("b.py")
        self.assertLess(underuse(dep, 10), broader)
        dep.files.update(str(i) for i in range(8))
        dep.symbols.update({str(i): 30 for i in range(10)})
        self.assertEqual(underuse(dep, 10), 0)

    def test_registry_context_never_reorders_rows_or_breaks_ties(self):
        a = Candidate(Usage("a", []), 70)
        b = Candidate(Usage("b", []), 65)
        c = Candidate(Usage("c", []), 70)
        self.assertEqual(rank([c, b, a]), [a, c, b])
        a.signals = Signals(downloads=200_000, age_days=0, maintainers=20)
        b.signals = Signals(downloads=10, age_days=750, maintainers=1)
        c.signals = Signals(downloads=0, age_days=365, maintainers=2)
        ordered = rank([b, c, a])
        self.assertEqual(ordered, [a, c, b])
        self.assertEqual([row.score for row in ordered], [70, 70, 65])
