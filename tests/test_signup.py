"""The sign-up rush: the Riot queue and verify-first. Fake Riot, fake Discord, throwaway database.

    python tests/test_signup.py
"""
import asyncio
import os
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "discord_bot")]
sys.modules["dotenv"] = types.SimpleNamespace(load_dotenv=lambda **_: None)   # never load real secrets in a test
os.environ.update(GUILD_ID="1", RIOT_API_KEY="fake")

import database.db  # noqa: E402

database.db.DB_PATH = Path(tempfile.mkdtemp()) / "test.db"                   # never touch the real database

import riot  # noqa: E402


async def limiter_checks():
    now = [0.0]

    async def sleep(seconds):
        wake = now[0] + seconds
        await REAL_SLEEP(0)                                                   # let everyone else join the line first
        now[0] = max(now[0], wake)

    lim = riot.Limiter("2/1,4/10", clock=lambda: now[0], sleep=sleep)
    times = []
    for _ in range(5):
        await lim.acquire()
        times.append(round(now[0]))
    assert times == [0, 0, 1, 1, 10], times                                    # both windows are respected

    order = []

    async def call(level, name):
        await lim.acquire(level)
        order.append(name)

    lim.block(5)                                                              # as after a 429
    await asyncio.gather(call(2, "history"), call(1, "profile"), call(0, "command"))
    assert order == ["command", "profile", "history"], order                  # urgency beats arrival order

    lim.block(riot.MAX_WAIT + 1)
    try:
        await lim.acquire()
        raise AssertionError("a command should give up rather than outlive its Discord reply")
    except riot.RiotError:
        pass


