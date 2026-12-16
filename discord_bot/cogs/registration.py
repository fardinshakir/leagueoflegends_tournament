"""Registering a Riot account: the icon challenge, /register, /verify, and the checks that finish it."""
import asyncio
import os
import random
import sqlite3
import time
import traceback
from datetime import datetime, timezone
from types import SimpleNamespace

import discord
from discord.ext import commands, tasks

import riot
from cogs.profiles import profile_queue, save_discord
from core import STAFF_ROLE, bot, db, log, loop_failed, report
from riot import RiotError, icon_url, lookup_icon, resolve_account
from roles import check_roles, grant_roles

# ---- registration = proving the account is yours: the icon challenge ----
# /register looks the account up (cheaply), then asks the player to set their League profile icon to one we pick at random.
# /verify checks it. Only after it matches do we pull their full stats, save them and show a profile: nothing is stored
# for an account nobody has proven. Only the account's owner can change its icon, so a match proves ownership.
CHALLENGE_MINUTES = 30
STARTER_ICONS = range(29)          # profile icons 0-28 are the free starter icons every account already owns


def start_registration(uid, acct):
    """acct: {puuid, game_name, tag_line, icon_id}. Picks the challenge icon: random, never the one they have now."""
    icon = random.choice([i for i in STARTER_ICONS if i != acct["icon_id"]])
    now = time.time()
    db.execute("INSERT OR REPLACE INTO pending_registrations (discord_id, puuid, game_name, tag_line, icon, started_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
               (uid, acct["puuid"], acct["game_name"], acct["tag_line"], icon, now, now + CHALLENGE_MINUTES * 60))
    db.commit()
    return active_registration(uid)


def active_registration(uid):
    """The registration this user has in progress, or None. Kept in the database, so it survives a bot restart."""
    row = db.execute("SELECT * FROM pending_registrations WHERE discord_id = ?", (uid,)).fetchone()
    if row and row["expires_at"] < time.time():
        keep_as_unverified(dict(row))
        drop_registration(uid)
        row = None
    return dict(row) if row else None


def keep_as_unverified(reg):
    """A registration whose challenge ran out isn't thrown away: the account is kept as an *unverified* player, so /verify can pick
    it up later with a fresh icon and nobody has to retype their Riot ID. Only the identity is saved (no stats are pulled for an
    account nobody has proven), and unverified accounts are hidden from the website, profiles and teams."""
    uid, puuid = reg["discord_id"], reg["puuid"]
    mine = db.execute("SELECT verified FROM players WHERE discord_id = ?", (uid,)).fetchone()
    if mine and mine["verified"]:
        return                                    # they already have a verified account; this was a lapsed attempt to switch to another
    held = db.execute("SELECT discord_id FROM players WHERE puuid = ?", (puuid,)).fetchone()
    if held and held["discord_id"] != uid:
        return                                    # someone else holds that account (verified, or an earlier unverified attempt)
    db.execute("INSERT OR REPLACE INTO players (discord_id, puuid, game_name, tag_line, verified) VALUES (?, ?, ?, ?, 0)",
               (uid, puuid, reg["game_name"], reg["tag_line"]))
    db.commit()


def sweep_stale():
    """Turn every registration whose challenge has expired into an unverified account (also done lazily when its owner next uses a command)."""
    for row in db.execute("SELECT * FROM pending_registrations WHERE expires_at < ?", (time.time(),)).fetchall():
        keep_as_unverified(dict(row))
        drop_registration(row["discord_id"])


@tasks.loop(minutes=5)
async def sweep_loop():
    sweep_stale()


sweep_loop.error(loop_failed)


def drop_registration(uid):
    db.execute("DELETE FROM pending_registrations WHERE discord_id = ?", (uid,))
    db.commit()


