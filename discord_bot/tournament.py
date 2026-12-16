"""The Worlds-style format: a Swiss stage, then a single-elimination knockout. Pure functions: no Discord, no database.

Swiss: every round pairs teams with the same record (closest in standing first, never a rematch). A team that reaches `k` wins
advances and one that reaches `k` losses is out, so teams stop playing once they're settled. Matches that can advance or
eliminate a team are best-of-3, the rest best-of-1. The best `playoff` teams then play a single-elimination knockout, seeded by
Swiss placement (1v8, 4v5, 2v7, 3v6 for eight).

16 teams or more play the real Worlds shape (3 wins / 3 losses, 8 advance); 6 to 11 play 2 wins / 2 losses with 4 advancing.
Team counts that don't split evenly work too: an odd group gives one team a bye (counted as a win), and if the settled teams
don't fill the knockout exactly, the best remaining records fill it.

A result is (a, b, winner) with team ids; a bye is (a, None, a). `seeds` maps team id -> seed (1 is the strongest).
"""
from database.bracket_sim import seed_order



def knockout_best_of(round_no, rounds):
    """Series length per knockout round: best-of-3 until the semifinals, best-of-5 from there. (Change this to taste.)"""
    return 5 if round_no >= rounds - 1 else 3


def format_for(n):
    """(k, playoff): wins or losses that settle a team, and how many teams reach the knockout."""
    if n < 6:
        raise ValueError("A tournament needs at least 6 teams.")
    return (3, 8) if n >= 12 else (2, 4)


def records(seeds, results):
    rec = {t: {"w": 0, "l": 0, "opp": [], "bye": False} for t in seeds}
    for a, b, winner in results:
        if b is None:
            rec[a]["w"] += 1
            rec[a]["bye"] = True
            continue
        for me, other in ((a, b), (b, a)):
            rec[me]["opp"].append(other)
            rec[me]["w" if winner == me else "l"] += 1
    return rec


def standings(seeds, results):
    """Team ids, best first: most wins, then fewest losses (so 3-0 ranks above 3-2), then the strongest opponents, then the better seed."""
    rec = records(seeds, results)
    buchholz = {t: sum(rec[o]["w"] for o in rec[t]["opp"]) for t in rec}
    return sorted(seeds, key=lambda t: (-rec[t]["w"], rec[t]["l"], -buchholz[t], seeds[t]))


def _pair(teams, rec, rematches):
    """Pair everyone in order: the first team gets the closest record that it hasn't played (None if it can't be done)."""
    if not teams:
        return []
    a, rest = teams[0], teams[1:]
    distance = lambda i: abs(rec[a]["w"] - rec[rest[i]]["w"]) + abs(rec[a]["l"] - rec[rest[i]]["l"])
    for i in sorted(range(len(rest)), key=lambda i: (distance(i), i)):
        if not rematches and rest[i] in rec[a]["opp"]:
            continue
        tail = _pair(rest[:i] + rest[i + 1:], rec, rematches)
        if tail is not None:
            return [(a, rest[i])] + tail
    return None


def next_round(seeds, results, k):
    """The next Swiss round: ([(a, b, best_of), ...], bye team or None). Empty once every team is settled."""
    rec = records(seeds, results)
    live = [t for t in standings(seeds, results) if rec[t]["w"] < k and rec[t]["l"] < k]
    live.sort(key=lambda t: (-rec[t]["w"], rec[t]["l"]))                     # same record together, standing order kept inside
    if len(live) < 2:
        return [], None
    bye = None
    if len(live) % 2:
        bye = next((t for t in reversed(live) if not rec[t]["bye"]), live[-1])
        live.remove(bye)
    pairs = _pair(live, rec, rematches=False)
    if pairs is None:                                                         # only possible late in an odd-sized field
        pairs = _pair(live, rec, rematches=True)
    best_of = lambda a, b: 3 if any(rec[t]["w"] == k - 1 or rec[t]["l"] == k - 1 for t in (a, b)) else 1
    return [(a, b, best_of(a, b)) for a, b in pairs], bye


def qualifiers(seeds, results, playoff):
    return standings(seeds, results)[:playoff]


def knockout_round_one(qualified):
    """First knockout round from the qualifiers in standing order: [(team a, team b, seed a, seed b, best_of)] in bracket order."""
    order = seed_order(len(qualified))
    rounds = len(qualified).bit_length() - 1
    return [(qualified[order[i] - 1], qualified[order[i + 1] - 1], order[i], order[i + 1], knockout_best_of(1, rounds))
            for i in range(0, len(order), 2)]
