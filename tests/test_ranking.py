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

    def test_matrix_boundaries_and_missing_values(self):
        for downloads, expected in [
            (0, (0, 5, 15)),
            (999, (0, 5, 15)),
            (1_000, (-5, 0, 5)),
            (99_999, (-5, 0, 5)),
            (100_000, (-10, -5, 0)),
        ]:
            for days, column in [(0, 0), (364, 0), (365, 1), (729, 1), (730, 2)]:
                data = Signals(downloads=downloads, age_days=days)
                self.assertEqual(data.adjustment, expected[column])
        self.assertEqual(Signals(downloads=0).adjustment, 0)
        self.assertEqual(Signals(age_days=1000).adjustment, 0)
        self.assertEqual(Signals().adjustment, 0)

    def test_rank_changes_and_tie_breaks(self):
        a = Candidate(Usage("a", []), 70)
        b = Candidate(Usage("b", []), 65)
        c = Candidate(Usage("c", []), 70)
        self.assertEqual(rank([c, b, a]), [a, c, b])
        b.signals = Signals(downloads=10, age_days=750)
        self.assertEqual(b.risk, "low")
        a.signals = Signals(downloads=200_000, age_days=0)
        self.assertEqual(a.risk, "medium")
        self.assertEqual(rank([a, b, c]), [b, c, a])
        b.signals = Signals(downloads=10, age_days=370)
        self.assertEqual(rank([b, a, c]), [c, b, a])
        a.local = 0
        self.assertEqual(a.score, 0)
        self.assertEqual(a.risk, "high")

    def test_maintainer_bonus_is_independent_and_bounded(self):
        for count, bonus in [(None, 0), (0, 0), (1, 5), (2, 2), (3, 0), (40, 0)]:
            with self.subTest(count=count):
                self.assertEqual(Signals(maintainers=count).adjustment, bonus)
                stale = Signals(downloads=200, age_days=800, maintainers=count)
                self.assertEqual(stale.adjustment, 15 + bonus)
                recent = Signals(downloads=200_000, age_days=30, maintainers=count)
                self.assertEqual(recent.adjustment, -10 + bonus)
                team = Signals(maintainers=count, organization_owned=True)
                self.assertEqual(team.adjustment, 0)

    def test_maintainers_change_review_order_without_lowering_removal_risk(self):
        solo = Candidate(Usage("solo", []), 56, Signals(maintainers=1))
        shared = Candidate(Usage("shared", []), 60, Signals(maintainers=3))
        self.assertEqual(rank([shared, solo]), [solo, shared])
        self.assertEqual(solo.score, 61)
        self.assertEqual(solo.risk, "high")
        pair = Candidate(Usage("pair", []), 78, Signals(maintainers=2))
        self.assertEqual(pair.score, 80)
        self.assertEqual(pair.risk, "medium")
