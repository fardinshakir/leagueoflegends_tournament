"""Fill the DB with 100 fake players, 20 balanced 5-player teams and a finished 16-team bracket for testing the web pages.

    python database/seed_dummy.py           # (re)create the dummy data
    python database/seed_dummy.py --swiss   # the real format: a 16-team Swiss stage, then the top 8 in a knockout, all played
    python database/seed_dummy.py --swiss --live   # the same, stopped in Swiss round 3 with one match live
    python database/seed_dummy.py --live    # the same, but the tournament is only partway through: a live match, upcoming ones, TBD slots
    python database/seed_dummy.py --clear   # remove it again

Dummy rows are flagged so your real players are never touched: puuid starts with "dummy-" and the
discord_id is 9e17 + n. Re-running replaces the old dummy data.
"""
import json
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "discord_bot"))
sys.path.insert(0, str(ROOT / "database"))
import bracket_sim  # noqa: E402
from database.db import connect  # noqa: E402
from riot import DIVISIONS, TIERS, label, score  # noqa: E402

ALL_TIERS = TIERS + ["GRANDMASTER", "CHALLENGER"]               # riot.py lumps the top three; the API does not
ID_BASE = 900_000_000_000_000_000
N_TEAMS, TEAM_SIZE = 20, 5
LANES = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"]
TEAM_NAMES = ["Void Walkers", "Crimson Tide", "Neon Dragons", "Iron Wolves", "Storm Riders", "Lunar Syndicate",
              "Frost Giants", "Solar Flare", "Shadow Cartel", "Golden Aces", "Silent Hawks", "Rapid Fire",
              "Mystic Order", "Dark Horses", "Phoenix Rising", "Blue Sentinels", "Red Wolves", "Night Owls",
              "Thunder Cats", "Ember Guard"]
ADJ = ["Shadow", "Void", "Crimson", "Silent", "Frost", "Storm", "Lunar", "Solar", "Neon", "Iron", "Mystic", "Rapid", "Wild", "Golden", "Dark"]
NOUN = ["Fox", "Wolf", "Raven", "Blade", "Hawk", "Viper", "Mage", "Knight", "Ghost", "Titan", "Drake", "Sage", "Rogue", "Specter", "Phoenix"]
CHAMPS = {
    "TOP": ["Garen", "Darius", "Fiora", "Camille", "Malphite", "Ornn", "Jax", "Sett", "Renekton", "Irelia"],
    "JUNGLE": ["Lee Sin", "Elise", "Vi", "Kha'Zix", "Jarvan IV", "Amumu", "Graves", "Hecarim", "Nidalee", "Sejuani"],
    "MIDDLE": ["Ahri", "Zed", "Yasuo", "Syndra", "Orianna", "Viktor", "Katarina", "Lux", "Akali", "Cassiopeia"],
    "BOTTOM": ["Jinx", "Caitlyn", "Ezreal", "Vayne", "Kai'Sa", "Ashe", "Miss Fortune", "Jhin", "Lucian", "Tristana"],
    "UTILITY": ["Thresh", "Lulu", "Nautilus", "Leona", "Soraka", "Blitzcrank", "Janna", "Nami", "Braum", "Morgana"],
}
# per-role averages: (kills, deaths, assists, cs/min, vision/min)
ROLE_STATS = {"TOP": (5.5, 4.6, 5.0, 6.8, 0.8), "JUNGLE": (5.0, 4.8, 8.0, 5.2, 1.3), "MIDDLE": (6.5, 4.6, 6.5, 7.2, 0.9),
              "BOTTOM": (7.0, 4.7, 6.0, 7.6, 0.8), "UTILITY": (1.8, 4.8, 11.0, 1.2, 2.4)}
TIER_WEIGHTS = [6, 12, 20, 22, 18, 10, 7, 3, 1, 1]            # Iron .. Challenger
PLATFORMS = ["na1"] * 12 + ["euw1"] * 4 + ["kr"] * 2 + ["eun1", "oc1"]


def rank_value(tier, div, lp):
    i = ALL_TIERS.index(tier)
    return i * 400 + (0 if i >= 7 else DIVISIONS[div] * 100) + lp


