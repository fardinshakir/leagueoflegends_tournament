"""Simulate a finished single-elimination tournament, to give the Bracket page realistic data to show.

Pure functions (no database): seed_dummy.py feeds in teams and stores what comes back.

Every game gets a JSON blob (this is the shape the web page reads, and the shape real results should be saved in):
    {"minutes": 31,
     "a": {"team_id": 3, "kills": 24, "towers": 9, "dragons": 4, "barons": 1, "gold": 61200},   # a = match.team_a
     "b": {...},
     "gold_diff": [0, 120, ...],      # team a's gold lead at each minute 0..minutes (negative = b ahead)
     "kills_a": [0, 0, 1, ...], "kills_b": [...],            # cumulative kills at each minute
     "bans": {"a": ["Zed", ...5 names], "b": [...]},          # champion display names
     "events": [{"t": 312, "type": "firstblood", "side": "a"},   # t = seconds into the game; type is one of
                {"t": 540, "type": "dragon", "side": "b"}, ...],  # firstblood | tower | dragon | baron | inhibitor | nexus
     "players": [{"side": "a", "discord_id": "900...", "lane": "TOP", "champion": "Garen",
                  "k": 5, "d": 2, "a": 7, "cs": 210, "gold": 12400, "damage": 18300, "vision": 31}, ...]}
(a/b totals also carry "inhibitors".) The web page tolerates games saved without bans/events/vision.
"""
from datetime import timedelta

LANES = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"]
KILL_W = {"TOP": .2, "JUNGLE": .2, "MIDDLE": .25, "BOTTOM": .25, "UTILITY": .1}
ASSIST_W = {"TOP": .15, "JUNGLE": .25, "MIDDLE": .15, "BOTTOM": .15, "UTILITY": .3}
CS_PER_MIN = {"TOP": 6.8, "JUNGLE": 5.4, "MIDDLE": 7.3, "BOTTOM": 7.7, "UTILITY": 1.3}
VISION_PER_MIN = {"TOP": .8, "JUNGLE": 1.3, "MIDDLE": .9, "BOTTOM": .8, "UTILITY": 2.4}


def seed_order(n):
    """Bracket positions so the top seeds can only meet late: 16 -> 1v16, 8v9, 4v13, 5v12, 2v15, 7v10, 3v14, 6v11."""
    order = [1]
    while len(order) < n:
        m = len(order) * 2 + 1
        order = [x for s in order for x in (s, m - s)]
    return order


def split(total, weights, rng):
    """Spread `total` events over the players according to `weights`."""
    counts = [0] * len(weights)
    for i in rng.choices(range(len(weights)), weights, k=total):
        counts[i] += 1
    return counts


def kill_timeline(count, minutes, rng):
    times = [min(minutes, int(rng.triangular(3, minutes, minutes * 0.75))) for _ in range(count)]   # fights get more frequent late
    return [sum(1 for t in times if t <= m) for m in range(minutes + 1)]


def gold_timeline(final_diff, minutes, rng):
    """A wobbly lead that starts at 0 and ends exactly at final_diff (a Brownian bridge, slow to build early)."""
    walk = [0.0]
    for _ in range(minutes):
        walk.append(walk[-1] + rng.gauss(0, 380))
    return [round(walk[i] - walk[-1] * i / minutes + final_diff * (i / minutes) ** 1.3) for i in range(minutes + 1)]


def objective_events(duration, win, lose, towers, dragons, barons, inhibitors, rng):
    """When each objective fell, in seconds. Counts per side come from the caller, so the totals always match."""
    ev = [{"t": rng.randint(110, 480), "type": "firstblood", "side": win if rng.random() < .6 else lose}]
    for side, n in towers.items():
        ev += [{"t": rng.randint(8 * 60, duration - 30), "type": "tower", "side": side} for _ in range(n)]
    sides = [s for s, n in dragons.items() for _ in range(n)]
    rng.shuffle(sides)
    gap = (duration - 6 * 60 - 60) / max(1, len(sides))                      # dragons spawn through the game, first at 5:00
    ev += [{"t": int(300 + gap * i + rng.uniform(0, gap * .5)), "type": "dragon", "side": s} for i, s in enumerate(sides)]
    for side, n in barons.items():
        ev += [{"t": rng.randint(20 * 60, duration - 30), "type": "baron", "side": side} for _ in range(n)]
    for side, n in inhibitors.items():
        ev += [{"t": rng.randint(int(duration * .6), duration - 20), "type": "inhibitor", "side": side} for _ in range(n)]
    ev.append({"t": duration, "type": "nexus", "side": win})
    return sorted(ev, key=lambda e: e["t"])