def challenge_embed(title, intro, icon_id, command, current_icon=None):
    embed = discord.Embed(title=title, color=0x4F7DF3, description=(
        f"{intro}\n\n**Set your League profile icon to the one shown below**, then run `{command}` again within {CHALLENGE_MINUTES} minutes.\n"
        "1. Open the League client and click your profile icon.\n"
        "2. Choose *Change icon* and pick this one.\n"
        "3. Come back and run the command again. You can switch your icon back afterwards.\n"
        "-# It can take a few minutes for your new icon to show up. That delay is on Riot's end, not the bot's. The bot keeps checking and finishes on its own, so you can just wait."))
    if icon_url(icon_id):
        embed.set_image(url=icon_url(icon_id))
    if current_icon is not None and icon_url(current_icon):      # what Riot says the account wears right now: tells "wrong icon" from "Riot hasn't caught up yet"
        embed.set_thumbnail(url=icon_url(current_icon))
        embed.description += "\n-# The small picture (top right) is the icon Riot currently shows on your account."
    return embed


def switch_lock(uid, puuid):
    """The team's name if this player is verified, on a team, and trying to move to a different Riot account without staff approval."""
    r = db.execute("SELECT t.name FROM players p JOIN team_members m ON m.discord_id = p.discord_id JOIN teams t ON t.id = m.team_id "
                   "WHERE p.discord_id = ? AND p.verified = 1 AND p.puuid != ? AND p.switch_ok = 0", (uid, puuid)).fetchone()
    return r["name"] if r else None


def switch_lock_msg(team_name):
    return (f"You're on **{team_name}**, so your account is locked to keep the teams balanced. "
            f"Ask {STAFF_ROLE} if you need to switch: they can approve it with `/allowswitch`.")


STALE_COLUMNS = ("tier division lp win_rate rank_queue stats_queue stats_total stats_synced flex_tier flex_division flex_lp mastery_score "
                 "top_champions recent_win_rate avg_kda avg_kills avg_deaths avg_assists avg_cs_per_min avg_vision_per_min main_role "
                 "secondary_role assigned_score assigned_tier rank_updated").split()


def mark_verified(uid, reg, platform, icon_id):
    """Save a proven account with no stats yet; profile_worker fills them in. summoner_level stays NULL until then."""
    now = datetime.now(timezone.utc).isoformat()
    with db:
        db.execute("DELETE FROM players WHERE puuid = ? AND discord_id != ? AND verified = 0", (reg["puuid"], uid))
        db.execute("UPDATE players SET " + ", ".join(f"{c} = NULL" for c in STALE_COLUMNS) + ", wins = 0, losses = 0, flex_wins = 0, "
                   "flex_losses = 0, recent_games = 0, switch_ok = 0 WHERE discord_id = ? AND puuid != ?", (uid, reg["puuid"]))   # a switch: drop the old account's numbers
        db.execute(
            "INSERT INTO players (discord_id, puuid, game_name, tag_line, platform, icon_url, verified, verified_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 1, ?) ON CONFLICT(discord_id) DO UPDATE SET puuid = excluded.puuid, "
            "game_name = excluded.game_name, tag_line = excluded.tag_line, platform = excluded.platform, "
            "icon_url = excluded.icon_url, verified = 1, verified_at = excluded.verified_at, summoner_level = NULL",
            (uid, reg["puuid"], reg["game_name"], reg["tag_line"], platform, icon_url(icon_id), now))


# ---- the bot checks pending icons itself, so nobody has to keep running /verify while Riot catches up ----
CHECK_GAP = 3        # seconds between automatic checks: at most 40 Riot calls per 2 minutes, however many are waiting
RECHECK = 45         # seconds before the same registration is looked at again
watching = {}        # discord id -> (ctx, when): where to reply. Lost on a restart, then the player gets a DM
checked = {}         # discord id -> (platform or None, when last checked)


async def reply_target(uid):
    """The command they ran if Discord still accepts replies to it (15 minutes), otherwise their DMs."""
    ctx, when = watching.get(uid, (None, 0))
    if ctx is not None and time.time() - when < 14 * 60:
        return ctx
    guild = bot.get_guild(int(os.environ["GUILD_ID"]))
    member = await guild.fetch_member(uid)

    async def dm(content=None, ephemeral=False, **kw):
        await member.send(content, **kw)
    return SimpleNamespace(author=member, respond=dm, followup=SimpleNamespace(send=dm), channel=SimpleNamespace(send=dm))


