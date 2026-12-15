import asyncio
import json
import os
import random
import sqlite3
import sys
import time
import traceback
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import discord
from discord.ext import tasks
from dotenv import load_dotenv

load_dotenv(override=True)  # .env wins over any stale variable already in the OS environment
sys.path.append(str(Path(__file__).parent.parent))  # so `database` is importable

import riot  # noqa: E402
from database.db import connect  # noqa: E402
from riot import RiotError, fetch_icon, fetch_player, icon_url, lookup_icon, resolve_account  # noqa: E402
from sync import Syncer, champion_names, set_top_champions, store_rows  # noqa: E402
from teams import LANES, rank_name, rank_value, team_average  # noqa: E402

bot = discord.Bot(debug_guilds=[int(os.environ["GUILD_ID"])])


async def can_manage(ctx):
    """Server managers and the bot's owner (the Discord application's owner or team) may do manager-only things."""
    return bool(getattr(getattr(ctx.author, "guild_permissions", None), "manage_guild", False)) or await bot.is_owner(ctx.author)
db = connect()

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


# ---- the rest of a player's match history is analysed in the background (see sync.py) ----
# Riot allows ~100 calls per 2 minutes on a development key; the worker uses SYNC_CALLS_PER_2MIN of them (leaving the rest for commands).
# With a production key, raise it. Every game is one call: 600 games at 50 per 2 minutes is about 24 minutes, once; after that only new games.
syncer = Syncer(db, per_2min=int(os.getenv("SYNC_CALLS_PER_2MIN", "50")), log=log, report=report)


@tasks.loop(hours=6)
async def refresh_loop():
    if refresh_loop.current_loop:                      # (skip the run at startup: enqueue_unfinished covers that)
        syncer.enqueue_everyone()                      # pick up games played since; cheap, only unseen games are fetched
    await refresh_discord_profiles()                   # (runs at startup too: it costs no Riot calls)


# ---- Discord name and avatar, copied for the website ----
async def save_discord(member):
    """Store a player's display name and avatar. The image is only downloaded when it has changed."""
    try:
        asset = member.display_avatar.with_size(64).with_static_format("png")
        row = db.execute("SELECT discord_avatar_key FROM players WHERE discord_id = ?", (member.id,)).fetchone()
        if not row:
            return
        image = None if row["discord_avatar_key"] == asset.key else await asset.read()
        with db:
            db.execute("UPDATE players SET discord_name = ?, discord_avatar = COALESCE(?, discord_avatar), discord_avatar_key = ? "
                       "WHERE discord_id = ?", (member.display_name, image, asset.key, member.id))
    except Exception as e:                                     # cosmetic: never let it break a registration
        log(f"[discord] couldn't save the profile of {member.id}: {e}")


async def refresh_discord_profiles():
    """Everyone's current name and avatar: fills in older rows and follows renames."""
    guild = bot.get_guild(int(os.environ["GUILD_ID"]))
    for r in db.execute("SELECT discord_id FROM players WHERE verified = 1").fetchall():
        try:
            await save_discord(await guild.fetch_member(r["discord_id"]))
        except (discord.HTTPException, AttributeError):        # left the server, or the guild isn't cached yet: keep what we have
            pass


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


def drop_registration(uid):
    db.execute("DELETE FROM pending_registrations WHERE discord_id = ?", (uid,))
    db.commit()


# ---- Discord roles: verified players get one, and lose the "unverified" one ----
VERIFIED_ROLE = os.getenv("VERIFIED_ROLE", "Verified")          # a role name or id. Empty = don't touch roles
UNVERIFIED_ROLE = os.getenv("UNVERIFIED_ROLE", "Unverified")    # taken away at the same time, if it exists (optional)


def find_role(guild, spec):
    """A role by id or (case-insensitive) name; None if unset or not in this server."""
    if not spec:
        return None
    if spec.isdigit():
        return guild.get_role(int(spec))
    return next((r for r in guild.roles if r.name.lower() == spec.lower()), None)


