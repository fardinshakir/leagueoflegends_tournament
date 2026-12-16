"""The tournament commands end to end with fake Discord and fake Riot games: start, open matches, save games, advance, finish.

    python tests/test_tournament_cog.py
"""
import asyncio
import os
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "discord_bot")]
sys.modules["dotenv"] = types.SimpleNamespace(load_dotenv=lambda **_: None)
os.environ.update(GUILD_ID="1", RIOT_API_KEY="fake")

import database.db  # noqa: E402

database.db.DB_PATH = Path(tempfile.mkdtemp()) / "test.db"

import bracketing as B  # noqa: E402
import core  # noqa: E402
from cogs import tournament as C  # noqa: E402
from teams import LANES  # noqa: E402

db, sent, announced = core.db, [], []
cog = C.Tournament()


def make_teams(n):
    for t in range(1, n + 1):
        db.execute("INSERT INTO teams (id, name) VALUES (?, ?)", (t, f"Team {t}"))
        for i, lane in enumerate(LANES):
            uid = t * 10 + i
            db.execute("INSERT INTO players (discord_id, puuid, game_name, tag_line, verified, summoner_level, tier, division, lp, platform) "
                       "VALUES (?, ?, ?, 'NA1', 1, 30, 'GOLD', 'II', ?, 'na1')", (uid, f"p{uid}", f"t{t}{lane[:2].lower()}", 100 - t))
            db.execute("INSERT INTO team_members (team_id, discord_id, slot) VALUES (?, ?, ?)", (t, uid, lane))
    db.commit()


async def say(text=None, embed=None, **_):
    sent.append(text if text is not None else embed)


async def post(text=None, embed=None, **_):
    announced.append(embed or text)


staff = types.SimpleNamespace(id=1, display_name="staff", roles=[types.SimpleNamespace(name="Staff")])
ctx = types.SimpleNamespace(author=staff, guild=None, channel_id=77, channel=types.SimpleNamespace(send=post), respond=say, defer=say)
core.bot.get_channel = lambda cid: types.SimpleNamespace(send=post)


def fake_game(m, a_is_blue, a_wins, gid):
    """A match-v5 payload and timeline for a game between match m's two teams, on the sides given."""
    parts = []
    for side, team in (("a", m["team_a"]), ("b", m["team_b"])):
        for r in C.roster(team):
            blue = (side == "a") == a_is_blue
            parts.append({"participantId": len(parts) + 1, "puuid": r["puuid"], "teamId": 100 if blue else 200, "teamPosition": r["slot"],
                          "championName": "Ahri", "kills": 1, "deaths": 1, "assists": 1, "totalMinionsKilled": 10, "neutralMinionsKilled": 0,
                          "goldEarned": 1000, "totalDamageDealtToChampions": 100, "visionScore": 1, **{f"item{n}": 0 for n in range(7)}})
    blue_side_wins = a_wins == a_is_blue
    for p in parts:
        p["participantId"] = parts.index(p) + 1
    teams = [{"teamId": 100, "win": blue_side_wins, "bans": [], "objectives": {}}, {"teamId": 200, "win": not blue_side_wins, "bans": [], "objectives": {}}]
    # participant ids 1-5 must be team 100 for the timeline lookup: renumber blue first
    parts.sort(key=lambda p: p["teamId"])
    for i, p in enumerate(parts, 1):
        p["participantId"] = i
    match = {"metadata": {"matchId": gid}, "info": {"gameDuration": 1500, "gameCreation": 9_999_999_999_999, "participants": parts, "teams": teams}}
    frames = [{"participantFrames": {str(i): {"totalGold": 500} for i in range(1, 11)}, "events": []}] * 3
    return match, {"info": {"frames": frames}}


