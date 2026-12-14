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


def summarize_matches(puuid, matches):
    """Aggregate this player's stats across match-v5 payloads (remakes skipped)."""
    rows = []
    for m in matches:
        info = m["info"]
        p = next((x for x in info["participants"] if x["puuid"] == puuid), None)
        if p and info["gameDuration"] >= 300:
            rows.append((p, info["gameDuration"] / 60))
    if not rows:
        return dict(recent_games=0, recent_win_rate=None, avg_kda=None, avg_kills=None, avg_deaths=None,
                    avg_assists=None, avg_cs_per_min=None, avg_vision_per_min=None, main_role=None, secondary_role=None)
    mins = sum(t for _, t in rows)
    k = sum(p["kills"] for p, _ in rows)
    d = sum(p["deaths"] for p, _ in rows)
    a = sum(p["assists"] for p, _ in rows)
    cs = sum(p["totalMinionsKilled"] + p["neutralMinionsKilled"] for p, _ in rows)
    top = Counter(p["teamPosition"] for p, _ in rows if p["teamPosition"]).most_common(2)
    return dict(
        recent_games=len(rows),
        recent_win_rate=sum(p["win"] for p, _ in rows) / len(rows),
        avg_kda=round((k + a) / max(d, 1), 2),
        avg_kills=round(k / len(rows), 1),
        avg_deaths=round(d / len(rows), 1),
        avg_assists=round(a / len(rows), 1),
        avg_cs_per_min=round(cs / mins, 2),
        avg_vision_per_min=round(sum(p["visionScore"] for p, _ in rows) / mins, 2),
        main_role=top[0][0] if top else None,
        # ponytail: needs 2+ games so a single off-role game isn't called a secondary role
        secondary_role=top[1][0] if len(top) > 1 and top[1][1] >= 2 else None,
    )


async def _get(s, url, optional=False):
    async with s.get(url, headers={"X-Riot-Token": os.environ["RIOT_API_KEY"]}) as r:
        if r.status == 200:
            return await r.json()
        if r.status == 404 and optional:
            return None
        if r.status == 429:
            raise RiotError("Riot rate limit hit, try again in a minute.")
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

        summoner, entries, mastery_total, top, ids, names = await asyncio.gather(
            _get(s, f"{plat}/lol/summoner/v4/summoners/by-puuid/{puuid}"),
            _get(s, f"{plat}/lol/league/v4/entries/by-puuid/{puuid}"),
            _get(s, f"{plat}/lol/champion-mastery/v4/scores/by-puuid/{puuid}"),
            _get(s, f"{plat}/lol/champion-mastery/v4/champion-masteries/by-puuid/{puuid}/top?count=3"),
            _get(s, f"{reg}/lol/match/v5/matches/by-puuid/{puuid}/ids?queue=420&count={MATCH_COUNT}"),
            _champ_names(s),
        )
        matches = []
        for n in range(0, len(ids), 10):  # chunks of 10 to stay under the 20 calls/sec limit
            if n:
                await asyncio.sleep(1)
            matches += await asyncio.gather(*(_get(s, f"{reg}/lol/match/v5/matches/{i}") for i in ids[n:n + 10]))

    tier, div, lp, w, l = _queue(entries, "RANKED_SOLO_5x5")
    ftier, fdiv, flp, fw, fl = _queue(entries, "RANKED_FLEX_SR")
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
        "flex_tier": ftier, "flex_division": fdiv, "flex_lp": flp, "flex_wins": fw, "flex_losses": fl,
        "mastery_score": mastery_total,
        "top_champions": json.dumps([
            {"name": names.get(c["championId"], str(c["championId"])),
             "level": c["championLevel"], "points": c["championPoints"]}
            for c in top
        ]),
        **summarize_matches(puuid, matches),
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
    assert icon_url(5) is None                                           # no Data Dragon version loaded yet
    globals()["_version"] = "16.1.1"; assert icon_url(5) == "https://ddragon.leagueoflegends.com/cdn/16.1.1/img/profileicon/5.png"
    assert to_platform("NA1") == "na1" and to_platform("na") == "na1" and to_platform("KR") == "kr"
    assert to_platform("EUW") == "euw1" and CLUSTER[to_platform("oc1")] == "sea"
    print("ok")