async def auto_check():
    """Check the one pending registration that has waited longest since its last look. Finishes it on a match."""
    now = time.time()
    due = [r for r in db.execute("SELECT * FROM pending_registrations WHERE expires_at > ?", (now,)).fetchall()
           if now - checked.get(r["discord_id"], (None, r["started_at"]))[1] >= RECHECK]
    if not due:
        return
    reg = min(due, key=lambda r: checked.get(r["discord_id"], (None, 0))[1])
    uid = reg["discord_id"]
    checked[uid] = (checked.get(uid, (None, 0))[0], now)          # marked first: a failing account can't hog the queue
    platform, icon_now = await lookup_icon(reg["puuid"], checked[uid][0])
    checked[uid] = (platform, now)
    fresh = active_registration(uid)                              # they may have verified or restarted meanwhile
    if fresh and fresh["puuid"] == reg["puuid"] and icon_now == fresh["icon"]:
        await advance(await reply_target(uid), fresh, icon_now, platform)


async def auto_verify_worker():
    riot.PRIORITY.set(1)                                          # behind commands, ahead of history sync
    while True:
        await asyncio.sleep(CHECK_GAP)
        try:
            await auto_check()
        except Exception as e:                                    # expired key, left the server, DMs closed...
            report(f"[auto-verify] {e}")


async def advance(ctx, reg, icon_now, platform):
    """A registration is waiting on its icon challenge: finish it if the icon matches, otherwise remind them."""
    log(f"[verify] {reg['game_name']}#{reg['tag_line']}: Riot reports icon {icon_now}, the challenge icon is {reg['icon']} -> "
          f"{'match' if icon_now == reg['icon'] else 'no match'}", flush=True)
    if icon_now != reg["icon"]:
        return await ctx.respond(embed=challenge_embed(
            "Not yet", f"Your profile icon isn't the challenge icon yet for **{reg['game_name']}#{reg['tag_line']}**.", reg["icon"], "/verify", current_icon=icon_now))
    if not active_registration(ctx.author.id):                        # /verify and the automatic check can both get here
        return await ctx.respond("You're already verified.", ephemeral=True)
    if locked := switch_lock(ctx.author.id, reg["puuid"]):            # joined a team (or approval was withdrawn) since /register
        drop_registration(ctx.author.id)
        return await ctx.respond(switch_lock_msg(locked), ephemeral=True)
    try:
        mark_verified(ctx.author.id, reg, platform, icon_now)          # proven: save it now, stats follow
    except sqlite3.IntegrityError:
        return await ctx.respond("That Riot account is already registered by another Discord user.", ephemeral=True)
    drop_registration(ctx.author.id)                                   # no await since the check above: only one caller gets this far
    watching.pop(ctx.author.id, None)
    checked.pop(ctx.author.id, None)
    profile_queue.put_nowait((ctx.author.id, reg["puuid"], ctx))       # queued before replying: a closed DM can't lose it
    await save_discord(ctx.author)
    role_failed = await grant_roles(ctx) == "failed"
    await ctx.respond(f"Verified **{reg['game_name']}#{reg['tag_line']}**. Your rank and stats are loading; "
                      "your profile card will follow when they're ready."
                      + ("\nI couldn't give you the Verified role. Please tell a server admin: the bot needs the Manage Roles "
                         "permission, with its role above the Verified role." if role_failed else ""), ephemeral=True)



started = False


