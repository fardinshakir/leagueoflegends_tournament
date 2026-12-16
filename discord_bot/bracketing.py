"""Running the tournament in the database: seeding, Swiss rounds, the knockout, and recording games.

The pairing rules live in tournament.py (pure); this module reads results from the tables, asks it what comes next and writes
that back. No Discord in here, so it can be tested and used by the demo-data script as well as the bot.
"""
import json
from datetime import datetime, timezone

import tournament as T


def now():
    return datetime.now(timezone.utc).isoformat()


def started(db):
    return db.execute("SELECT 1 FROM matches").fetchone() is not None


def seeds(db):
    return {r["id"]: r["seed"] for r in db.execute("SELECT id, seed FROM teams WHERE seed IS NOT NULL")}


def names(db):
    return {r["id"]: r["name"] for r in db.execute("SELECT id, name FROM teams")}


def swiss_results(db):
    """Finished Swiss matches as (team a, team b, winner); a bye has no team b."""
    return [(m["team_a"], m["team_b"], m["winner"]) for m in
            db.execute("SELECT team_a, team_b, winner FROM matches WHERE stage = 'swiss' AND status = 'done' ORDER BY round, slot")]


def knockout_rounds(db):
    return db.execute("SELECT MAX(round) FROM matches WHERE stage = 'knockout'").fetchone()[0] or 0


def round_label(stage, rnd, rounds=0):
    if stage == "swiss":
        return f"Swiss round {rnd}"
    return {rounds: "Final", rounds - 1: "Semifinal", rounds - 2: "Quarterfinal"}.get(rnd, f"Round {rnd}") if rounds else f"Round {rnd}"


def match_label(db, m):
    """'Swiss round 2: Reds vs Blues'."""
    n = names(db)
    return f"{round_label(m['stage'], m['round'], knockout_rounds(db))}: {n.get(m['team_a'], 'TBD')} vs {n.get(m['team_b'], 'TBD')}"


def start(db, order):
    """Seed the teams (team ids, strongest first) and create Swiss round 1. Raises ValueError if there aren't enough teams."""
    T.format_for(len(order))
    with db:
        db.execute("UPDATE teams SET seed = NULL")
        db.executemany("UPDATE teams SET seed = ? WHERE id = ?", [(i + 1, t) for i, t in enumerate(order)])
    return create_swiss_round(db)


def create_swiss_round(db):
    """Pair and insert the next Swiss round. Returns its number, or None when every team is settled."""
    sd = seeds(db)
    k, _ = T.format_for(len(sd))
    pairs, bye = T.next_round(sd, swiss_results(db), k)
    if not pairs:
        return None
    rnd = (db.execute("SELECT MAX(round) FROM matches WHERE stage = 'swiss'").fetchone()[0] or 0) + 1
    with db:
        for slot, (a, b, best_of) in enumerate(pairs):
            if sd[b] < sd[a]:
                a, b = b, a                                                   # team a is the better seed
            db.execute("INSERT INTO matches (round, slot, team_a, team_b, seed_a, seed_b, best_of, stage, status) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?, 'swiss', 'scheduled')", (rnd, slot, a, b, sd[a], sd[b], best_of))
        if bye is not None:                                                   # a bye is a finished match with no opponent
            db.execute("INSERT INTO matches (round, slot, team_a, seed_a, best_of, winner, stage, status) "
                       "VALUES (?, ?, ?, ?, 1, ?, 'swiss', 'done')", (rnd, len(pairs), bye, sd[bye], bye))
    return rnd


def create_knockout(db):
    """Seed the qualifiers by Swiss standing and lay out every knockout round (later rounds start empty)."""
    sd = seeds(db)
    _, playoff = T.format_for(len(sd))
    qualified = T.qualifiers(sd, swiss_results(db), playoff)
    rounds = len(qualified).bit_length() - 1
    with db:
        for slot, (a, b, sa, sb, best_of) in enumerate(T.knockout_round_one(qualified)):
            db.execute("INSERT INTO matches (round, slot, team_a, team_b, seed_a, seed_b, best_of, stage) VALUES (1, ?, ?, ?, ?, ?, ?, 'knockout')",
                       (slot, a, b, sa, sb, best_of))
        for rnd in range(2, rounds + 1):
            for slot in range(len(qualified) >> rnd):
                db.execute("INSERT INTO matches (round, slot, best_of, stage) VALUES (?, ?, ?, 'knockout')", (rnd, slot, T.knockout_best_of(rnd, rounds)))
    return qualified