async def grant_roles(ctx):
    """Give the Verified role, take the Unverified one away. Returns "granted", "already", "no-role" or "failed".
    Never raises: the account is already verified and saved by now, so a Discord permission problem must not undo that."""
    member, guild = ctx.author, getattr(ctx.author, "guild", None)
    if guild is None:
        return "no-role"
    give, take = find_role(guild, VERIFIED_ROLE), find_role(guild, UNVERIFIED_ROLE)
    if give is None and VERIFIED_ROLE:
        log(f"[roles] there's no role matching VERIFIED_ROLE={VERIFIED_ROLE!r} in this server: nothing was assigned", flush=True)
    status = "no-role" if give is None else "already"
    try:
        if give is not None and give not in member.roles:
            await member.add_roles(give, reason="Riot account verified")
            status = "granted"
        if take is not None and take in member.roles:
            await member.remove_roles(take, reason="Riot account verified")
    except (discord.Forbidden, discord.HTTPException) as e:
        report(f"[roles] couldn't update roles for {member.display_name} ({e}). The bot needs Manage Roles, and its own role must be above "
               f"{give.name if give else VERIFIED_ROLE!r} and {take.name if take else UNVERIFIED_ROLE!r} in the role list.")
        return "failed"
    return status


def check_roles(guild):
    """Startup diagnostics: roles are the one thing that fails quietly, so say up front whether the bot can actually assign them."""
    me = guild.me
    for label, spec, required in (("Verified", VERIFIED_ROLE, True), ("Unverified", UNVERIFIED_ROLE, False)):
        role = find_role(guild, spec)
        if role is None:
            log(f"[roles] {label} role {spec!r}: not found" + (" (create it, or set VERIFIED_ROLE in .env)" if required else " (optional)"), flush=True)
        elif not (me.guild_permissions.manage_roles and me.top_role > role):
            log(f"[roles] {label} role {role.name!r}: found, but the bot can't assign it. Give the bot Manage Roles and move its role above this one.", flush=True)
        else:
            log(f"[roles] {label} role {role.name!r}: found, the bot can assign it", flush=True)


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


backfilled = False


@bot.event
async def on_ready():
    global backfilled
    print(f"Logged in as {bot.user}")
    sweep_stale()                                      # challenges that ran out while the bot was down become unverified accounts
    if not sweep_loop.is_running():
        sweep_loop.start()
    if not refresh_loop.is_running():
        refresh_loop.start()
        syncer.enqueue_unfinished()                    # anyone whose history wasn't fully analysed before the last restart
        asyncio.create_task(syncer.run())
        asyncio.create_task(profile_worker())
        asyncio.create_task(auto_verify_worker())
        for r in db.execute("SELECT discord_id, puuid FROM players WHERE verified = 1 AND summoner_level IS NULL").fetchall():
            profile_queue.put_nowait((r["discord_id"], r["puuid"], None))      # verified, but the bot stopped before pulling stats
    guild = bot.get_guild(int(os.environ["GUILD_ID"]))
    if guild:
        check_roles(guild)
    if backfilled:  # on_ready can fire again after a reconnect
        return
    backfilled = True
    for r in db.execute("SELECT puuid FROM players WHERE verified = 1").fetchall():
        set_top_champions(db, r["puuid"])              # no Riot calls: rebuilt from the games already stored
    # Rows saved before icon_url/platform existed: fill them in so /info and the web page show the icon.
    for r in db.execute("SELECT puuid FROM players WHERE icon_url IS NULL OR platform IS NULL").fetchall():
        try:
            platform, icon = await fetch_icon(r["puuid"])
            db.execute("UPDATE players SET platform = ?, icon_url = COALESCE(?, icon_url) WHERE puuid = ?",
                       (platform, icon, r["puuid"]))
            db.commit()
            print(f"Backfilled icon/server for {r['puuid'][:8]}…")
        except Exception as e:  # e.g. expired API key: leave the row, /update still fixes it
            print(f"Backfill skipped: {e}")


@bot.event
async def on_application_command_error(ctx, error):          # anything a command didn't handle itself
    report(f"[/{ctx.command.qualified_name}]\n" + "".join(traceback.format_exception(error)))
    try:
        await ctx.respond("Something went wrong. The bot owner has been told.", ephemeral=True)
    except discord.HTTPException:
        pass


@bot.event
async def on_error(event, *args, **kwargs):
    report(f"[{event}]\n{traceback.format_exc()}")


@sweep_loop.error
@refresh_loop.error
async def loop_failed(error):
    report("[background loop]\n" + "".join(traceback.format_exception(error)))


@bot.slash_command(description="Check the bot is alive")
async def ping(ctx: discord.ApplicationContext):
    await ctx.respond("pong")


TIER_COLORS = {"IRON": 0x8A8F98, "BRONZE": 0xC0733F, "SILVER": 0x8E9BAB, "GOLD": 0xD4A017, "PLATINUM": 0x1FA7A0,
               "EMERALD": 0x1FAA59, "DIAMOND": 0x4F7DF3, "MASTER+": 0xA855F7}
