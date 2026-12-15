"""Pure helpers for /team create: lanes and rank averaging (no Discord, no database)."""
from riot import DIVISIONS, TIERS

LANES = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"]
ALL_TIERS = TIERS + ["GRANDMASTER", "CHALLENGER"]   # riot.py lumps the top three together; the API doesn't
DIV_NAMES = ["IV", "III", "II", "I"]


def rank_value(p):
    """One number per rank (tier, then division, then LP) so ranks can be averaged. None if unranked."""
    if not p["tier"]:
        return None
    i = ALL_TIERS.index(p["tier"])
    return i * 400 + (0 if i >= 7 else DIVISIONS[p["division"]] * 100) + (p["lp"] or 0)


def rank_name(value):
    """An average rank number back to a name, e.g. 1450 -> 'Gold II', 3300 -> 'Master'."""
    i = min(int(value // 400), len(ALL_TIERS) - 1)
    return ALL_TIERS[i].title() if i >= 7 else f"{ALL_TIERS[i].title()} {DIV_NAMES[int(value % 400 // 100)]}"


def team_average(players, pool_avg):
    """Average rank of a team. An unranked player counts at pool_avg (the average of all registered players)."""
    vals = [rank_value(p) for p in players]
    vals = [pool_avg if v is None else v for v in vals]
    vals = [v for v in vals if v is not None]
    return sum(vals) / len(vals) if vals else None


if __name__ == "__main__":
    P = lambda name, main=None, second=None, tier=None, div=None, lp=None: dict(
        game_name=name, main_role=main, secondary_role=second, tier=tier, division=div, lp=lp)
    assert rank_value(P("x")) is None
    assert rank_value(P("x", tier="GOLD", div="II", lp=50)) == 3 * 400 + 200 + 50
    assert rank_value(P("x", tier="CHALLENGER", div="I", lp=900)) == 9 * 400 + 900
    assert rank_name(1450) == "Gold II" and rank_name(0) == "Iron IV" and rank_name(3100) == "Master" and rank_name(4500) == "Challenger"
    g = P("g", tier="GOLD", div="II", lp=50)                              # 1450
    assert team_average([g, g], 0) == 1450
    assert team_average([g, P("u")], 1050) == 1250                         # unranked counted at the pool average
    assert team_average([P("u")], None) is None
    print("ok")