def make_player(n, role, rng, version, used):
    ranked = rng.random() > 0.06
    ti = rng.choices(range(len(ALL_TIERS)), TIER_WEIGHTS)[0] if ranked else None
    tier = ALL_TIERS[ti] if ranked else None
    div = rng.choice(list(DIVISIONS)) if ranked and ti < 7 else ("I" if ranked else None)
    lp = (rng.randint(0, 99) if ti < 7 else rng.randint(20, 900)) if ranked else None
    strength = (ti if ranked else 2) / 9                          # 0..1, drives the performance numbers
    games = rng.randint(40, 400) if ranked else 0
    wr = min(max(rng.gauss(0.47 + 0.07 * strength, 0.035), 0.38), 0.68)
    wins = round(games * wr)
    losses = games - wins

    flex = rng.random() < 0.35 and ranked
    fti = min(max(ti + rng.choice([-1, 0, 1]), 0), 6) if flex else None
    fgames = rng.randint(10, 60) if flex else 0
    fwins = round(fgames * rng.uniform(0.42, 0.6))

    k, d, a, cs, vis = ROLE_STATS[role]
    skill = 0.85 + 0.35 * strength
    avg_k, avg_d, avg_a = (round(max(0.3, rng.gauss(k * skill, 0.5)), 1), round(max(1.0, rng.gauss(d / skill, 0.4)), 1),
                           round(max(0.5, rng.gauss(a * skill, 0.8)), 1))
    others = [r for r in LANES if r != role]
    pool = CHAMPS[role]
    champs = []
    for pts, name in zip(sorted((rng.randint(20_000, 650_000) for _ in range(3)), reverse=True), rng.sample(pool, 3)):
        champs.append({"name": name, "games": pts // 4000 + 1, "wins": (pts // 4000 + 1) // 2})

    platform = rng.choice(PLATFORMS)
    tag = rng.choice([platform.upper(), f"{rng.randint(0, 9999):04d}"])
    name = f"{rng.choice(ADJ)}{rng.choice(NOUN)}{rng.choice(['', '', str(rng.randint(1, 99))])}"
    while (name.lower(), tag.lower()) in used:                    # Riot IDs must be unique
        name += str(rng.randint(0, 9))
    used.add((name.lower(), tag.lower()))
    sc = score(tier, div, lp, wins, losses)
    now = datetime.now(timezone.utc)
    return {
        "discord_id": ID_BASE + n, "puuid": f"dummy-{n:03d}",
        "game_name": name, "tag_line": tag,
        "platform": platform, "summoner_level": min(30 + games // 2 + rng.randint(0, 120), 600),
        "icon_url": f"https://ddragon.leagueoflegends.com/cdn/{version}/img/profileicon/{rng.randint(0, 29)}.png",
        "tier": tier, "division": div, "lp": lp, "wins": wins, "losses": losses, "win_rate": wins / games if games else None,
        "flex_tier": ALL_TIERS[fti] if flex else None, "flex_division": rng.choice(list(DIVISIONS)) if flex else None,
        "flex_lp": rng.randint(0, 99) if flex else None, "flex_wins": fwins, "flex_losses": fgames - fwins,
        "mastery_score": rng.randint(150, 900), "top_champions": json.dumps(champs),
        "recent_games": 20, "recent_win_rate": round(min(max(rng.gauss(wr, 0.1), 0.1), 0.9), 2),
        "avg_kda": round((avg_k + avg_a) / avg_d, 2), "avg_kills": avg_k, "avg_deaths": avg_d, "avg_assists": avg_a,
        "avg_cs_per_min": round(max(0.5, rng.gauss(cs + 0.8 * strength * (cs > 3), 0.4)), 2),
        "avg_vision_per_min": round(max(0.2, rng.gauss(vis, 0.2)), 2),
        "main_role": role, "secondary_role": rng.choice(others) if rng.random() < 0.65 else None,
        "assigned_score": sc, "assigned_tier": label(sc),
        "rank_updated": (now - timedelta(hours=rng.randint(1, 72))).isoformat(),
        "verified": 1, "verified_at": (now - timedelta(days=rng.randint(0, 30))).isoformat(),   # registering now means proving the account
        "created_at": (now - timedelta(days=rng.randint(0, 30))).strftime("%Y-%m-%d %H:%M:%S"),
    }


def build_teams(players, rng):
    """One player per lane per team, balanced by rank.

    Start with a snake draft per lane, then swap same-lane players between random pairs of teams whenever
    that evens out total strength. (The snake alone leaves several divisions between the best and worst
    team: with 5 lanes the first team always gets the top pick in three of them.)"""
    strength = lambda p: rank_value(p["tier"], p["division"], p["lp"]) if p["tier"] else 0
    teams = [[] for _ in range(N_TEAMS)]
    for i, lane in enumerate(LANES):
        pool = sorted((p for p in players if p["main_role"] == lane), key=strength, reverse=True)
        order = range(N_TEAMS) if i % 2 == 0 else reversed(range(N_TEAMS))    # snake: reverse direction each lane
        for team, p in zip(order, pool):
            teams[team].append((lane, p))                                      # so teams[t][i] is lane i
    totals = [sum(strength(p) for _, p in t) for t in teams]
    mean = sum(totals) / N_TEAMS
    for _ in range(20_000):
        a, b = rng.sample(range(N_TEAMS), 2)
        i = rng.randrange(len(LANES))
        pa, pb = teams[a][i][1], teams[b][i][1]
        d = strength(pb) - strength(pa)                                        # strength a gains, b loses
        if (totals[a] + d - mean) ** 2 + (totals[b] - d - mean) ** 2 < (totals[a] - mean) ** 2 + (totals[b] - mean) ** 2:
            teams[a][i], teams[b][i] = (LANES[i], pb), (LANES[i], pa)
            totals[a] += d
            totals[b] -= d
    return teams


def clear(con):
    marks = ", ".join("?" * len(TEAM_NAMES))
    ids = f"SELECT id FROM teams WHERE name IN ({marks})"
    con.execute(f"DELETE FROM matches WHERE team_a IN ({ids}) OR team_b IN ({ids})", TEAM_NAMES * 2)   # cascades to games
    con.execute("DELETE FROM matches WHERE team_a IS NULL AND team_b IS NULL")                          # knockout rounds nobody has reached
    con.execute("DELETE FROM players WHERE puuid LIKE 'dummy-%'")            # cascades to team_members
    con.executemany("DELETE FROM teams WHERE name = ?", [(n,) for n in TEAM_NAMES])
    con.commit()


def make_live(matches):
    """Rewind a finished bracket to two rounds before the end: the next round has one match live (a best-of series is 1-0 up)
    and the rest scheduled, and everything after that is still to be decided."""
    now = datetime.now(timezone.utc)
    last = max(m["round"] for m in matches)
    cut = max(last - 2, 1)                                                     # rounds up to this one stay finished
    upcoming = 0
    for m in matches:
        if m["round"] <= cut:
            continue
        m["winner"] = None
        if m["round"] == cut + 1:
            live = m["slot"] == 0
            m["status"] = "live" if live else "scheduled"
            m["games"] = m["games"][:1] if live and m["best_of"] > 1 else []
            m["scheduled_at"] = (now - timedelta(minutes=20) if live else now + timedelta(hours=2 * (upcoming := upcoming + 1))).isoformat()
        else:                                                                  # its teams depend on matches nobody has played yet
            m.update(team_a=None, team_b=None, seed_a=None, seed_b=None, status="scheduled", games=[],
                     scheduled_at=(now + timedelta(days=m["round"] - cut)).isoformat())
    return matches


def swiss_demo(con, info, rng, ban_pool, live):
    """Play the real format with the same code the bot uses: Swiss rounds, then the knockout. With live, stop in round 3."""
    import bracketing
    field = sorted(info, key=lambda t: (-t["strength"], t["name"]))[:16]
    for i, t in enumerate(field, 1):
        t["seed"] = i
    by_id = {t["id"]: t for t in field}
    bracketing.start(con, [t["id"] for t in field])
    played = 0
    while True:
        open_ = con.execute("SELECT * FROM matches WHERE status != 'done' AND team_a IS NOT NULL AND team_b IS NOT NULL ORDER BY stage, round, slot").fetchall()
        if not open_:
            return played
        m = open_[0]
        if live and m["stage"] == "swiss" and m["round"] == 3:
            with con:
                con.execute("UPDATE matches SET status = 'live', started_at = ? WHERE id = ?", (bracketing.now(), m["id"]))
            return played
        for winner, duration, data in bracket_sim.play_series(by_id[m["team_a"]], by_id[m["team_b"]], m["best_of"], rng, ban_pool):
            played += 1
            if bracketing.record_game(con, m["id"], f"DUMMY_{played}", data, winner, duration)["done"]:
                break


def main():
    con = connect()
    if "--clear" in sys.argv:
        clear(con)
        print("dummy data removed")
        return
    print(build(con, "--swiss" in sys.argv, "--live" in sys.argv))


def build(con, swiss=False, live=False):
    """(Re)create the dummy data and return a one-line summary."""
    clear(con)
    rng = random.Random(42)                                                   # same data every run
    row = con.execute("SELECT icon_url FROM players WHERE icon_url LIKE '%/cdn/%' LIMIT 1").fetchone()
    version = row[0].split("/cdn/")[1].split("/")[0] if row else "16.24.1"
    roles = [lane for lane in LANES for _ in range(N_TEAMS * TEAM_SIZE // len(LANES))]
    rng.shuffle(roles)
    used = {(g.lower(), t.lower()) for g, t in con.execute("SELECT game_name, tag_line FROM players")}   # real players too
    players = [make_player(n, role, rng, version, used) for n, role in enumerate(roles, 1)]
    for p in players:
        con.execute(f"INSERT INTO players ({', '.join(p)}) VALUES ({', '.join('?' * len(p))})", list(p.values()))

    teams = build_teams(players, rng)
    info = []                                                                 # what the bracket simulator needs per team
    for name, members in zip(TEAM_NAMES, teams):
        tid = con.execute("INSERT INTO teams (name) VALUES (?)", (name,)).lastrowid
        info.append({"id": tid, "name": name,
                     "strength": sum(rank_value(p["tier"], p["division"], p["lp"]) if p["tier"] else 0 for _, p in members) / TEAM_SIZE,
                     "members": [{"discord_id": p["discord_id"], "lane": lane,
                                  "champions": [c["name"] for c in json.loads(p["top_champions"])]} for lane, p in members]})
        con.executemany("INSERT INTO team_members (team_id, discord_id, slot) VALUES (?, ?, ?)",
                        [(tid, p["discord_id"], lane) for lane, p in members])

    if swiss:
        games = swiss_demo(con, info, rng, [c for pool in CHAMPS.values() for c in pool], live)
        return f"{len(players)} players, {len(teams)} teams of {TEAM_SIZE}. Swiss format: {games} games played."

    # A finished 16-team single-elimination tournament among the strongest teams, seeded by average rank.
    seeded = sorted(info, key=lambda t: (-t["strength"], t["name"]))[:16]
    start = datetime.now(timezone.utc).replace(hour=18, minute=0, second=0, microsecond=0) - timedelta(days=10)
    matches = bracket_sim.simulate(seeded, rng, start, [c for pool in CHAMPS.values() for c in pool])
    if live:
        matches = make_live(matches)
    n_games = 0
    for m in matches:
        games = m.pop("games")
        n_games += len(games)
        mid = con.execute(f"INSERT INTO matches ({', '.join(m)}) VALUES ({', '.join('?' * len(m))})", list(m.values())).lastrowid
        for n, (winner, duration, data) in enumerate(games, 1):
            con.execute("INSERT INTO games (match_id, game_no, winner, duration_s, data) VALUES (?, ?, ?, ?, ?)",
                        (mid, n, winner, duration, json.dumps(data)))
    con.commit()
    champion = next((t["name"] for t in info if t["id"] == matches[-1]["winner"]), "not decided yet")

    totals = sorted(sum(max(rank_value(p["tier"], p["division"], p["lp"]) if p["tier"] else 0, 0) for _, p in t) / TEAM_SIZE for t in teams)
    return (f"{len(players)} players, {len(teams)} teams of {TEAM_SIZE}. "
          f"Average team strength spans {label(round(totals[0]))} to {label(round(totals[-1]))} "
          f"({totals[-1] - totals[0]:.0f} rank points apart).\n"
          f"Bracket: {len(matches)} matches, {n_games} games, champion: {champion}.")


if __name__ == "__main__":
    main()