ROLES = {"TOP": "Top", "JUNGLE": "Jungle", "MIDDLE": "Mid", "BOTTOM": "Bot", "UTILITY": "Support"}


def rank_text(tier, div, lp):
    if not tier:
        return "Unranked"
    apex = tier in ("MASTER", "GRANDMASTER", "CHALLENGER")
    return f"{tier.title()} {lp} LP" if apex else f"{tier.title()} {div} · {lp} LP"


def bar(frac, n=10):
    f = int(frac * n + 0.5)  # round half up (Python's round() sends 6.5 down to 6)
    return "▰" * f + "▱" * (n - f)


def record(w, l):
    return f"{w}W {l}L" if w + l else "No games"


QUEUE_NAME = {"solo": "ranked solo", "flex": "ranked flex", "normal": "normal"}


def stats_label(p):
    """What the KDA / CS / vision / role numbers are based on, honestly (they are filled in as the background sync works)."""
    q, n = QUEUE_NAME.get(p.get("stats_queue") or "solo"), p["recent_games"]
    total, synced = p.get("stats_total"), p.get("stats_synced")
    if total is None:                                  # saved before whole-history stats existed
        return f"last {n} {q} games"
    if synced is not None and synced < total:
        return f"{synced} of {total} {q} games analysed so far, still syncing"
    return f"all {n} {q} games"


def build_embed(p):
    icon_url = p.get("icon_url")
    role = p["main_role"]
    tier = p["tier"] if p["tier"] not in ("GRANDMASTER", "CHALLENGER") else "MASTER+"  # bar color follows solo rank
    embed = discord.Embed(
        title=f"{p['game_name']}#{p['tag_line']}",
        description=f"Level {p['summoner_level']}" if p["summoner_level"] is not None else "Stats are still loading",
        color=TIER_COLORS.get("MASTER+" if tier == "MASTER" else tier, 0x94A3B8),
    )
    if icon_url:
        embed.set_thumbnail(url=icon_url)

    rq = p.get("rank_queue") or ("solo" if p["tier"] else None)         # which queue the main rank came from (older rows: solo)
    if rq == "solo":
        embed.add_field(name="Solo/Duo", value=f"**{rank_text(p['tier'], p['division'], p['lp'])}**\n{record(p['wins'], p['losses'])}")
    else:                                                               # flex fallback or unranked: there is no Solo/Duo rank to show
        embed.add_field(name="Solo/Duo", value="**Unranked**")
    embed.add_field(name="Flex", value=f"**{rank_text(p['flex_tier'], p['flex_division'], p['flex_lp'])}**\n"
                    f"{record(p['flex_wins'], p['flex_losses'])}" + ("\n(no Solo/Duo rank, so this is the rank shown)" if rq == "flex" else ""))
    second = p.get("secondary_role")
    embed.add_field(name="Roles", value=f"**{ROLES.get(role, '–')}**" + (f" · {ROLES[second]}" if second else ""))

    games = p["wins"] + p["losses"]
    if games:
        scope = {"solo": "ranked solo", "flex": "ranked flex"}.get(rq) or f"{QUEUE_NAME.get(p.get('stats_queue') or 'normal')} games"
        embed.add_field(name=f"{'Overall win rate' if rq else 'Win rate'} · {scope}", inline=False,
                        value=f"`{bar(p['win_rate'])}` **{p['win_rate']:.0%}** over {games} games")
    if p["recent_games"]:
        ratio = f"{p['avg_kda']:.1f}:1 KDA"
        if p.get("avg_kills") is not None:  # rows saved before these columns existed fall back to the ratio only
            kda = f"**{p['avg_kills']:.1f} / {p['avg_deaths']:.1f} / {p['avg_assists']:.1f}**\n{ratio}"
        else:
            kda = f"**{ratio}**"
        embed.add_field(name="KDA (avg per game)", value=kda)
        embed.add_field(name="CS / min", value=f"**{p['avg_cs_per_min']}**")
        embed.add_field(name="Vision / min", value=f"**{p['avg_vision_per_min']}**")

    champs = [c for c in json.loads(p["top_champions"] or "[]") if "games" in c]
    if champs:
        embed.add_field(name="Most played in ranked", inline=False, value="\n".join(
            f"{i}. **{c['name']}** · {c['games']} games · {c['wins'] / c['games']:.0%} wins" for i, c in enumerate(champs, 1)))
    footer = f"Mastery score {p['mastery_score'] or 0:,}"
    if p["recent_games"]:
        footer += f" · KDA, CS, vision, role: {stats_label(p)}"
    footer += " · Verified" if p.get("verified") else " · Not verified"
    embed.set_footer(text=footer)
    return embed


