"""What every part of the bot shares: the Discord client, the database, logging, error alerts and the staff check."""
import asyncio
import os
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

import discord
from dotenv import load_dotenv

load_dotenv(override=True)  # values in the env file win over any stale variable already in the OS environment
sys.path.append(str(Path(__file__).parent.parent))  # so `database` is importable

import riot  # noqa: E402
from database.db import connect  # noqa: E402

bot = discord.Bot(debug_guilds=[int(os.environ["GUILD_ID"])])
db = connect()
STAFF_ROLE = "Staff"                                     # may fix teams, approve account switches and /unregister


async def can_manage(ctx):
    """Server managers and the bot's owner (the Discord application's owner or team) may do manager-only things."""
    return bool(getattr(getattr(ctx.author, "guild_permissions", None), "manage_guild", False)) or await bot.is_owner(ctx.author)


async def is_staff(ctx):
    """The staff role, server managers and the bot owner: they can fix any team."""
    return any(r.name.lower() == STAFF_ROLE.lower() for r in getattr(ctx.author, "roles", [])) or await can_manage(ctx)


def log(msg, **_):
    """Console diagnostics with a time, so a report like 'it didn't work a few minutes ago' can be lined up with the log."""
    print(f"{datetime.now():%H:%M:%S} {msg}", flush=True)


# ---- errors also go to the bot owner's DMs ----
ALERT_EVERY = 3600          # the same error is sent once an hour at most
ALERT_MAX = 10              # and never more than this many DMs an hour in total
alerted = {}                # error's last line -> when it was last sent
alert_tasks = set()         # asyncio only keeps weak references to tasks


async def dm_owner(text):
    try:
        app = await bot.application_info()
        owner = await bot.fetch_user(app.team.owner_id) if app.team else app.owner
        await owner.send(f"Bot error:\n```\n{text[-1800:]}\n```")
    except Exception as e:                                  # DMs closed, Discord down: the console still has it
        log(f"[alert] couldn't DM the owner: {e}")


def report(what):
    """Log an error and tell the owner."""
    log(what)
    now, key = time.time(), what.strip().splitlines()[-1][:200]
    recent = [k for k, when in alerted.items() if now - when < ALERT_EVERY]
    if key in recent or len(recent) >= ALERT_MAX:
        return
    try:
        task = asyncio.get_running_loop().create_task(dm_owner(what))
    except RuntimeError:                                    # not connected yet
        return
    alerted[key] = now
    alert_tasks.add(task)
    task.add_done_callback(alert_tasks.discard)


riot.ALERT = report                                         # an expired API key is reported from inside riot.py



async def loop_failed(error):
    """Attached to every background loop with `loop.error(loop_failed)`."""
    report("[background loop]\n" + "".join(traceback.format_exception(error)))


async def post_public(ctx, embed):
    """An ordinary channel message. A follow-up to a private reply shows everyone else "Message could not be loaded".
    Returns False if only the private fallback could be sent: the caller must then keep the private reply, which holds it."""
    try:
        await ctx.channel.send(ctx.author.mention, embed=embed, allowed_mentions=discord.AllowedMentions.none())   # named, not pinged
    except (discord.HTTPException, AttributeError) as e:   # the bot can't write in this channel: better a follow-up than nothing
        report(f"Can't post in #{ctx.channel}. Give the bot View Channel, Send Messages and Embed Links there. ({e})")
        await ctx.followup.send("I can't post in this channel, so only you can see this.", embed=embed, ephemeral=True)
        return False
    return True
