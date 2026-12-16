"""Turns a finished League game (match-v5 plus its timeline) into the JSON the Bracket page reads.

The output shape is documented at the top of database/bracket_sim.py. Pure functions: no network, no database.
"""
LANES = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"]
BLUE, RED = 100, 200                          # Riot's team ids


def to_game(match, timeline, ban_names, display, discord_ids, lanes=None, a_is_blue=True):
    """Returns (data, winner_side, seconds).
    ban_names: champion id -> display name; display: match-v5 champion name ("MonkeyKing") -> display name ("Wukong");
    discord_ids: puuid -> the id stored for that player (a string; players we don't know, such as a sub, get "");
    lanes: puuid -> the lane that player holds on their team. Custom games (which is what a tournament plays) usually carry no
    lane data, so the roster's lanes are used for them, and only then the order they appear in."""
    lanes = lanes or {}                                       # a_is_blue: in a series the teams swap sides; side "a" is always match.team_a
    info = match["info"]
    seconds = int(info["gameDuration"])
    if seconds > 20000:                                        # games from before patch 11.20 report milliseconds
        seconds //= 1000
    minutes = max(1, seconds // 60)
    parts = info["participants"]
    tside = {BLUE: "a" if a_is_blue else "b", RED: "b" if a_is_blue else "a"}      # Riot team id -> our side
    team_of = {side: team for team, side in tside.items()}
    side = {p["participantId"]: tside[p["teamId"]] for p in parts}
    other = {"a": "b", "b": "a"}

    frames = timeline["info"]["frames"]
    gold_diff = []
    for m in range(minutes + 1):
        f = frames[min(m, len(frames) - 1)]["participantFrames"]
        gold_diff.append(sum(v["totalGold"] * (1 if side[int(k)] == "a" else -1) for k, v in f.items()))

    events, kills = [], []                                     # kills: (ms, side) of every champion kill
    for frame in frames:
        for e in frame.get("events", []):
            t = e["timestamp"]
            kind = e["type"]
            if kind == "CHAMPION_KILL":
                s = side.get(e.get("killerId")) or other[side[e["victimId"]]]       # killerId 0: an execution by a turret or minion
                kills.append((t, s))
                if len(kills) == 1:
                    events.append({"t": t // 1000, "type": "firstblood", "side": s})
            elif kind == "BUILDING_KILL":                      # teamId is the team that lost the building
                name = {"TOWER_BUILDING": "tower", "INHIBITOR_BUILDING": "inhibitor"}.get(e.get("buildingType"))
                if name:
                    events.append({"t": t // 1000, "type": name, "side": other[tside[e["teamId"]]]})
            elif kind == "ELITE_MONSTER_KILL":
                name = {"DRAGON": "dragon", "BARON_NASHOR": "baron"}.get(e.get("monsterType"))
                if name:
                    s = tside.get(e.get("killerTeamId")) or side.get(e.get("killerId"))
                    if s:
                        events.append({"t": t // 1000, "type": name, "side": s})
            elif kind == "GAME_END":
                events.append({"t": t // 1000, "type": "nexus", "side": tside[e["winningTeam"]]})
    events.sort(key=lambda e: e["t"])

    teams = {t["teamId"]: t for t in info["teams"]}
    winner = "a" if teams[team_of["a"]]["win"] else "b"
    major, minor, *_ = info.get("gameVersion", "").split(".") + ["", ""]
    data = {"version": f"{major}.{minor}.1" if minor else None,        # the Data Dragon version, for item icons
            "minutes": minutes, "gold_diff": gold_diff,
            "kills_a": [sum(1 for t, s in kills if s == "a" and t <= m * 60000) for m in range(minutes + 1)],
            "kills_b": [sum(1 for t, s in kills if s == "b" and t <= m * 60000) for m in range(minutes + 1)],
            "events": events, "bans": {}, "players": []}
    for key, team_id in (("a", team_of["a"]), ("b", team_of["b"])):
        t, mine = teams[team_id], [p for p in parts if p["teamId"] == team_id]
        o = t.get("objectives", {})
        data[key] = {"kills": sum(p["kills"] for p in mine), "gold": sum(p["goldEarned"] for p in mine),
                     "towers": o.get("tower", {}).get("kills", 0), "dragons": o.get("dragon", {}).get("kills", 0),
                     "barons": o.get("baron", {}).get("kills", 0), "inhibitors": o.get("inhibitor", {}).get("kills", 0)}
        data["bans"][key] = [ban_names[b["championId"]] for b in t.get("bans", []) if b["championId"] in ban_names]
        for i, p in enumerate(mine):
            data["players"].append({
                "side": key, "discord_id": discord_ids.get(p["puuid"], ""), "lane": p.get("teamPosition") or lanes.get(p["puuid"]) or LANES[i % 5],
                "champion": display.get(p["championName"].lower(), p["championName"]),
                "k": p["kills"], "d": p["deaths"], "a": p["assists"],
                "cs": p["totalMinionsKilled"] + p["neutralMinionsKilled"], "gold": p["goldEarned"],
                "damage": p["totalDamageDealtToChampions"], "vision": p["visionScore"],
                "items": [p[f"item{n}"] for n in range(7)]})   # item ids, trinket last
    return data, winner, seconds