@bot.slash_command(description="Link your Riot account (you'll prove it's yours with a profile icon)")
async def register(ctx: discord.ApplicationContext, riot_id: discord.Option(str, "Name#TAG")):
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
    await ctx.respond(embed=challenge_embed(
        "Verify your Riot account", f"Found **{acct['game_name']}#{acct['tag_line']}**. Before it's registered, prove it's yours:", reg["icon"], "/verify"))


@bot.slash_command(description="Refresh your stats from Riot")
async def update(ctx: discord.ApplicationContext):
    await ctx.defer(ephemeral=True)
    row = db.execute("SELECT puuid, verified FROM players WHERE discord_id = ?", (ctx.author.id,)).fetchone()
    if not row:
        return await ctx.respond("You're not registered yet. Use `/register Name#TAG` first.")
    if not row["verified"]:
        return await ctx.respond("Your account isn't verified yet. Run `/verify` first.")
    await save_and_post(ctx, puuid=row["puuid"])  # by puuid, so it still works after a Riot ID rename


STAFF_ROLE = "Gaming Staff"                                     # the only role allowed to /unregister


@bot.slash_command(description="Unlink a user's Riot account (Gaming Staff only)")
async def unregister(ctx: discord.ApplicationContext, user: discord.Option(discord.Member, "The Discord user to unregister")):
    await ctx.defer(ephemeral=True)
    if not (any(r.name.lower() == STAFF_ROLE.lower() for r in getattr(ctx.author, "roles", [])) or await bot.is_owner(ctx.author)):
        return await ctx.respond(f"Only the {STAFF_ROLE} role can use this command.")
    uid = user.id
    row = db.execute("SELECT game_name, tag_line FROM players WHERE discord_id = ?", (uid,)).fetchone()
    pending = db.execute("SELECT 1 FROM pending_registrations WHERE discord_id = ?", (uid,)).fetchone()
    if not row and not pending:
        return await ctx.respond(f"{user.mention} doesn't have a registered account.")
    db.execute("DELETE FROM team_members WHERE discord_id = ?", (uid,))   # the team stays, one player short
    db.execute("DELETE FROM players WHERE discord_id = ?", (uid,))
    db.execute("DELETE FROM pending_registrations WHERE discord_id = ?", (uid,))
    db.commit()
    # roles are best effort: the account is already gone, so a permission problem only gets logged
    member, guild = user, getattr(user, "guild", None)
    if guild is not None:
        give, take = find_role(guild, UNVERIFIED_ROLE), find_role(guild, VERIFIED_ROLE)
        try:
            if take is not None and take in member.roles:
                await member.remove_roles(take, reason="Unregistered")
            if give is not None and give not in member.roles:
                await member.add_roles(give, reason="Unregistered")
        except (discord.Forbidden, discord.HTTPException) as e:
            report(f"[roles] couldn't update roles for {member.display_name} on unregister ({e})")
    log(f"[unregister] {member.display_name} by {ctx.author.display_name}", flush=True)
    await ctx.respond(f"Unlinked {row['game_name']}#{row['tag_line']} from {user.mention}." if row else f"Cancelled {user.mention}'s pending registration.")


async def riot_id_suggestions(ctx: discord.AutocompleteContext):
    rows = db.execute(
        "SELECT game_name || '#' || tag_line AS rid FROM players "
        "WHERE verified = 1 AND game_name || '#' || tag_line LIKE ? ORDER BY game_name LIMIT 25", (f"%{ctx.value}%",))
    return [r["rid"] for r in rows]