async def verify_checks():
    import core
    from cogs import admin, profiles, registration, team as team_mod

    mods = (core, profiles, registration, team_mod, admin)
    bot = {}
    for m in mods:
        bot.update(vars(m))                                                   # read-only snapshot, by name
    cogs = [profiles.Profiles(), registration.Registration(), team_mod.Team(), admin.Admin()]
    for c in cogs:
        core.bot.add_cog(c)                                                   # as bot.py does: registers every command

    def patch(**kw):                                                          # swap a name in every module that uses it
        for name, value in kw.items():
            for m in mods:
                if hasattr(m, name):
                    setattr(m, name, value)

    async def run(command, *args):
        cog = next(c for c in cogs if hasattr(type(c), command))
        return await getattr(type(cog), command).callback(cog, *args)

    db, said, cards = bot["db"], [], []

    async def fetch_player(riot_id=None, puuid=None):
        return {"puuid": puuid, "game_name": "Ann", "tag_line": "NA1", "summoner_level": 30, "profile_icon_id": 3, "_rows": [],
                "platform": "na1", "wins": 1, "losses": 1}

    async def grant_roles(ctx):
        return "granted"

    async def respond(text=None, **_):
        said.append(text)

    async def post(*_, **kw):
        cards.append(kw["embed"])

    patch(fetch_player=fetch_player, grant_roles=grant_roles, build_embed=lambda p: p["game_name"])
    ctx = types.SimpleNamespace(author=types.SimpleNamespace(id=7, mention="@ann"), respond=respond,
                                followup=types.SimpleNamespace(send=post), channel=types.SimpleNamespace(send=post))
    reg = {"puuid": "p1", "game_name": "Ann", "tag_line": "NA1", "icon": 5}

    wearing = [1]

    async def lookup_icon(puuid, platform=None):
        return "na1", wearing[0]

    patch(lookup_icon=lookup_icon, RECHECK=0)
    bot["start_registration"](7, {"puuid": "p1", "game_name": "Ann", "tag_line": "NA1", "icon_id": 1})
    bot["db"].execute("UPDATE pending_registrations SET icon = 5")
    bot["watching"][7] = (ctx, bot["time"].time())

    await bot["auto_check"]()                                                  # old icon: nothing happens
    assert not said and db.execute("SELECT count(*) FROM players").fetchone()[0] == 0
    wearing[0] = 5
    await bot["auto_check"]()                                                  # Riot caught up: verified without /verify
    await bot["advance"](ctx, reg, 5, "na1")                                   # a late manual /verify changes nothing
    assert said[-1] == "You're already verified." and bot["profile_queue"].qsize() == 1
    said.pop()
    row = db.execute("SELECT * FROM players WHERE discord_id = 7").fetchone()
    assert row["verified"] == 1 and row["summoner_level"] is None and said and not cards      # verified before any stats

    worker = asyncio.create_task(bot["profile_worker"]())
    await REAL_SLEEP(0.1)
    assert db.execute("SELECT summoner_level FROM players WHERE discord_id = 7").fetchone()[0] == 30 and cards == ["Ann"]

    db.execute("DELETE FROM players")                                          # unregistered while still in line
    db.commit()
    bot["profile_queue"].put_nowait((7, "p1", None))
    await REAL_SLEEP(0.1)
    assert db.execute("SELECT count(*) FROM players").fetchone()[0] == 0        # ...stays unregistered
    worker.cancel()

    game = {"queue": 420, "kills": 0, "deaths": 0, "assists": 0, "cs": 0, "vision": 0, "duration": 1800, "role": ""}
    picks = [("MonkeyKing", 1, 420), ("MonkeyKing", 0, 440), ("Ahri", 1, 420), ("Teemo", 1, 400)]       # 400 = normals: not counted
    bot["store_rows"](db, "p9", [{**game, "match_id": f"NA1_{n}", "champion": c, "win": w, "queue": q} for n, (c, w, q) in enumerate(picks)])
    top = bot["json"].loads(bot["set_top_champions"](db, "p9"))
    assert top == [{"name": "Wukong", "games": 2, "wins": 1}, {"name": "Ahri", "games": 1, "wins": 1}], top

    # /info on an unregistered Riot ID: the owner gets a live card, everyone else doesn't, nothing is saved
    owner = [False]

    async def is_owner(user):
        return owner[0]

    async def live(riot_id=None, puuid=None):
        return {"game_name": "Zed", "_rows": [{**game, "champion": "Ahri", "win": 1}]}

    async def defer(**_):
        pass

    core.bot.is_owner = is_owner
    patch(fetch_player=live, build_embed=lambda p: p["top_champions"])
    sent = []

    async def answer(text=None, embed=None, **_):
        sent.append(text or embed)

    who = types.SimpleNamespace(author=ctx.author, respond=answer, defer=defer)
    before = db.execute("SELECT count(*) FROM players").fetchone()[0]
    await run("info", who, None, "Zed#NA1")
    owner[0] = True
    await run("info", who, None, "Zed#NA1")
    assert "isn't registered" in sent[0] and "Ahri" in sent[1], sent
    assert db.execute("SELECT count(*) FROM players").fetchone()[0] == before

    # /inqueue lists whoever is waiting, for the owner only
    bot["start_registration"](8, {"puuid": "p8", "game_name": "Bo", "tag_line": "NA1", "icon_id": 1})
    patch(build_embed=None)
    sent.clear()
    await run("inqueue", who)
    assert "Bo#NA1" in sent[0].fields[0].value and "not checked yet" in sent[0].fields[0].value, sent[0].fields
    owner[0] = False
    await run("inqueue", who)
    assert sent[1] == "Only the bot owner can see this."

    # /apitest: owner only, shows each API's status, and spots players saved under another key
    async def check_api(riot_id):
        return [("account-v1", 200), ("league-v4", 403)], "another-puuid"

    real_check, riot.check_api = riot.check_api, check_api
    sent.clear()
    await run("apitest", who, None)
    owner[0] = True
    db.execute("INSERT INTO players (discord_id, puuid, game_name, tag_line) VALUES (49, 'p49', 'Di', 'NA1')")
    await run("apitest", who, "di#na1")
    owner[0], riot.check_api = False, real_check
    assert "Only" in sent[0] and "403 key refused" in sent[1] and "different API key" in sent[1], sent
    db.execute("DELETE FROM players WHERE discord_id = 49")

    # /team remove: staff only, frees the players, and leaves a team that's in the bracket alone
    db.execute("INSERT INTO players (discord_id, puuid, game_name, tag_line) VALUES (50, 'p50', 'Cy', 'NA1')")
    for tid, team_name in ((1, "Reds"), (2, "Blues")):
        db.execute("INSERT INTO teams (id, name) VALUES (?, ?)", (tid, team_name))
    db.execute("INSERT INTO team_members (team_id, discord_id, slot) VALUES (1, 50, 'TOP')")
    db.execute("INSERT INTO matches (round, slot, team_a, best_of) VALUES (1, 0, 2, 1)")
    db.commit()
    sent.clear()
    who.author.roles, who.author.display_name, who.guild = [], "ann", None
    await run("team_remove", who, "reds")
    who.author.roles = [types.SimpleNamespace(name="Staff")]
    await run("team_remove", who, "reds")
    await run("team_remove", who, "Blues")
    assert "Only" in sent[0] and "Removed **Reds**" in sent[1] and "in the bracket" in sent[2], sent
    assert db.execute("SELECT count(*) FROM team_members").fetchone()[0] == 0

    # /team create: each option is a role, so players land in the lane they were picked for
    for uid in range(61, 66):
        db.execute("INSERT INTO players (discord_id, puuid, game_name, tag_line, verified, summoner_level) VALUES (?, ?, ?, 'NA1', 1, 30)",
                   (uid, f"p{uid}", f"n{uid}"))
    db.commit()

    async def quiet(*_, **__):
        pass

    maker = types.SimpleNamespace(guild=None, author=types.SimpleNamespace(id=65, mention="@e", display_name="e", roles=[types.SimpleNamespace(name="Staff")]), defer=quiet,
                                  respond=quiet, delete=quiet, channel=types.SimpleNamespace(send=quiet))
    await run("team_create", maker, "Greens", *[types.SimpleNamespace(id=u, mention=str(u)) for u in (65, 64, 63, 62, 61)])
    slots = dict(db.execute("SELECT discord_id, slot FROM team_members"))
    assert slots == {65: "TOP", 64: "JUNGLE", 63: "MIDDLE", 62: "BOTTOM", 61: "UTILITY"}, slots
    group = next(c for c in core.bot.pending_application_commands if c.name == "team")
    create = next(c for c in group.subcommands if c.name == "create")
    assert [o.name for o in create.options] == ["name", "top", "jungle", "mid", "bot", "support"] and group.guild_ids == [1]
    assert db.execute("SELECT captain_id FROM teams WHERE name = 'Greens'").fetchone()[0] == 65

    assert team_mod.name_problem("Green Machine") is None and "2 words" in team_mod.name_problem("The Green Machine") and team_mod.name_problem("x")

    # leaving: a member just goes, the captain loses the captaincy, and an emptied team is deleted unless it's in the bracket
    greens = dict(db.execute("SELECT id, name, captain_id FROM teams WHERE name = 'Greens'").fetchone())
    assert not bot["in_bracket"](greens["id"])
    assert await bot["remove_member"](None, greens, 61) == "removed" and await bot["remove_member"](None, greens, 61) is None
    assert await bot["remove_member"](None, greens, 65) == "removed"
    assert db.execute("SELECT captain_id FROM teams WHERE id = ?", (greens["id"],)).fetchone()[0] is None
    for uid in (64, 63, 62):
        status = await bot["remove_member"](None, greens, uid)
    assert status == "deleted" and not db.execute("SELECT 1 FROM teams WHERE id = ?", (greens["id"],)).fetchone()
    db.execute("INSERT INTO teams (id, name) VALUES (9, 'Gold')")
    db.execute("INSERT INTO team_members (team_id, discord_id, slot) VALUES (9, 65, 'TOP')")
    db.execute("INSERT INTO matches (round, slot, team_a, best_of) VALUES (1, 5, 9, 1)")
    assert await bot["remove_member"](None, {"id": 9, "captain_id": None}, 65) == "removed"   # in the bracket: kept, even empty
    db.execute("INSERT INTO team_members (team_id, discord_id, slot) VALUES (9, 65, 'TOP')")
    db.commit()

    # a player on a team can't switch Riot accounts unless staff approved it; the approval is used up by the switch
    assert bot["switch_lock"](65, "new") == "Gold" and bot["switch_lock"](65, "p65") is None
    db.execute("UPDATE players SET switch_ok = 1 WHERE discord_id = 65")
    assert bot["switch_lock"](65, "new") is None
    bot["mark_verified"](65, dict(puuid="new", game_name="N", tag_line="X"), "na1", 1)
    row = db.execute("SELECT puuid, switch_ok, tier, summoner_level FROM players WHERE discord_id = 65").fetchone()
    assert tuple(row) == ("new", 0, None, None) and db.execute("SELECT 1 FROM team_members WHERE discord_id = 65").fetchone()

    # a channel the bot can't write in: the card stays in the private reply, which must not be deleted
    posted = []

    async def follow(*args, **kw):
        posted.append(kw)

    blocked = types.SimpleNamespace(author=types.SimpleNamespace(id=7, mention="@ann"), channel=None,
                                    followup=types.SimpleNamespace(send=follow))
    assert await bot["post_public"](blocked, "card") is False       # False tells the caller not to delete the private reply
    assert posted[0]["ephemeral"] and posted[0]["embed"] == "card", posted

    # errors reach the owner's DMs, and a repeating one is sent once
    dms = []

    async def dm_owner(text):
        dms.append(text)

    patch(dm_owner=dm_owner)
    bot["alerted"].clear()
    for _ in range(3):
        bot["report"]("Riot API key invalid or expired.")
    await REAL_SLEEP(0.05)
    assert dms == ["Riot API key invalid or expired."], dms


REAL_SLEEP = asyncio.sleep


async def main():
    await limiter_checks()
    await verify_checks()
    print("ok")


asyncio.run(main())
