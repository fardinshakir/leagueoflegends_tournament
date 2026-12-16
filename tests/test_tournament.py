"""The Swiss stage and knockout seeding, simulated for several team counts.

    python tests/test_tournament.py
"""
import random
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "discord_bot")]

import tournament as T  # noqa: E402


def play_swiss(n, rng, upset):
    """Run a whole Swiss stage; the better seed wins unless an upset (probability `upset`) happens."""
    seeds = {i: i for i in range(1, n + 1)}
    k, playoff = T.format_for(n)
    results, rounds = [], 0
    while True:
        pairs, bye = T.next_round(seeds, results, k)
        if not pairs:
            return seeds, results, k, playoff, rounds
        rounds += 1
        assert rounds <= 2 * k + 1, "a Swiss stage can't run longer than this"
        played = {frozenset((a, b)) for a, b, _ in results if b is not None}
        seen = set()
        for a, b, best_of in pairs:
            if frozenset((a, b)) in played:                                         # only when nobody has a fresh opponent left
                rec = T.records(seeds, results)
                live = [t for t in seeds if rec[t]["w"] < k and rec[t]["l"] < k and t != bye]
                assert T._pair(live, rec, rematches=False) is None, f"avoidable rematch {a} v {b} in round {rounds}"
            assert a not in seen and b not in seen, "a team plays once a round"
            seen |= {a, b}
            winner = min(a, b) if rng.random() > upset else max(a, b)
            results.append((a, b, winner))
        if bye is not None:
            assert bye not in seen
            results.append((bye, None, bye))


for n in (16, 8, 6, 7, 11, 12, 13, 20, 24):
    for upset in (0, 0.3, 0.5):
        for trial in range(25):
            seeds, results, k, playoff, rounds = play_swiss(n, random.Random(n * 1000 + trial), upset)
            rec = T.records(seeds, results)
            assert all(r["w"] == k or r["l"] == k for r in rec.values()), (n, "every team ends settled", rec)
            top = T.qualifiers(seeds, results, playoff)
            assert len(top) == playoff
            if n in (16, 8):                                                       # the exact Worlds shape: half the field, all on k wins
                assert all(rec[t]["w"] == k for t in top) and sum(r["w"] == k for r in rec.values()) == n // 2, (n, rec)

# 16 teams where the favourite always wins: 5 rounds at most, and the 3-0 teams are the top seeds
seeds, results, k, playoff, rounds = play_swiss(16, random.Random(1), 0)
assert rounds <= 5 and T.qualifiers(seeds, results, 8)[0] == 1

# best-of-3 exactly when a match can advance or eliminate a team
seeds = {i: i for i in range(1, 17)}
pairs, _ = T.next_round(seeds, [], 3)
assert len(pairs) == 8 and {bo for *_, bo in pairs} == {1}
results = [(a, b, a) for a, b, _ in pairs]                                         # round 1: the first team of each pair wins
pairs, _ = T.next_round(seeds, results, 3)
assert {bo for *_, bo in pairs} == {1}                                              # 1-0 v 1-0 and 0-1 v 0-1: nothing is decided yet
results += [(a, b, a) for a, b, _ in pairs]
pairs, _ = T.next_round(seeds, results, 3)
assert {bo for *_, bo in pairs} == {3} or any(bo == 1 for *_, bo in pairs)         # 2-0 and 0-2 teams now play for a place
rec = T.records(seeds, results)
for a, b, bo in pairs:
    assert bo == (3 if any(rec[t]["w"] == 2 or rec[t]["l"] == 2 for t in (a, b)) else 1)

# knockout: standing order 1..8 plays 1v8, 4v5, 2v7, 3v6; semifinals and the final are best-of-5
ko = T.knockout_round_one(list("ABCDEFGH"))
assert [(a, b) for a, b, *_ in ko] == [("A", "H"), ("D", "E"), ("B", "G"), ("C", "F")] and {bo for *_, bo in ko} == {3}
assert [T.knockout_best_of(r, 3) for r in (1, 2, 3)] == [3, 5, 5]
try:
    T.format_for(5)
    raise AssertionError("fewer than 6 teams can't run this format")
except ValueError:
    pass
print("ok")