@bot.slash_command(description="Show a player's profile (yours by default)")
async def info(ctx: discord.ApplicationContext,
               user: discord.Option(discord.Member, "Look up by Discord user", required=False, default=None),
               riot_id: discord.Option(str, "Or look up by Riot ID (Name#TAG)", required=False, default=None,
                                       autocomplete=riot_id_suggestions)):
    if user and riot_id:
        return await ctx.respond("Pick either a Discord user or a Riot ID, not both.", ephemeral=True)

    if riot_id:
        name, sep, tag = riot_id.strip().rpartition("#")
        if not sep:  # no '#': treat the whole input as a name and match any tag
            name, tag = tag, ""
        rows = db.execute(
            "SELECT * FROM players WHERE verified = 1 AND lower(game_name) = lower(?) AND (? = '' OR lower(tag_line) = lower(?))",
            (name, tag, tag)).fetchall()                         # (an unverified account doesn't exist as far as anyone else can tell)
        if not rows:
            if await bot.is_owner(ctx.author):                   # the owner may look anyone up, straight from Riot
                return await show_unregistered(ctx, riot_id.strip())
            return await ctx.respond(f"**{riot_id}** isn't registered.", ephemeral=True)
        if len(rows) > 1:
            return await ctx.respond(f"Several players are named **{name}**. Include the tag, like `{name}#TAG`.",
                                     ephemeral=True)
        return await ctx.respond(embed=build_embed(dict(rows[0])))

    target = user or ctx.author
    row = db.execute("SELECT * FROM players WHERE discord_id = ?", (target.id,)).fetchone()
    if row and not row["verified"] and target == ctx.author:
        return await ctx.respond("You haven't finished verifying. Run `/verify` to get a new icon to set.", ephemeral=True)
    if not row or not row["verified"]:
        msg = ("You're not registered yet. Use `/register Name#TAG`." if target == ctx.author
               else f"**{target.display_name}** isn't registered.")
        return await ctx.respond(msg, ephemeral=True)
    await ctx.respond(embed=build_embed(dict(row)))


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


async def show_unregistered(ctx, riot_id):
    """A live card for an account that isn't registered. Private, and nothing is saved."""
    await ctx.defer(ephemeral=True)
    try:
        p = await fetch_player(riot_id)
    except RiotError as e:
        return await ctx.respond(str(e), ephemeral=True)
    except Exception:
        report(traceback.format_exc())
        return await ctx.respond("Something went wrong talking to Riot. Try again in a minute.", ephemeral=True)
    ranked = [r for r in p.pop("_rows") if r["queue"] in (420, 440) and r["duration"] >= 300 and r["champion"]]
    p["top_champions"] = json.dumps([
        {"name": champion_names().get(c.lower(), c), "games": n, "wins": sum(r["win"] for r in ranked if r["champion"] == c)}
        for c, n in Counter(r["champion"] for r in ranked).most_common(3)])
    p["stats_total"] = None                                    # no background sync for them: label it "last N games"
    await ctx.respond(embed=build_embed(p), ephemeral=True)


async def save_and_post(ctx, riot_id=None, puuid=None, verified=False):
    """The full stats pull for /update: save the player and post their card."""
    try:
        p = save_player(ctx.author.id, await fetch_player(riot_id, puuid))
    except RiotError as e:
        await ctx.respond(str(e))
        return False
    except sqlite3.IntegrityError:
        await ctx.respond("That Riot account is already registered by another Discord user.")
        return False
    except Exception:  # network error, unexpected Riot payload, etc: log it, never leave the user hanging
        report(traceback.format_exc())
        await ctx.respond("Something went wrong talking to Riot. Try again in a minute.")
        return False

    if await post_public(ctx, build_embed(p)):
        await ctx.delete()  # drop the private "thinking" placeholder
    return True


def save_player(uid, p):
    """Store a fetch_player() result and queue the rest of their history. Returns the row, ready for a card."""
    p.pop("profile_icon_id")                                  # not a column
    rows = p.pop("_rows", [])                                 # the games analysed instantly: stored so the sync doesn't fetch them again
    p["discord_id"] = uid
    p["rank_updated"] = datetime.now(timezone.utc).isoformat()
    updates = ", ".join(f"{c} = excluded.{c}" for c in p if c != "discord_id")  # keeps created_at and verified
    with db:
        db.execute(f"INSERT INTO players ({', '.join(p)}) VALUES ({', '.join('?' * len(p))}) "
                   f"ON CONFLICT(discord_id) DO UPDATE SET {updates}", list(p.values()))
    store_rows(db, p["puuid"], rows)
    p["top_champions"] = set_top_champions(db, p["puuid"])
    syncer.enqueue(p["puuid"])
    p["verified"] = db.execute("SELECT verified FROM players WHERE discord_id = ?", (uid,)).fetchone()[0]
    return p


def mark_verified(uid, reg, platform, icon_id):
    """Save a proven account with no stats yet; profile_worker fills them in. summoner_level stays NULL until then."""
    now = datetime.now(timezone.utc).isoformat()
    with db:
        db.execute("DELETE FROM players WHERE puuid = ? AND discord_id != ? AND verified = 0", (reg["puuid"], uid))
        db.execute(
            "INSERT INTO players (discord_id, puuid, game_name, tag_line, platform, icon_url, verified, verified_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 1, ?) ON CONFLICT(discord_id) DO UPDATE SET puuid = excluded.puuid, "
            "game_name = excluded.game_name, tag_line = excluded.tag_line, platform = excluded.platform, "
            "icon_url = excluded.icon_url, verified = 1, verified_at = excluded.verified_at, summoner_level = NULL",
            (uid, reg["puuid"], reg["game_name"], reg["tag_line"], platform, icon_url(icon_id), now))