def play_game(a, b, a_wins, rng, ban_pool):
    """Returns (winner_team_id, duration_seconds, data) for one game between team dicts a and b."""
    minutes = rng.randint(22, 42)
    kw = rng.randint(14, 36)
    kl = rng.randint(5, kw - 1)                                    # the winner nearly always has more kills
    kills = {"a": kw if a_wins else kl, "b": kl if a_wins else kw}
    win, lose = ("a", "b") if a_wins else ("b", "a")

    players, gold = [], {}
    for side, team, opp in (("a", a, "b"), ("b", b, "a")):
        lanes = [m["lane"] for m in team["members"]]
        ks = split(kills[side], [KILL_W[x] for x in lanes], rng)
        ds = split(kills[opp], [1] * len(lanes), rng)
        assists = split(round(kills[side] * rng.uniform(1.4, 2.1)), [ASSIST_W[x] for x in lanes], rng)
        rows = []
        for m, k, d, asst in zip(team["members"], ks, ds, assists):
            cs = round(CS_PER_MIN[m["lane"]] * minutes * rng.uniform(.85, 1.1))
            g = round(k * 300 + asst * 150 + cs * 21 + minutes * 120 + rng.randint(0, 800))
            rows.append({"side": side, "discord_id": str(m["discord_id"]), "lane": m["lane"], "champion": rng.choice(m["champions"]),
                         "k": k, "d": d, "a": asst, "cs": cs, "gold": g, "vision": round(VISION_PER_MIN[m["lane"]] * minutes * rng.uniform(.8, 1.25)),
                         "damage": round(g * rng.uniform(1.1, 1.7) * (0.7 if m["lane"] == "UTILITY" else 1))})
        gold[side] = sum(r["gold"] for r in rows)
        players += rows
    if gold[win] <= gold[lose]:                                    # the winning team should be ahead on gold at the end
        bonus = gold[lose] - gold[win] + rng.randint(500, 3000)
        for r in (r for r in players if r["side"] == win):
            r["gold"] += bonus // 5
        gold[win] += bonus // 5 * 5

    towers = {win: rng.randint(6, 11)}
    towers[lose] = rng.randint(0, min(7, towers[win] - 2))
    dragons = {win: rng.randint(2, 5)}
    dragons[lose] = rng.randint(0, min(3, dragons[win] - 1))
    barons = {win: rng.randint(0, 2) if minutes >= 21 else 0, lose: 0}          # baron spawns at 20:00
    barons[lose] = rng.randint(0, 1) if barons[win] else 0
    inhibitors = {win: rng.randint(1, 3), lose: rng.randint(0, 1)}

    data = {"minutes": minutes}
    for side, team in (("a", a), ("b", b)):
        data[side] = {"team_id": team["id"], "kills": kills[side], "towers": towers[side], "dragons": dragons[side],
                      "barons": barons[side], "inhibitors": inhibitors[side], "gold": gold[side]}
    data["gold_diff"] = gold_timeline(gold["a"] - gold["b"], minutes, rng)
    data["kills_a"] = kill_timeline(kills["a"], minutes, rng)
    data["kills_b"] = kill_timeline(kills["b"], minutes, rng)
    data["players"] = players
    picked = {x["champion"] for x in players}
    bans = rng.sample([c for c in ban_pool if c not in picked], 10)             # nobody bans a champion that ends up played
    data["bans"] = {"a": bans[:5], "b": bans[5:]}
    duration = minutes * 60 + rng.randint(0, 59)
    data["events"] = objective_events(duration, win, lose, towers, dragons, barons, inhibitors, rng)
    return (a if a_wins else b)["id"], duration, data


def play_series(a, b, best_of, rng, ban_pool):
    """Returns the list of games [(winner_id, duration_s, data)]; the better seed is a slight favourite."""
    need = best_of // 2 + 1
    p_a = min(max(0.5 + 0.02 * (b["seed"] - a["seed"]), 0.3), 0.7)
    games, wins = [], {a["id"]: 0, b["id"]: 0}
    while max(wins.values()) < need:
        game = play_game(a, b, rng.random() < p_a, rng, ban_pool)
        wins[game[0]] += 1
        games.append(game)
    return games


def simulate(seeded, rng, start, ban_pool):
    """seeded: team dicts {id, members:[{discord_id, lane, champions}]} best seed first (a power of two of them);
    ban_pool: champion names that may be banned.
    Returns match dicts in (round, slot) order, each with its games, ready to insert."""
    n = len(seeded)
    rounds = n.bit_length() - 1
    best_of = lambda r: 1 if r == 1 else 5 if r == rounds else 3   # Bo1 early, Bo3 knockouts, Bo5 final
    field = [{**seeded[s - 1], "seed": s} for s in seed_order(n)]
    matches = []
    for r in range(1, rounds + 1):
        advancing = []
        for slot in range(len(field) // 2):
            a, b = field[2 * slot], field[2 * slot + 1]
            games = play_series(a, b, best_of(r), rng, ban_pool)
            winner = a if games[-1][0] == a["id"] else b
            matches.append({"round": r, "slot": slot, "team_a": a["id"], "team_b": b["id"], "seed_a": a["seed"], "seed_b": b["seed"],
                            "best_of": best_of(r), "winner": winner["id"], "status": "done",
                            "scheduled_at": (start + timedelta(days=r - 1, minutes=90 * slot)).isoformat(), "games": games})
            advancing.append(winner)
        field = advancing
    return matches
