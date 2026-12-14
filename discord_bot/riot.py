import asyncio
import json
import os
from collections import Counter
from urllib.parse import quote

import aiohttp

ACCOUNT_HOST = "americas"  # account-v1 is global: any cluster finds accounts from every region

# Each player's own server (platform) -> regional cluster used by match-v5.
CLUSTER = {
    **dict.fromkeys(["na1", "br1", "la1", "la2"], "americas"),
    **dict.fromkeys(["kr", "jp1"], "asia"),
    **dict.fromkeys(["euw1", "eun1", "tr1", "ru", "me1"], "europe"),
    **dict.fromkeys(["oc1", "ph2", "sg2", "th2", "tw2", "vn2"], "sea"),
}
# Short names Riot may return for the active region -> platform id
SHARD = {"na": "na1", "br": "br1", "lan": "la1", "las": "la2", "euw": "euw1", "eune": "eun1", "tr": "tr1",
         "oce": "oc1", "jp": "jp1", "me": "me1", "ph": "ph2", "sg": "sg2", "th": "th2", "tw": "tw2", "vn": "vn2"}
# Ranked solo games sampled for KDA/CS/vision/role (max 100). Each game is one API call and a
# dev key allows ~100 calls / 2 min, so 20 means ~4 registrations per window.
MATCH_COUNT = min(int(os.getenv("RIOT_MATCH_COUNT", "20")), 100)

TIERS = ["IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM", "EMERALD", "DIAMOND", "MASTER"]
DIVISIONS = {"IV": 0, "III": 1, "II": 2, "I": 3}
APEX = len(TIERS) - 1  # MASTER/GRANDMASTER/CHALLENGER: no divisions, LP only

_champs: dict[int, str] = {}  # champion id -> name, loaded once from Data Dragon
_version = ""  # latest Data Dragon version, needed for icon URLs


class RiotError(Exception):
    pass


def score(tier, division, lp, wins, losses):
    """Skill number: rank position plus a win-rate nudge. Unranked -> None."""
    if not tier:
        return None
    t = min(TIERS.index(tier) if tier in TIERS else APEX, APEX)
    base = t * 400 + (0 if t == APEX else DIVISIONS[division] * 100) + lp
    games = wins + losses
    # ponytail: +/-100 for a 75%/25% win rate, only after 20 games. Tune once you have real data.
    adj = (wins / games - 0.5) * 400 if games >= 20 else 0
    return max(0, round(base + adj))