profile_queue = asyncio.Queue()          # (discord id, puuid, ctx to post the card to; None after a restart)


async def profile_worker():
    """Pulls rank and stats for newly verified players, one at a time. Commands always get the Riot key first."""
    riot.PRIORITY.set(1)
    while True:
        uid, puuid, ctx = await profile_queue.get()

        def waiting():
            return db.execute("SELECT 1 FROM players WHERE discord_id = ? AND puuid = ? AND summoner_level IS NULL",
                              (uid, puuid)).fetchone()
        try:
            if not waiting():                                  # unregistered, or /update got there first
                continue
            data = await fetch_player(puuid=puuid)
            if not waiting():                                  # unregistered while we were fetching: don't bring them back
                continue
            p = save_player(uid, data)
        except Exception as e:                                 # expired key, network...: keep them in line
            report(f"[profile] couldn't pull stats ({e}); will retry")
            profile_queue.put_nowait((uid, puuid, ctx))
            await asyncio.sleep(60)
            continue
        log(f"[profile] {p['game_name']}#{p['tag_line']}: loaded, {profile_queue.qsize()} still waiting")
        if ctx is not None:
            try:
                await post_public(ctx, build_embed(p))
            except discord.HTTPException as e:
                log(f"[profile] couldn't post the card ({e})")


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


@bot.slash_command(description="Finish registering: check that your profile icon matches the challenge")
async def verify(ctx: discord.ApplicationContext):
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


@bot.slash_command(description="Accounts that were registered but never verified (server managers only)")
async def unverified(ctx: discord.ApplicationContext):
    if not await can_manage(ctx):
        return await ctx.respond("Only server managers can see this.", ephemeral=True)
    sweep_stale()
    stale = db.execute("SELECT discord_id, game_name, tag_line, created_at FROM players WHERE verified = 0 ORDER BY created_at").fetchall()
    live = db.execute("SELECT discord_id, game_name, tag_line, expires_at FROM pending_registrations ORDER BY expires_at").fetchall()
    def lines(rows, extra):
        out = [f"<@{r['discord_id']}> · **{r['game_name']}#{r['tag_line']}** · {extra(r)}" for r in rows[:25]]
        return "\n".join(out + ([f"…and {len(rows) - 25} more"] if len(rows) > 25 else [])) or "None"
    embed = discord.Embed(title="Unverified accounts", color=0x94A3B8)
    embed.add_field(name=f"Not finished ({len(stale)})", value=lines(stale, lambda r: f"since {r['created_at']} UTC"), inline=False)
    embed.add_field(name=f"Verifying right now ({len(live)})", value=lines(live, lambda r: f"expires in {max(0, int((r['expires_at'] - time.time()) / 60))} min"), inline=False)
    embed.set_footer(text="They can run /verify to continue. Unverified accounts are hidden from the website and from teams.")
    await ctx.respond(embed=embed, ephemeral=True)


@bot.slash_command(description="Check that the Riot API key works (bot owner only)")
async def apitest(ctx: discord.ApplicationContext,
                  riot_id: discord.Option(str, "Riot ID to test with (default: a registered player)", required=False, default=None)):
    if not await bot.is_owner(ctx.author):
        return await ctx.respond("Only the bot owner can use this.", ephemeral=True)
    await ctx.defer(ephemeral=True)
    if riot_id:
        name, _, tag = riot_id.strip().rpartition("#")
        row = db.execute("SELECT puuid FROM players WHERE game_name = ? COLLATE NOCASE AND tag_line = ? COLLATE NOCASE",
                         (name, tag)).fetchone()
    else:
        row = db.execute("SELECT game_name, tag_line, puuid FROM players ORDER BY discord_id = ? DESC LIMIT 1", (ctx.author.id,)).fetchone()
        if not row:
            return await ctx.respond("Nobody is registered yet, so give a `riot_id` to test with.", ephemeral=True)
        riot_id = f"{row['game_name']}#{row['tag_line']}"
    try:
        results, puuid = await riot.check_api(riot_id)
    except RiotError as e:
        return await ctx.respond(str(e), ephemeral=True)
    except Exception as e:                                     # no network, no key set...
        report(traceback.format_exc())
        return await ctx.respond(f"The test couldn't run: {type(e).__name__}.", ephemeral=True)
    meaning = {200: "OK", 401: "no key sent", 403: "key refused, or not allowed for this API",
               404: "not found", 429: "rate limited"}
    lines = [f"`{api}` {status} {meaning.get(status, 'error')}" for api, status in results]
    if row and puuid and row["puuid"] != puuid:
        lines.append("\nThis player was saved under a different API key, so their stored ID no longer works. "
                     "Players saved with the old key need to register again.")
    await ctx.respond(f"Riot API test with **{riot_id}**\n" + "\n".join(lines), ephemeral=True)