class Registration(commands.Cog):
    @commands.Cog.listener()
    async def on_ready(self):
        global started
        sweep_stale()                                      # challenges that ran out while the bot was down become unverified accounts
        if not sweep_loop.is_running():
            sweep_loop.start()
        if not started:
            started = True
            asyncio.create_task(auto_verify_worker())
        guild = bot.get_guild(int(os.environ["GUILD_ID"]))
        if guild:
            check_roles(guild)

    @discord.slash_command(description="Link your Riot account (you'll prove it's yours with a profile icon)")
    async def register(self, ctx: discord.ApplicationContext, riot_id: discord.Option(str, "Name#TAG")):
        await ctx.defer(ephemeral=True)  # privacy is fixed at defer time: nothing public until the account is verified
        watching[ctx.author.id] = (ctx, time.time())
        try:
            acct = await resolve_account(riot_id)
        except RiotError as e:
            return await ctx.respond(str(e))
        except Exception:
            report(traceback.format_exc())
            return await ctx.respond("Something went wrong talking to Riot. Try again in a minute.")
        owner = db.execute("SELECT discord_id, verified FROM players WHERE puuid = ?", (acct["puuid"],)).fetchone()
        if owner and owner["verified"]:
            return await ctx.respond("You're already registered with this account. Use `/update` to refresh your stats."
                                     if owner["discord_id"] == ctx.author.id else "That Riot account is already registered by another Discord user.")
        if locked := switch_lock(ctx.author.id, acct["puuid"]):
            return await ctx.respond(switch_lock_msg(locked))
        mine = db.execute("SELECT game_name, tag_line FROM players WHERE discord_id = ? AND verified = 1", (ctx.author.id,)).fetchone()
        reg = active_registration(ctx.author.id)
        if reg and reg["puuid"] == acct["puuid"]:             # running /register again for the same account: they may have set the icon by now
            if acct["icon_id"] == reg["icon"]:
                return await advance(ctx, reg, acct["icon_id"], acct["platform"])
            mins = int((time.time() - reg["started_at"]) / 60)    # say plainly that this is the same, earlier challenge
            return await ctx.respond(embed=challenge_embed(
                "Verify your Riot account",
                f"You already started registering **{acct['game_name']}#{acct['tag_line']}** ({mins} min ago), and your profile icon isn't the challenge icon yet:",
                reg["icon"], "/verify", current_icon=acct["icon_id"]))
        reg = start_registration(ctx.author.id, acct)         # a new account (or a different one than before): fresh challenge
        log(f"[register] {acct['game_name']}#{acct['tag_line']}: challenge icon {reg['icon']} (account currently wears {acct['icon_id']})", flush=True)
        swap = (f"**This will replace your current account, {mine['game_name']}#{mine['tag_line']}, once you verify.** "
                "It stays active until then, and your rank and stats are reloaded from the new one.\n\n") if mine else ""
        await ctx.respond(embed=challenge_embed(
            "Verify your Riot account", f"{swap}Found **{acct['game_name']}#{acct['tag_line']}**. Before it's registered, prove it's yours:", reg["icon"], "/verify"))

    @discord.slash_command(description="Finish registering: check that your profile icon matches the challenge")
    async def verify(self, ctx: discord.ApplicationContext):
        await ctx.defer(ephemeral=True)
        watching[ctx.author.id] = (ctx, time.time())
        reg = active_registration(ctx.author.id)
        if not reg:
            row = db.execute("SELECT puuid, game_name, tag_line, verified FROM players WHERE discord_id = ?", (ctx.author.id,)).fetchone()
            if not row:
                log("[verify] nothing pending for this user (never started, or it expired)", flush=True)
                return await ctx.respond("I don't have a registration in progress for you. It may have expired (they last "
                                         f"{CHALLENGE_MINUTES} minutes). Run `/register Name#TAG` to start again.")
            if row["verified"]:
                status = await grant_roles(ctx)                   # (also fixes up people who verified before roles were set up)
                return await ctx.respond({"granted": "You're already verified. I've now given you the Verified role.",
                                          "failed": "You're already verified, but I couldn't give you the Verified role. Please tell a server admin."
                                          }.get(status, "You're already verified."))
            try:                                                  # an older, never-verified registration: put it through the challenge now
                _, icon_now = await lookup_icon(row["puuid"])
            except RiotError as e:
                return await ctx.respond(str(e))
            reg = start_registration(ctx.author.id, {**dict(row), "icon_id": icon_now})
            return await ctx.respond(embed=challenge_embed(
                "Verify your Riot account", f"Your registration for **{row['game_name']}#{row['tag_line']}** wasn't finished. Here's a fresh icon to set:",
                reg["icon"], "/verify"))
        try:
            platform, icon_now = await lookup_icon(reg["puuid"])
        except RiotError as e:
            return await ctx.respond(str(e))
        except Exception:
            report(traceback.format_exc())
            return await ctx.respond("Something went wrong talking to Riot. Try again in a minute.")
        await advance(ctx, reg, icon_now, platform)


def setup(bot):
    bot.add_cog(Registration())
