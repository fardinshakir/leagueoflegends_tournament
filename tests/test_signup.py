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
    source = (ROOT / "discord_bot" / "bot.py").read_text(encoding="utf-8").replace('bot.run(os.environ["DISCORD_TOKEN"])', "")
    bot = {"__name__": "bot_under_test", "__file__": str(ROOT / "discord_bot" / "bot.py")}
    exec(compile(source, "bot.py", "exec"), bot)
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

    bot.update(fetch_player=fetch_player, grant_roles=grant_roles, build_embed=lambda p: p["game_name"])
    ctx = types.SimpleNamespace(author=types.SimpleNamespace(id=7, mention="@ann"), respond=respond,
                                followup=types.SimpleNamespace(send=post))
    reg = {"puuid": "p1", "game_name": "Ann", "tag_line": "NA1", "icon": 5}

    await bot["advance"](ctx, reg, 5, "na1")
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


REAL_SLEEP = asyncio.sleep


async def main():
    await limiter_checks()
    await verify_checks()
    print("ok")


asyncio.run(main())
