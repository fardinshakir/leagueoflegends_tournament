"""Put one REAL finished League game on the Bracket page, to test it with actual Riot data (no tournament needed).

    python database/import_match.py "Name#TAG"        # that player's most recent game of any kind (customs included)
    python database/import_match.py NA1_5012345678    # or a specific match id
    python database/import_match.py --clear           # remove what this script added

It creates two teams ("Blue Side", "Red Side") from the ten players and a one-game match between them. Players who are
already registered are used as they are; everyone else is added as a flagged dummy (puuid starts with "dummy-import-").
Needs an empty bracket: run `python database/seed_dummy.py --clear` first if you loaded the dummy tournament.
"""
import asyncio
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "discord_bot")]

import aiohttp  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / "discord_bot" / ".env", override=True)

import riot  # noqa: E402
from database.db import connect  # noqa: E402
from matchdata import to_game  # noqa: E402
from sync import champion_names  # noqa: E402

TEAMS = ("Blue Side", "Red Side")
FIRST_ID = 910_000_000_000_000_000                         # dummy discord ids start here (seed_dummy uses 9e17 + n)


def clear(con):
    ids = f"SELECT id FROM teams WHERE name IN ({', '.join('?' * len(TEAMS))})"
    con.execute(f"DELETE FROM matches WHERE team_a IN ({ids}) OR team_b IN ({ids})", TEAMS * 2)      # cascades to its game
    con.execute("DELETE FROM players WHERE puuid LIKE 'dummy-import-%'")                              # cascades to team_members
    con.executemany("DELETE FROM teams WHERE name = ?", [(n,) for n in TEAMS])
    con.commit()


async def fetch(arg):
    """(match, timeline, champion id -> name) for a match id or a Riot ID's latest game."""
    async with aiohttp.ClientSession() as s:
        if re.fullmatch(r"[A-Za-z0-9]+_\d+", arg):
            platform = arg.split("_")[0].lower()
            match_id = arg
        else:
            acct = await riot.resolve_account(arg)
            platform = acct["platform"]
            reg = f"https://{riot.CLUSTER[platform]}.api.riotgames.com"
            ids = await riot._get(s, f"{reg}/lol/match/v5/matches/by-puuid/{acct['puuid']}/ids?start=0&count=1")
            if not ids:
                raise SystemExit(f"{arg} has no games.")
            match_id = ids[0]
        reg = f"https://{riot.CLUSTER[platform]}.api.riotgames.com"
        match = await riot._get(s, f"{reg}/lol/match/v5/matches/{match_id}")
        timeline = await riot._get(s, f"{reg}/lol/match/v5/matches/{match_id}/timeline")
        names = await riot._champ_names(s)
    print(f"Fetched {match_id}: queue {match['info'].get('queueId')}, {match['info']['gameDuration']}s")
    return match, timeline, names


def store(con, match, timeline, names):
    clear(con)
    if con.execute("SELECT 1 FROM matches").fetchone():
        raise SystemExit("The database already has a bracket. Run `python database/seed_dummy.py --clear` first.")
    ids = {}
    for n, p in enumerate(match["info"]["participants"]):
        row = con.execute("SELECT discord_id FROM players WHERE puuid = ?", (p["puuid"],)).fetchone()
        if row:
            ids[p["puuid"]] = row[0]
            continue
        ids[p["puuid"]] = FIRST_ID + n
        con.execute("INSERT INTO players (discord_id, puuid, game_name, tag_line, summoner_level, verified) VALUES (?, ?, ?, ?, 30, 1)",
                    (FIRST_ID + n, "dummy-import-" + p["puuid"], p.get("riotIdGameName") or p.get("summonerName") or f"Player {n + 1}",
                     p.get("riotIdTagline") or "TEST"))
    lanes = {r[0]: r[1] for r in con.execute("SELECT p.puuid, m.slot FROM team_members m JOIN players p ON p.discord_id = m.discord_id WHERE m.slot IS NOT NULL")}
    data, winner, seconds = to_game(match, timeline, names, champion_names(), {k: str(v) for k, v in ids.items()}, lanes)
    team_ids = {}
    for side, name, team_id in (("a", TEAMS[0], 100), ("b", TEAMS[1], 200)):
        team_ids[side] = tid = con.execute("INSERT INTO teams (name) VALUES (?)", (name,)).lastrowid
        data[side]["team_id"] = tid
        for pl in (x for x in data["players"] if x["side"] == side):
            con.execute("INSERT OR IGNORE INTO team_members (team_id, discord_id, slot) VALUES (?, ?, ?)", (tid, int(pl["discord_id"]), pl["lane"]))
    mid = con.execute("INSERT INTO matches (round, slot, team_a, team_b, seed_a, seed_b, best_of, winner, status, scheduled_at) "
                      "VALUES (1, 0, ?, ?, 1, 2, 1, ?, 'done', ?)",
                      (team_ids["a"], team_ids["b"], team_ids[winner], datetime.now(timezone.utc).isoformat())).lastrowid
    con.execute("INSERT INTO games (match_id, game_no, winner, duration_s, data) VALUES (?, 1, ?, ?, ?)",
                (mid, team_ids[winner], seconds, json.dumps(data)))
    con.commit()
    print(f"Imported: {TEAMS[0]} vs {TEAMS[1]}, {'blue' if winner == 'a' else 'red'} side won. Open the Bracket page.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    con = connect()
    if sys.argv[1] == "--clear":
        clear(con)
        print("imported match removed")
    else:
        store(con, *asyncio.run(fetch(sys.argv[1])))
