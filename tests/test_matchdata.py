"""A tiny fake match-v5 game goes through the converter and comes out in the shape the Bracket page reads.

    python tests/test_matchdata.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "discord_bot"))

from matchdata import to_game  # noqa: E402


def participant(i):
    team = 100 if i <= 5 else 200
    return {"participantId": i, "puuid": f"u{i}", "teamId": team, "teamPosition": "", "championName": "MonkeyKing" if i == 1 else f"Champ{i}",
            "kills": i, "deaths": 1, "assists": 2, "totalMinionsKilled": 100, "neutralMinionsKilled": 10, "goldEarned": 10000,
            "totalDamageDealtToChampions": 5000, "visionScore": 20, **{f"item{n}": 1000 + n for n in range(7)}}


match = {"info": {"gameDuration": 125, "gameVersion": "16.24.612.1234", "participants": [participant(i) for i in range(1, 11)],
                  "teams": [{"teamId": 100, "win": True, "bans": [{"championId": 266}, {"championId": -1}],
                             "objectives": {"tower": {"kills": 3}, "dragon": {"kills": 1}, "baron": {"kills": 0}, "inhibitor": {"kills": 1}}},
                            {"teamId": 200, "win": False, "bans": [{"championId": 103}], "objectives": {"tower": {"kills": 0}}}]}}
frames = [
    {"participantFrames": {str(i): {"totalGold": 500} for i in range(1, 11)}, "events": []},
    {"participantFrames": {str(i): {"totalGold": 1000 if i <= 5 else 800} for i in range(1, 11)},
     "events": [{"type": "CHAMPION_KILL", "timestamp": 61000, "killerId": 6, "victimId": 1},          # first blood goes to red
                {"type": "CHAMPION_KILL", "timestamp": 70000, "killerId": 0, "victimId": 7},          # execution: blue gets the kill
                {"type": "BUILDING_KILL", "timestamp": 80000, "teamId": 200, "buildingType": "TOWER_BUILDING"},
                {"type": "ELITE_MONSTER_KILL", "timestamp": 90000, "killerTeamId": 100, "monsterType": "DRAGON"}]},
    {"participantFrames": {str(i): {"totalGold": 2000} for i in range(1, 11)},
     "events": [{"type": "GAME_END", "timestamp": 125000, "winningTeam": 100}]},
]
data, winner, seconds = to_game(match, {"info": {"frames": frames}}, {266: "Aatrox", 103: "Ahri"}, {"monkeyking": "Wukong"},
                                {f"u{i}": str(900 + i) for i in range(1, 11)}, {"u6": "UTILITY"})

assert winner == "a" and seconds == 125 and data["minutes"] == 2
assert data["gold_diff"] == [0, 1000 * 5 - 800 * 5, 0], data["gold_diff"]
assert data["kills_a"] == [0, 0, 1] and data["kills_b"] == [0, 0, 1], (data["kills_a"], data["kills_b"])
assert [(e["type"], e["side"]) for e in data["events"]] == [("firstblood", "b"), ("tower", "a"), ("dragon", "a"), ("nexus", "a")], data["events"]
assert data["bans"] == {"a": ["Aatrox"], "b": ["Ahri"]}                                      # -1 (no ban) is dropped
assert data["a"] == {"kills": 15, "gold": 50000, "towers": 3, "dragons": 1, "barons": 0, "inhibitors": 1}
top = data["players"][0]
assert top["champion"] == "Wukong" and top["lane"] == "TOP" and top["discord_id"] == "901" and top["cs"] == 110 and top["items"][6] == 1006
assert [p["lane"] for p in data["players"][5:]] == ["UTILITY", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"]   # no lane data: roster lane, else order
assert data["version"] == "16.24.1"

# the same game with team a on RED side (teams swap sides between games of a series): everything flips to match.team_a
swapped, w2, _ = to_game(match, {"info": {"frames": frames}}, {266: "Aatrox", 103: "Ahri"}, {"monkeyking": "Wukong"},
                         {f"u{i}": str(900 + i) for i in range(1, 11)}, {"u6": "UTILITY"}, a_is_blue=False)
assert w2 == "b" and swapped["gold_diff"] == [-g for g in data["gold_diff"]] and swapped["bans"] == {"a": ["Ahri"], "b": ["Aatrox"]}
assert swapped["b"] == data["a"] and [(e["type"], e["side"]) for e in swapped["events"]] == [("firstblood", "a"), ("tower", "b"), ("dragon", "b"), ("nexus", "b")]
assert next(p for p in swapped["players"] if p["discord_id"] == "901")["side"] == "b"
print("ok")