def advance(db):
    """Call after any match finishes: when the Swiss round is complete, start the next one, or the knockout. Returns messages."""
    if db.execute("SELECT 1 FROM matches WHERE stage = 'swiss' AND status != 'done'").fetchone():
        return []
    if not db.execute("SELECT 1 FROM matches WHERE stage = 'swiss'").fetchone() or db.execute("SELECT 1 FROM matches WHERE stage = 'knockout'").fetchone():
        return []
    rnd = create_swiss_round(db)
    if rnd:
        return [f"Swiss round {rnd} is set. Use `/tournament status` to see the matches."]
    qualified = create_knockout(db)
    n = names(db)
    return ["The Swiss stage is over. The knockout bracket is set: " + ", ".join(f"{i}. {n[t]}" for i, t in enumerate(qualified, 1))]


def series_score(db, match_id):
    m = db.execute("SELECT team_a, team_b FROM matches WHERE id = ?", (match_id,)).fetchone()
    won = dict(db.execute("SELECT winner, COUNT(*) FROM games WHERE match_id = ? GROUP BY winner", (match_id,)).fetchall())
    return won.get(m["team_a"], 0), won.get(m["team_b"], 0)


def finish_match(db, m, winner):
    """Close a series: set the winner, send them on in the knockout, and move the tournament along. Returns messages."""
    n = names(db)
    with db:
        db.execute("UPDATE matches SET winner = ?, status = 'done' WHERE id = ?", (winner, m["id"]))
        if m["stage"] == "knockout" and m["round"] < knockout_rounds(db):
            seed = m["seed_a"] if winner == m["team_a"] else m["seed_b"]
            side = "a" if m["slot"] % 2 == 0 else "b"
            db.execute(f"UPDATE matches SET team_{side} = ?, seed_{side} = ? WHERE stage = 'knockout' AND round = ? AND slot = ?",
                       (winner, seed, m["round"] + 1, m["slot"] // 2))
    out = [f"**{n[winner]}** win the series."]
    if m["stage"] == "knockout" and m["round"] == knockout_rounds(db):
        out.append(f"🏆 **{n[winner]}** are the champions!")
    return out + advance(db)


def record_game(db, match_id, riot_match_id, data, winner, seconds):
    """Save one finished game of a series. data is a matchdata.to_game() result and winner a team id.
    Returns {"done": bool, "score": (a, b), "messages": [...]}; messages describe what the result set in motion."""
    m = db.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone()
    if m["status"] == "done" or m["team_a"] is None or m["team_b"] is None:
        raise ValueError("That match isn't open for results.")
    game_no = (db.execute("SELECT MAX(game_no) FROM games WHERE match_id = ?", (match_id,)).fetchone()[0] or 0) + 1
    data["a"]["team_id"], data["b"]["team_id"] = m["team_a"], m["team_b"]
    with db:
        db.execute("INSERT INTO games (match_id, game_no, winner, duration_s, data, riot_match_id) VALUES (?, ?, ?, ?, ?, ?)",
                   (match_id, game_no, winner, seconds, json.dumps(data), riot_match_id))
    score = series_score(db, match_id)
    need = m["best_of"] // 2 + 1
    if max(score) >= need:
        return {"done": True, "score": score, "messages": finish_match(db, m, m["team_a"] if score[0] >= need else m["team_b"])}
    with db:
        db.execute("UPDATE matches SET status = 'live', started_at = ? WHERE id = ?", (now(), match_id))    # the next game starts from here
    return {"done": False, "score": score, "messages": []}


def standings(db):
    """Swiss standings, best first: [{id, name, seed, w, l, status}], status being 'through', 'out' or 'playing'."""
    sd = seeds(db)
    if not sd:
        return []
    k, playoff = T.format_for(len(sd))
    results = swiss_results(db)
    rec, n = T.records(sd, results), names(db)
    return [{"id": t, "name": n[t], "seed": sd[t], "w": rec[t]["w"], "l": rec[t]["l"],
             "status": "through" if rec[t]["w"] >= k else "out" if rec[t]["l"] >= k else "playing"} for t in T.standings(sd, results)]


def reset(db):
    with db:
        db.execute("DELETE FROM matches")                                    # its games go with it
        db.execute("UPDATE teams SET seed = NULL")
