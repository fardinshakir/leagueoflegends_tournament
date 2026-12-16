"""A whole tournament in a throwaway database: seeding, Swiss rounds, the knockout, results and the champion.

    python tests/test_bracketing.py
"""
import random
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "discord_bot")]

import database.db  # noqa: E402

database.db.DB_PATH = Path(tempfile.mkdtemp()) / "test.db"
import bracketing as B  # noqa: E402
import tournament as T  # noqa: E402


def play(db, n, rng, upset):
    db.execute("DELETE FROM matches")
    db.execute("DELETE FROM teams")
    db.executemany("INSERT INTO teams (id, name) VALUES (?, ?)", [(i, f"Team {i}") for i in range(1, n + 1)])
    db.commit()
    B.start(db, list(range(1, n + 1)))                                          # team 1 is the strongest seed
    rounds_seen, guard = set(), 0
    while True:
        open_ = db.execute("SELECT * FROM matches WHERE status != 'done' AND team_a IS NOT NULL AND team_b IS NOT NULL ORDER BY stage, round, slot").fetchall()
        if not open_:
            break
        guard += 1
        assert guard < 500
        m = open_[0]
        rounds_seen.add((m["stage"], m["round"]))
        while True:
            a, b = m["team_a"], m["team_b"]
            winner = min(a, b) if rng.random() > upset else max(a, b)
            out = B.record_game(db, m["id"], f"NA1_{guard}_{len(rounds_seen)}_{rng.random()}", {"a": {}, "b": {}}, winner, 1800)
            if out["done"]:
                break
    return rounds_seen


for n in (16, 12, 8, 7, 6):
    for upset in (0, 0.35):
        for trial in range(6):
            db = database.db.connect()
            rng = random.Random(n * 100 + trial)
            play(db, n, rng, upset)
            k, playoff = T.format_for(n)
            rec = T.records(B.seeds(db), B.swiss_results(db))
            assert all(r["w"] == k or r["l"] == k for r in rec.values()), (n, rec)             # the Swiss stage ran to the end
            ko = db.execute("SELECT * FROM matches WHERE stage = 'knockout' ORDER BY round, slot").fetchall()
            rounds = playoff.bit_length() - 1
            assert len(ko) == playoff - 1 and all(m["status"] == "done" and m["winner"] for m in ko), (n, "knockout finished")
            final = [m for m in ko if m["round"] == rounds]
            assert len(final) == 1 and final[0]["winner"] in (final[0]["team_a"], final[0]["team_b"])
            for m in ko:                                                                         # each winner moved on to the right slot
                if m["round"] < rounds:
                    nxt = next(x for x in ko if x["round"] == m["round"] + 1 and x["slot"] == m["slot"] // 2)
                    assert nxt["team_a" if m["slot"] % 2 == 0 else "team_b"] == m["winner"]
            if n % 2:
                assert db.execute("SELECT COUNT(*) FROM matches WHERE stage = 'swiss' AND team_b IS NULL").fetchone()[0] > 0, "odd fields get byes"

# standings and the series rules
db = database.db.connect()
play(db, 16, random.Random(5), 0)
st = B.standings(db)
assert len(st) == 16 and st[0]["status"] == "through" and st[-1]["status"] == "out" and sum(s["status"] == "through" for s in st) == 8
m = db.execute("SELECT * FROM matches WHERE stage = 'knockout' AND round = 1 AND slot = 0").fetchone()
assert (m["seed_a"], m["seed_b"]) == (1, 8) and m["best_of"] == 3 and B.round_label("knockout", 3, 3) == "Final"
try:                                                                                          # a finished series takes no more games
    B.record_game(db, m["id"], "NA1_late", {"a": {}, "b": {}}, m["team_a"], 1500)
    raise AssertionError("should refuse")
except ValueError:
    pass
B.reset(db)
assert not B.started(db) and not B.seeds(db)
print("ok")