@bot.slash_command(description="Who is waiting to be verified (bot owner only)")
async def inqueue(ctx: discord.ApplicationContext):
    if not await bot.is_owner(ctx.author):
        return await ctx.respond("Only the bot owner can see this.", ephemeral=True)
    now = time.time()
    icon = db.execute("SELECT discord_id, game_name, tag_line, expires_at FROM pending_registrations WHERE expires_at > ? "
                      "ORDER BY expires_at", (now,)).fetchall()
    stats = db.execute("SELECT discord_id, game_name, tag_line FROM players WHERE verified = 1 AND summoner_level IS NULL "
                       "ORDER BY verified_at").fetchall()

    def last_check(uid):
        when = checked.get(uid, (None, None))[1]
        return f"checked {int(now - when)}s ago" if when else "not checked yet"

    def lines(rows, extra):
        out = [f"<@{r['discord_id']}> · **{r['game_name']}#{r['tag_line']}**{extra(r)}" for r in rows[:15]]
        return "\n".join(out + ([f"…and {len(rows) - 15} more"] if len(rows) > 15 else [])) or "Nobody"
    embed = discord.Embed(title="Verification queue", color=0x94A3B8)
    embed.add_field(name=f"Waiting for the icon ({len(icon)})", inline=False,
                    value=lines(icon, lambda r: f" · {int((r['expires_at'] - now) / 60)} min left · {last_check(r['discord_id'])}")[:1024])
    embed.add_field(name=f"Verified, stats loading ({len(stats)})", inline=False, value=lines(stats, lambda r: "")[:1024])
    await ctx.respond(embed=embed, ephemeral=True)


team = bot.create_group("team", "Create and manage teams")


def find_players(riot_id):
    """Registered players matching 'Name#TAG' (or just 'Name': any tag), case-insensitive."""
    name, sep, tag = riot_id.strip().rpartition("#")
    if not sep:
        name, tag = tag, ""
    return db.execute("SELECT * FROM players WHERE lower(game_name) = lower(?) AND (? = '' OR lower(tag_line) = lower(?))",
                      (name, tag, tag)).fetchall()


def pool_average():
    """Average rank value of every registered, ranked player: what an unranked teammate counts as."""
    vals = [rank_value(dict(r)) for r in db.execute("SELECT tier, division, lp FROM players WHERE tier IS NOT NULL")]
    return sum(vals) / len(vals) if vals else None


def team_embed(name, lanes, creator, pool):
    members = [p for _, p in lanes]
    avg, unranked = team_average(members, pool), sum(1 for p in members if not p["tier"])
    avg_name = rank_name(avg) if avg is not None else "Unranked"
    tier = avg_name.split()[0].upper()
    desc = f"Average rank **{avg_name}**"
    if unranked and avg is not None:          # (no average at all when nobody is ranked, so nothing to count them at)
        desc += f"\n-# {unranked} unranked {'player is' if unranked == 1 else 'players are'} counted at the average rank of all players"
    embed = discord.Embed(title=f"Team created: {name}", description=desc,
                          color=TIER_COLORS.get("MASTER+" if tier in ("MASTER", "GRANDMASTER", "CHALLENGER") else tier, 0x94A3B8))
    for lane, p in lanes:
        note = "" if lane in (p["main_role"], p["secondary_role"]) else (" · off-role" if p["main_role"] else " · no role data")
        embed.add_field(name=ROLES[lane],
                        value=f"**{p['game_name']}#{p['tag_line']}**\n"
                              f"{rank_text(p['tier'], p['division'], p['lp'])}{note}")
    embed.set_footer(text=f"Created by {creator.display_name}")
    return embed


def player_option(role, **kw):
    return discord.Option(discord.Member, f"{role} player (a Discord user)", **kw)