async def main():
    make_teams(6)

    # starting: refuses an incomplete field, then seeds by rank and creates Swiss round 1
    db.execute("DELETE FROM team_members WHERE discord_id = 60")
    db.commit()
    await cog.tournament_start.callback(cog, ctx)
    assert "one player in each lane" in sent[-1] and not B.started(db), sent[-1]
    db.execute("INSERT INTO team_members (team_id, discord_id, slot) VALUES (6, 60, 'TOP')")
    db.commit()
    await cog.tournament_start.callback(cog, ctx)
    assert B.started(db) and db.execute("SELECT COUNT(*) FROM matches WHERE stage = 'swiss' AND round = 1").fetchone()[0] == 3
    assert [r[0] for r in db.execute("SELECT seed FROM teams ORDER BY id")] == [1, 2, 3, 4, 5, 6]          # stronger team (lower LP penalty) = lower number
    await cog.tournament_start.callback(cog, ctx)
    assert "already started" in sent[-1]

    # a game between strangers is refused; the right teams are recognised on either side
    m = db.execute("SELECT * FROM matches WHERE round = 1 AND slot = 0").fetchone()
    other = db.execute("SELECT * FROM matches WHERE round = 1 AND slot = 1").fetchone()
    match, timeline = fake_game(other, True, True, "NA1_1")
    try:
        C.import_game(m, match, timeline, {}, check_time=False)
        raise AssertionError("someone else's game should be refused")
    except ValueError:
        pass
    assert C.assign(*(fake_game(m, False, True, "NA1_2")[0], C.roster(m["team_a"]), C.roster(m["team_b"]))) is False

    # /match start: goes live, posts the lobby with the lower seed choosing sides
    label = C.match_choices(types.SimpleNamespace(value=""))[0]
    announced.clear()
    await cog.match_start.callback(cog, ctx, label)
    assert db.execute("SELECT status, channel_id FROM matches WHERE id = ?", (int(label[1:].split(" ")[0]),)).fetchone()[:] == ("live", 77)
    assert "choose their side" in announced[-1].fields[-1].value and announced[-1].title.startswith("Game 1")

    # the background check finds the finished game by itself, saves it once, and announces it
    live = db.execute("SELECT * FROM matches WHERE status = 'live'").fetchone()
    found = fake_game(live, True, False, "NA1_det")

    async def recent_ids(puuid, platform, count=5):
        return ["NA1_ranked_game", "NA1_det"]

    async def fetch_game(gid):
        if gid == "NA1_ranked_game":
            return fake_game(other, True, True, gid) + ({},)             # someone else's game: skipped
        return found + ({},)

    C.riot.recent_ids, C.riot.fetch_game = recent_ids, fetch_game
    announced.clear()
    await C.check_live()
    await C.check_live()
    assert db.execute("SELECT COUNT(*) FROM games WHERE riot_match_id = 'NA1_det'").fetchone()[0] == 1 and len(announced) == 1, announced
    assert announced[0].title.endswith("win game 1") and db.execute("SELECT winner FROM games WHERE riot_match_id = 'NA1_det'").fetchone()[0] == live["team_b"]

    # play everything out: teams swap sides game to game, the better seed always wins
    n_games, guard = 1, 0                                             # (the game the check saved counts too)
    while True:
        open_ = db.execute("SELECT * FROM matches WHERE status != 'done' AND team_a IS NOT NULL AND team_b IS NOT NULL ORDER BY stage, round, slot").fetchall()
        if not open_:
            break
        guard += 1
        assert guard < 200
        m = open_[0]
        game_no = len(db.execute("SELECT 1 FROM games WHERE match_id = ?", (m["id"],)).fetchall())
        a_wins = m["seed_a"] < m["seed_b"]
        match, timeline = fake_game(m, game_no % 2 == 0, a_wins, f"NA1_g{guard}")
        result = C.import_game(m, match, timeline, {}, check_time=False)
        n_games += 1
        saved = db.execute("SELECT data FROM games WHERE riot_match_id = ?", (f"NA1_g{guard}",)).fetchone()
        assert saved and C.result_embed(m, result, f"NA1_g{guard}").title.endswith(f"game {sum(result['score'])}")
        import json
        data = json.loads(saved[0])
        assert {p["discord_id"] for p in data["players"] if p["side"] == "a"} == {str(r["discord_id"]) for r in C.roster(m["team_a"])}, "side a is match.team_a"
    final = db.execute("SELECT * FROM matches WHERE stage = 'knockout' ORDER BY round DESC LIMIT 1").fetchone()
    assert final["status"] == "done" and final["winner"], "the final has a champion"
    assert n_games == db.execute("SELECT COUNT(*) FROM games").fetchone()[0]

    # the same Riot game can't be saved twice; /tournament status reads fine; reset clears everything
    try:
        db.execute("INSERT INTO games (match_id, game_no, winner, duration_s, data, riot_match_id) VALUES (?, 99, 1, 1, '{}', 'NA1_g1')", (final["id"],))
        raise AssertionError("duplicate Riot game")
    except Exception as e:
        assert "UNIQUE" in str(e)
    db.rollback()
    await cog.tournament_status.callback(cog, ctx)
    assert "Swiss standings" in sent[-1].fields[0].name
    await cog.tournament_reset.callback(cog, ctx, False)
    assert B.started(db)
    await cog.tournament_reset.callback(cog, ctx, True)
    assert not B.started(db)
    print("ok")


asyncio.run(main())