def label(s):
    if s is None:
        return "UNRANKED"
    t = min(s // 400, APEX)
    if t == APEX:
        return "MASTER+"
    return f"{TIERS[t]} {['IV', 'III', 'II', 'I'][s % 400 // 100]}"


def extract_row(puuid, match):
    """This player's line from a match-v5 payload (None if they aren't in it). These rows are what gets stored and aggregated."""
    info = match["info"]
    p = next((x for x in info["participants"] if x["puuid"] == puuid), None)
    if not p:
        return None
    seconds = int(info["gameDuration"])
    if seconds > 20000:                                       # games from before patch 11.20 report milliseconds
        seconds //= 1000
    return {"match_id": match.get("metadata", {}).get("matchId", ""), "queue": info.get("queueId", 0), "win": int(bool(p["win"])),
            "kills": p["kills"], "deaths": p["deaths"], "assists": p["assists"],
            "cs": p["totalMinionsKilled"] + p["neutralMinionsKilled"], "vision": p["visionScore"],
            "duration": seconds, "role": p.get("teamPosition") or "", "champion": p.get("championName") or ""}


def aggregate(rows):
    """The stats over a list of game rows (remakes under 5 minutes skipped): the same keys the players table has."""
    rows = [r for r in rows if r["duration"] >= 300]
    if not rows:
        return dict(recent_games=0, recent_win_rate=None, avg_kda=None, avg_kills=None, avg_deaths=None,
                    avg_assists=None, avg_cs_per_min=None, avg_vision_per_min=None, main_role=None, secondary_role=None)
    n, mins = len(rows), sum(r["duration"] for r in rows) / 60
    k, d, a = (sum(r[x] for r in rows) for x in ("kills", "deaths", "assists"))
    top = Counter(r["role"] for r in rows if r["role"]).most_common(2)
    return dict(
        recent_games=n,                                       # (the column keeps its old name: it is now "games counted")
        recent_win_rate=sum(r["win"] for r in rows) / n,
        avg_kda=round((k + a) / max(d, 1), 2),
        avg_kills=round(k / n, 1), avg_deaths=round(d / n, 1), avg_assists=round(a / n, 1),
        avg_cs_per_min=round(sum(r["cs"] for r in rows) / mins, 2),
        avg_vision_per_min=round(sum(r["vision"] for r in rows) / mins, 2),
        main_role=top[0][0] if top else None,
        # ponytail: a secondary role needs 2+ games and 10% of the games, so a stray off-role game isn't called one
        secondary_role=top[1][0] if len(top) > 1 and top[1][1] >= max(2, n * 0.10) else None,
    )


def summarize_matches(puuid, matches):
    """Stats across raw match-v5 payloads."""
    return aggregate([r for r in (extract_row(puuid, m) for m in matches) if r])


async def _get(s, url, optional=False):
    async with s.get(url, headers={"X-Riot-Token": os.environ["RIOT_API_KEY"]}) as r:
        if r.status == 200:
            return await r.json()
        if r.status == 404 and optional:
            return None
        if r.status == 429:
            err = RiotError("Riot rate limit hit, try again in a minute.")
            err.retry_after = int(r.headers.get("Retry-After", 10))      # only rate-limit errors have this: callers that can wait, do
            raise err
        if r.status in (401, 403):
            print(f"Riot {r.status} on {url.split('.api.riotgames.com')[1].split('?')[0]}")  # path only, never the key
            raise RiotError("Riot API key invalid or expired.")
        raise RiotError(f"Riot API error {r.status}.")


async def _champ_names(s):
    global _version
    if not _champs:
        try:  # Data Dragon is a different host: never send the Riot key there
            async with s.get("https://ddragon.leagueoflegends.com/api/versions.json") as r:
                v = _version = (await r.json())[0]
            async with s.get(f"https://ddragon.leagueoflegends.com/cdn/{v}/data/en_US/champion.json") as r:
                _champs.update({int(c["key"]): c["name"] for c in (await r.json())["data"].values()})
        except Exception:
            pass  # fall back to showing champion ids
    return _champs


def to_platform(region: str) -> str:
    """Normalize Riot's active-region value ('NA1', 'na', 'KR'...) to a platform id."""
    r = region.lower()
    r = SHARD.get(r, r)
    if r not in CLUSTER:
        raise RiotError(f"Unsupported Riot server `{region}`.")
    return r


def _queue(entries, queue_type):
    e = next((e for e in entries if e["queueType"] == queue_type), None)
    if not e:
        return None, None, None, 0, 0
    return e["tier"], e["rank"], e["leaguePoints"], e["wins"], e["losses"]


def icon_url(icon_id):
    """Data Dragon image URL of a profile icon (None until the Data Dragon version has been loaded)."""
    return f"https://ddragon.leagueoflegends.com/cdn/{_version}/img/profileicon/{icon_id}.png" if _version else None


async def lookup_icon(puuid: str):
    """Cheap lookup (2 Riot calls): (platform, current profile icon id). Also loads the Data Dragon version for icon_url()."""
    acc = f"https://{ACCOUNT_HOST}.api.riotgames.com"
    async with aiohttp.ClientSession() as s:
        where = await _get(s, f"{acc}/riot/account/v1/region/by-game/lol/by-puuid/{puuid}")
        platform = to_platform(where["region"])
        summoner = await _get(s, f"https://{platform}.api.riotgames.com/lol/summoner/v4/summoners/by-puuid/{puuid}")
        await _champ_names(s)  # side effect: loads the current Data Dragon version
    return platform, summoner["profileIconId"]


async def resolve_account(riot_id: str) -> dict:
    """Cheap lookup (3 Riot calls) used when someone starts registering: who is this Riot ID, and which profile icon does
    the account have right now? The full stats pull (about 25 calls) waits until the owner has proven the account is theirs."""
    name, sep, tag = riot_id.strip().rpartition("#")
    if not sep or not name or not tag:
        raise RiotError("Use the format `Name#TAG`.")
    acc = f"https://{ACCOUNT_HOST}.api.riotgames.com"
    async with aiohttp.ClientSession() as s:
        acct = await _get(s, f"{acc}/riot/account/v1/accounts/by-riot-id/{quote(name)}/{quote(tag)}", optional=True)
        if not acct:
            raise RiotError(f"No Riot account found for `{riot_id}`.")
        where = await _get(s, f"{acc}/riot/account/v1/region/by-game/lol/by-puuid/{acct['puuid']}", optional=True)
        if not where:
            raise RiotError(f"`{riot_id}` has no League of Legends account.")
        platform = to_platform(where["region"])
        summoner = await _get(s, f"https://{platform}.api.riotgames.com/lol/summoner/v4/summoners/by-puuid/{acct['puuid']}")
        await _champ_names(s)  # side effect: loads the Data Dragon version, so the challenge icon can be shown as an image
    return {"puuid": acct["puuid"], "game_name": acct["gameName"], "tag_line": acct["tagLine"],
            "icon_id": summoner["profileIconId"], "platform": platform}


async def fetch_icon(puuid: str):
    """(platform, icon_url): backfills rows saved before those columns existed."""
    platform, icon_id = await lookup_icon(puuid)
    return platform, icon_url(icon_id)


# Where a player's recent-game stats (KDA, CS, vision, role) come from: the first of these queues they have actually played.
# Ranked solo, then ranked flex, then normals (Draft Pick, Blind Pick, Quickplay, Swiftplay). Match-v5 queue ids.
MATCH_QUEUES = [("solo", [420]), ("flex", [440]), ("normal", [400, 430, 490, 480])]


def choose_rank(entries):
    """The rank to show: Solo/Duo if they have one, otherwise Flex, otherwise none.
    Returns (queue, (tier, division, lp, wins, losses)) where queue is "solo", "flex" or None."""
    solo = _queue(entries, "RANKED_SOLO_5x5")
    if solo[0]:
        return "solo", solo
    flex = _queue(entries, "RANKED_FLEX_SR")
    if flex[0]:
        return "flex", flex
    return None, (None, None, None, 0, 0)


def newest_first(ids, limit):
    """Merge match ids from several queues, newest first (the number after the underscore only ever grows)."""
    return sorted(set(ids), key=lambda m: int(m.rsplit("_", 1)[1]), reverse=True)[:limit]


MAX_GAMES = int(os.getenv("RIOT_MAX_GAMES", "2000"))        # safety cap on how much history one player can cost


async def history_ids(s, reg, puuid, pace=None):
    """(ids newest first, queue name): ALL the player's games in the first queue of MATCH_QUEUES that they have played, up to MAX_GAMES.
    Riot returns 100 ids per call, so a long history is a handful of calls. `pace` is awaited before each call (the background sync throttles with it)."""
    for name, queues in MATCH_QUEUES:
        ids = []
        for q in queues:
            start = 0
            while len(ids) < MAX_GAMES:
                if pace:
                    await pace()
                page = await _get(s, f"{reg}/lol/match/v5/matches/by-puuid/{puuid}/ids?queue={q}&start={start}&count=100")
                ids += page
                if len(page) < 100:
                    break
                start += 100
        ids = newest_first(ids, MAX_GAMES)
        if ids:
            return ids, name
    return [], None


async def fetch_player(riot_id: str | None = None, puuid: str | None = None) -> dict:
    """Pass 'Name#TAG' (register) or a stored puuid (update: survives Riot ID renames).
    Returns a dict matching the players table columns."""
    acc = f"https://{ACCOUNT_HOST}.api.riotgames.com"
    if puuid:
        url, riot_id = f"{acc}/riot/account/v1/accounts/by-puuid/{puuid}", "that account"
    else:
        name, sep, tag = riot_id.strip().rpartition("#")
        if not sep or not name or not tag:
            raise RiotError("Use the format `Name#TAG`.")
        url = f"{acc}/riot/account/v1/accounts/by-riot-id/{quote(name)}/{quote(tag)}"
    async with aiohttp.ClientSession() as s:
        acct = await _get(s, url, optional=True)
        if not acct:
            raise RiotError(f"No Riot account found for `{riot_id}`.")
        puuid = acct["puuid"]
        where = await _get(s, f"{acc}/riot/account/v1/region/by-game/lol/by-puuid/{puuid}", optional=True)
        if not where:
            raise RiotError(f"`{riot_id}` has no League of Legends account.")
        platform = to_platform(where["region"])
        reg = f"https://{CLUSTER[platform]}.api.riotgames.com"
        plat = f"https://{platform}.api.riotgames.com"

        summoner, entries, mastery_total, top, names = await asyncio.gather(
            _get(s, f"{plat}/lol/summoner/v4/summoners/by-puuid/{puuid}"),
            _get(s, f"{plat}/lol/league/v4/entries/by-puuid/{puuid}"),
            _get(s, f"{plat}/lol/champion-mastery/v4/scores/by-puuid/{puuid}"),
            _get(s, f"{plat}/lol/champion-mastery/v4/champion-masteries/by-puuid/{puuid}/top?count=3"),
            _champ_names(s),
        )
        ids, stats_queue = await history_ids(s, reg, puuid)
        first = ids[:MATCH_COUNT]                                       # only the newest few are fetched now, so the profile appears at once
        matches = []
        for n in range(0, len(first), 10):  # chunks of 10 to stay under the 20 calls/sec limit
            if n:
                await asyncio.sleep(1)
            matches += await asyncio.gather(*(_get(s, f"{reg}/lol/match/v5/matches/{i}") for i in first[n:n + 10]))

    rank_queue, (tier, div, lp, w, l) = choose_rank(entries)            # Solo/Duo, else Flex, else unranked
    ftier, fdiv, flp, fw, fl = _queue(entries, "RANKED_FLEX_SR")
    rows = [r for r in (extract_row(puuid, m) for m in matches) if r]
    stats = aggregate(rows)
    if rank_queue is None and stats["recent_games"]:                    # no rank anywhere: the record shown is that of the games analysed
        w = round(stats["recent_win_rate"] * stats["recent_games"])
        l = stats["recent_games"] - w
    sc = score(tier, div, lp, w, l)
    return {
        "puuid": puuid,
        "game_name": acct["gameName"],
        "tag_line": acct["tagLine"],
        "summoner_level": summoner["summonerLevel"],
        "platform": platform,
        "icon_url": icon_url(summoner["profileIconId"]),
        "profile_icon_id": summoner["profileIconId"],  # not a DB column: the bot pops it (used for the verification challenge)
        "tier": tier, "division": div, "lp": lp, "wins": w, "losses": l,
        "win_rate": w / (w + l) if w + l else None,
        "rank_queue": rank_queue,                                       # which queue "tier" came from: "solo", "flex" or None
        "stats_queue": stats_queue if stats["recent_games"] else None,  # which queue the game stats come from: "solo", "flex" or "normal"
        "stats_total": len(ids),                                        # how many games that queue has in total (the sync works through them)
        "stats_synced": len(rows),                                      # how many have been analysed so far
        "_rows": rows,                                                  # not a column: the bot stores these so the sync never refetches them
        "flex_tier": ftier, "flex_division": fdiv, "flex_lp": flp, "flex_wins": fw, "flex_losses": fl,
        "mastery_score": mastery_total,
        "top_champions": json.dumps([
            {"name": names.get(c["championId"], str(c["championId"])),
             "level": c["championLevel"], "points": c["championPoints"]}
            for c in top
        ]),
        **stats,
        "assigned_score": sc,
        "assigned_tier": label(sc),
    }


if __name__ == "__main__":
    assert score("GOLD", "II", 50, 10, 10) == 3 * 400 + 200 + 50  # <20 games: no nudge
    assert score("GOLD", "II", 50, 30, 10) == 1450 + 100  # 75% WR
    assert label(1450) == "GOLD II" and label(None) == "UNRANKED"
    assert score(None, None, None, 0, 0) is None

    def part(**kw):
        return {"puuid": "me", "kills": 5, "deaths": 2, "assists": 7, "totalMinionsKilled": 150,
                "neutralMinionsKilled": 0, "visionScore": 20, "teamPosition": "MIDDLE", "win": True, **kw}
    ms = [{"info": {"gameDuration": 1200, "participants": [part(), {"puuid": "x"}]}},
          {"info": {"gameDuration": 1200, "participants": [part(win=False, deaths=4)]}},
          {"info": {"gameDuration": 120, "participants": [part()]}}]  # remake, ignored
    r = summarize_matches("me", ms)
    assert r["recent_games"] == 2 and r["recent_win_rate"] == 0.5
    assert (r["avg_kills"], r["avg_deaths"], r["avg_assists"]) == (5.0, 3.0, 7.0)
    assert r["avg_kda"] == 4.0 and r["avg_cs_per_min"] == 7.5 and r["main_role"] == "MIDDLE"
    assert summarize_matches("me", [])["recent_games"] == 0
    assert r["main_role"] == "MIDDLE" and r["secondary_role"] is None
    def games_as(*roles):
        return [{"info": {"gameDuration": 1200, "participants": [part(teamPosition=x)]}} for x in roles]
    r = summarize_matches("me", games_as("MIDDLE", "MIDDLE", "MIDDLE", "BOTTOM", "BOTTOM", "TOP"))
    assert (r["main_role"], r["secondary_role"]) == ("MIDDLE", "BOTTOM")      # TOP (1 game) is noise
    assert summarize_matches("me", games_as("MIDDLE", "MIDDLE", "TOP"))["secondary_role"] is None
    E = lambda q, t, r="II", lp=10, w=5, l=5: {"queueType": q, "tier": t, "rank": r, "leaguePoints": lp, "wins": w, "losses": l}
    assert choose_rank([E("RANKED_SOLO_5x5", "GOLD"), E("RANKED_FLEX_SR", "SILVER")]) == ("solo", ("GOLD", "II", 10, 5, 5))      # solo wins
    assert choose_rank([E("RANKED_FLEX_SR", "SILVER", "I", 33, 7, 2)]) == ("flex", ("SILVER", "I", 33, 7, 2))                 # no solo: flex
    assert choose_rank([]) == (None, (None, None, None, 0, 0)) and choose_rank([E("TFT", "GOLD")])[0] is None                    # nothing: unranked
    assert newest_first(["NA1_9", "NA1_100", "NA1_20", "NA1_100"], 3) == ["NA1_100", "NA1_20", "NA1_9"]                          # numeric, not alphabetical
    assert icon_url(5) is None                                           # no Data Dragon version loaded yet
    globals()["_version"] = "16.1.1"; assert icon_url(5) == "https://ddragon.leagueoflegends.com/cdn/16.1.1/img/profileicon/5.png"
    assert to_platform("NA1") == "na1" and to_platform("na") == "na1" and to_platform("KR") == "kr"
    assert to_platform("EUW") == "euw1" and CLUSTER[to_platform("oc1")] == "sea"
    print("ok")