@team.command(name="create", description="Create a team of 5 registered players")
async def team_create(ctx: discord.ApplicationContext, name: discord.Option(str, "Team name"),
                      top: player_option("Top"), jungle: player_option("Jungle"), mid: player_option("Mid"),
                      adc: player_option("Bot", name="bot"), support: player_option("Support")):
    await ctx.defer(ephemeral=True)          # private until it has worked, so every error below stays private
    name = " ".join(name.split())
    if not 2 <= len(name) <= 32:
        return await ctx.respond("Team names must be 2 to 32 characters.")

    members, missing, unverified, loading = [], [], [], []
    for user in (top, jungle, mid, adc, support):       # same order as LANES
        row = db.execute("SELECT * FROM players WHERE discord_id = ?", (user.id,)).fetchone()
        if row is None:
            missing.append(user.mention)
        elif not row["verified"]:
            unverified.append(user.mention)
        elif row["summoner_level"] is None:              # rank and roles come from their stats, so wait for those
            loading.append(user.mention)
        else:
            members.append(dict(row))
    if missing:
        return await ctx.respond(f"These users aren't registered yet: {', '.join(missing)}.\n"
                                 "They need to run `/register Name#TAG` first, then try again.")
    if unverified:
        return await ctx.respond(f"These users haven't finished verifying: {', '.join(unverified)}.\n"
                                 "They need to run `/verify` first, then try again.")
    if loading:
        return await ctx.respond(f"Still loading stats for {', '.join(loading)}. Try again in a few minutes.")
    ids = [m["discord_id"] for m in members]
    if len(set(ids)) < 5:
        return await ctx.respond("A player is listed more than once. A team needs 5 different players.")

    if ctx.author.id not in ids and not await can_manage(ctx):
        return await ctx.respond("You can only create a team that you're on. (Server managers can create teams for anyone.)")
    taken = db.execute(
        f"SELECT p.game_name, p.tag_line, t.name AS team FROM team_members m JOIN players p ON p.discord_id = m.discord_id "
        f"JOIN teams t ON t.id = m.team_id WHERE m.discord_id IN ({', '.join('?' * len(ids))})", ids).fetchall()
    if taken:
        return await ctx.respond("\n".join(f"**{r['game_name']}#{r['tag_line']}** is already on **{r['team']}**." for r in taken))
    if db.execute("SELECT 1 FROM teams WHERE name = ? COLLATE NOCASE", (name,)).fetchone():
        return await ctx.respond(f"A team called **{name}** already exists. Pick another name.")

    lanes = list(zip(LANES, members))
    try:
        with db:                              # one transaction: the team and all five members, or nothing
            tid = db.execute("INSERT INTO teams (name) VALUES (?)", (name,)).lastrowid
            db.executemany("INSERT INTO team_members (team_id, discord_id, slot) VALUES (?, ?, ?)",
                           [(tid, p["discord_id"], lane) for lane, p in lanes])
    except sqlite3.IntegrityError:
        return await ctx.respond("Couldn't create the team: one of the players joined another team a moment ago. Try again.")

    if await post_public(ctx, team_embed(name, lanes, ctx.author, pool_average())):
        await ctx.delete()                    # drop the private placeholder


async def team_names(ctx: discord.AutocompleteContext):
    typed = (ctx.value or "").lower()
    names = [r["name"] for r in db.execute("SELECT name FROM teams ORDER BY name COLLATE NOCASE")]
    return [n for n in names if typed in n.lower()][:25]


@team.command(name="remove", description="Delete a team (staff and server managers)")
async def team_remove(ctx: discord.ApplicationContext,
                      name: discord.Option(str, "Team name", autocomplete=team_names)):
    await ctx.defer(ephemeral=True)
    staff = any(r.name.lower() == STAFF_ROLE.lower() for r in getattr(ctx.author, "roles", []))
    if not (staff or await can_manage(ctx)):
        return await ctx.respond(f"Only {STAFF_ROLE} or server managers can remove a team.")
    row = db.execute("SELECT id, name FROM teams WHERE name = ? COLLATE NOCASE", (" ".join(name.split()),)).fetchone()
    if not row:
        return await ctx.respond(f"There's no team called **{name}**.")
    try:
        with db:
            db.execute("DELETE FROM teams WHERE id = ?", (row["id"],))       # the roster rows go with it
    except sqlite3.IntegrityError:                                           # matches point at it
        return await ctx.respond(f"**{row['name']}** is in the bracket, so it can't be removed.")
    log(f"[team remove] {row['name']} by {ctx.author.display_name}")
    await ctx.respond(f"Removed **{row['name']}**. Its players are free to join another team.")


bot.run(os.environ["DISCORD_TOKEN"])
