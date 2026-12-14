import json
import os
import random
import sqlite3
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

import discord
from dotenv import load_dotenv

load_dotenv(override=True)  # .env wins over any stale variable already in the OS environment
sys.path.append(str(Path(__file__).parent.parent))  # so `database` is importable

from database.db import connect  # noqa: E402
from riot import RiotError, fetch_icon, fetch_player, icon_url, lookup_icon, resolve_account  # noqa: E402
from teams import assign_lanes, rank_name, rank_value, team_average  # noqa: E402

bot = discord.Bot(debug_guilds=[int(os.environ["GUILD_ID"])])
db = connect()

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
        drop_registration(uid)
        row = None
    return dict(row) if row else None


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
        print(f"[roles] there's no role matching VERIFIED_ROLE={VERIFIED_ROLE!r} in this server: nothing was assigned", flush=True)
    status = "no-role" if give is None else "already"
    try:
        if give is not None and give not in member.roles:
            await member.add_roles(give, reason="Riot account verified")
            status = "granted"
        if take is not None and take in member.roles:
            await member.remove_roles(take, reason="Riot account verified")
    except (discord.Forbidden, discord.HTTPException) as e:
        print(f"[roles] couldn't update roles for {member.display_name} ({e}). The bot needs Manage Roles, and its own role must be above "
              f"{give.name if give else VERIFIED_ROLE!r} and {take.name if take else UNVERIFIED_ROLE!r} in the role list.", flush=True)
        return "failed"
    return status


def check_roles(guild):
    """Startup diagnostics: roles are the one thing that fails quietly, so say up front whether the bot can actually assign them."""
    me = guild.me
    for label, spec, required in (("Verified", VERIFIED_ROLE, True), ("Unverified", UNVERIFIED_ROLE, False)):
        role = find_role(guild, spec)
        if role is None:
            print(f"[roles] {label} role {spec!r}: not found" + (" (create it, or set VERIFIED_ROLE in .env)" if required else " (optional)"), flush=True)
        elif not (me.guild_permissions.manage_roles and me.top_role > role):
            print(f"[roles] {label} role {role.name!r}: found, but the bot can't assign it. Give the bot Manage Roles and move its role above this one.", flush=True)
        else:
            print(f"[roles] {label} role {role.name!r}: found, the bot can assign it", flush=True)


def challenge_embed(title, intro, icon_id, command, current_icon=None):
    embed = discord.Embed(title=title, color=0x4F7DF3, description=(
        f"{intro}\n\n**Set your League profile icon to the one shown below**, then run `{command}` again within {CHALLENGE_MINUTES} minutes.\n"
        "1. Open the League client and click your profile icon.\n"
        "2. Choose *Change icon* and pick this one.\n"
        "3. Come back and run the command again. You can switch your icon back afterwards.\n"
        "-# Riot's servers can take a minute to show the change. If it doesn't match, wait a moment and try again."))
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
    db.execute("DELETE FROM pending_registrations WHERE expires_at < ?", (time.time(),))   # tidy up challenges nobody finished
    db.commit()
    guild = bot.get_guild(int(os.environ["GUILD_ID"]))
    if guild:
        check_roles(guild)
    if backfilled:  # on_ready can fire again after a reconnect
        return
    backfilled = True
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


def short(n):
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}k" if n >= 1e3 else str(n)


def record(w, l):
    return f"{w}W {l}L" if w + l else "No games"


def build_embed(p):
    icon_url = p.get("icon_url")
    role = p["main_role"]
    tier = p["tier"] if p["tier"] not in ("GRANDMASTER", "CHALLENGER") else "MASTER+"  # bar color follows solo rank
    embed = discord.Embed(
        title=f"{p['game_name']}#{p['tag_line']}",
        description=f"Level {p['summoner_level']}",
        color=TIER_COLORS.get("MASTER+" if tier == "MASTER" else tier, 0x94A3B8),
    )
    if icon_url:
        embed.set_thumbnail(url=icon_url)

    embed.add_field(name="Solo/Duo", value=f"**{rank_text(p['tier'], p['division'], p['lp'])}**\n"
                    f"{record(p['wins'], p['losses'])}")
    embed.add_field(name="Flex", value=f"**{rank_text(p['flex_tier'], p['flex_division'], p['flex_lp'])}**\n"
                    f"{record(p['flex_wins'], p['flex_losses'])}")
    second = p.get("secondary_role")
    embed.add_field(name="Roles", value=f"**{ROLES.get(role, '–')}**" + (f" · {ROLES[second]}" if second else ""))

    games = p["wins"] + p["losses"]
    if games:
        embed.add_field(name="Overall win rate · ranked solo", inline=False,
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

    champs = json.loads(p["top_champions"])
    if champs:
        embed.add_field(name="Top champions", inline=False, value="\n".join(
            f"{i}. **{c['name']}** · Lv {c['level']} · {short(c['points'])} pts" for i, c in enumerate(champs, 1)))
    footer = f"Mastery score {p['mastery_score'] or 0:,}"
    if p["recent_games"]:
        footer += f" · KDA, CS, vision, role: last {p['recent_games']} ranked games"
    footer += " · Verified" if p.get("verified") else " · Not verified"
    embed.set_footer(text=footer)
    return embed


@bot.slash_command(description="Link your Riot account (you'll prove it's yours with a profile icon)")
async def register(ctx: discord.ApplicationContext, riot_id: discord.Option(str, "Name#TAG")):
    await ctx.defer(ephemeral=True)  # privacy is fixed at defer time: nothing public until the account is verified
    try:
        acct = await resolve_account(riot_id)
    except RiotError as e:
        return await ctx.respond(str(e))
    except Exception:
        traceback.print_exc()
        return await ctx.respond("Something went wrong talking to Riot. Try again in a minute.")
    owner = db.execute("SELECT discord_id FROM players WHERE puuid = ?", (acct["puuid"],)).fetchone()
    if owner:
        return await ctx.respond("You're already registered with this account. Use `/update` to refresh your stats."
                                 if owner["discord_id"] == ctx.author.id else "That Riot account is already registered by another Discord user.")
    reg = active_registration(ctx.author.id)
    if reg and reg["puuid"] == acct["puuid"]:             # running /register again for the same account: they may have set the icon by now
        if acct["icon_id"] == reg["icon"]:
            return await advance(ctx, reg, acct["icon_id"])
        mins = int((time.time() - reg["started_at"]) / 60)    # say plainly that this is the same, earlier challenge
        return await ctx.respond(embed=challenge_embed(
            "Verify your Riot account",
            f"You already started registering **{acct['game_name']}#{acct['tag_line']}** ({mins} min ago), and your profile icon isn't the challenge icon yet:",
            reg["icon"], "/verify", current_icon=acct["icon_id"]))
    reg = start_registration(ctx.author.id, acct)         # a new account (or a different one than before): fresh challenge
    print(f"[register] {acct['game_name']}#{acct['tag_line']}: challenge icon {reg['icon']} (account currently wears {acct['icon_id']})", flush=True)
    await ctx.respond(embed=challenge_embed(
        "Verify your Riot account", f"Found **{acct['game_name']}#{acct['tag_line']}**. Before it's registered, prove it's yours:", reg["icon"], "/verify"))


@bot.slash_command(description="Refresh your stats from Riot")
async def update(ctx: discord.ApplicationContext):
    await ctx.defer(ephemeral=True)
    row = db.execute("SELECT puuid FROM players WHERE discord_id = ?", (ctx.author.id,)).fetchone()
    if not row:
        return await ctx.respond("You're not registered yet. Use `/register Name#TAG` first.")
    await save_and_post(ctx, puuid=row["puuid"])  # by puuid, so it still works after a Riot ID rename


async def riot_id_suggestions(ctx: discord.AutocompleteContext):
    rows = db.execute(
        "SELECT game_name || '#' || tag_line AS rid FROM players "
        "WHERE game_name || '#' || tag_line LIKE ? ORDER BY game_name LIMIT 25", (f"%{ctx.value}%",))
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
            "SELECT * FROM players WHERE lower(game_name) = lower(?) AND (? = '' OR lower(tag_line) = lower(?))",
            (name, tag, tag)).fetchall()
        if not rows:
            return await ctx.respond(f"**{riot_id}** isn't registered.", ephemeral=True)
        if len(rows) > 1:
            return await ctx.respond(f"Several players are named **{name}**. Include the tag, like `{name}#TAG`.",
                                     ephemeral=True)
        return await ctx.respond(embed=build_embed(dict(rows[0])))

    target = user or ctx.author
    row = db.execute("SELECT * FROM players WHERE discord_id = ?", (target.id,)).fetchone()
    if not row:
        msg = ("You're not registered yet. Use `/register Name#TAG`." if target == ctx.author
               else f"**{target.display_name}** isn't registered.")
        return await ctx.respond(msg, ephemeral=True)
    await ctx.respond(embed=build_embed(dict(row)))


async def save_and_post(ctx, riot_id=None, puuid=None, verified=False):
    """The full stats pull: save the player and post their card. Returns True if it worked."""
    try:
        p = await fetch_player(riot_id, puuid)
        p.pop("profile_icon_id")                                  # not a column
        now = datetime.now(timezone.utc).isoformat()
        if verified:                                              # (/update leaves the verified flag alone)
            p["verified"], p["verified_at"] = 1, now
        p["discord_id"] = ctx.author.id
        p["rank_updated"] = now
        cols = ", ".join(p)
        updates = ", ".join(f"{c} = excluded.{c}" for c in p if c != "discord_id")  # keeps created_at
        db.execute(
            f"INSERT INTO players ({cols}) VALUES ({', '.join('?' * len(p))}) "
            f"ON CONFLICT(discord_id) DO UPDATE SET {updates}",
            list(p.values()),
        )
        db.commit()
        p["verified"] = db.execute("SELECT verified FROM players WHERE discord_id = ?", (ctx.author.id,)).fetchone()[0]   # for the card
    except RiotError as e:
        await ctx.respond(str(e))
        return False
    except sqlite3.IntegrityError:
        await ctx.respond("That Riot account is already registered by another Discord user.")
        return False
    except Exception:  # network error, unexpected Riot payload, etc: log it, never leave the user hanging
        traceback.print_exc()
        await ctx.respond("Something went wrong talking to Riot. Try again in a minute.")
        return False

    await ctx.delete()  # drop the private "thinking" placeholder, then post the card publicly
    await ctx.followup.send(embed=build_embed(p))
    return True


async def advance(ctx, reg, icon_now):
    """A registration is waiting on its icon challenge: finish it if the icon matches, otherwise remind them."""
    print(f"[verify] {reg['game_name']}#{reg['tag_line']}: Riot reports icon {icon_now}, the challenge icon is {reg['icon']} -> "
          f"{'match' if icon_now == reg['icon'] else 'no match'}", flush=True)
    if icon_now != reg["icon"]:
        return await ctx.respond(embed=challenge_embed(
            "Not yet", f"Your profile icon isn't the challenge icon yet for **{reg['game_name']}#{reg['tag_line']}**.", reg["icon"], "/verify", current_icon=icon_now))
    if await save_and_post(ctx, puuid=reg["puuid"], verified=True):    # proven: now pull the full stats, save, and show the profile
        drop_registration(ctx.author.id)
        if await grant_roles(ctx) == "failed":                         # the card is already up; only mention it, privately
            await ctx.followup.send(ephemeral=True, content="You're verified, but I couldn't give you the Verified role. "
                                    "Please tell a server admin: the bot needs the Manage Roles permission, with its role above the Verified role.")


@bot.slash_command(description="Finish registering: check that your profile icon matches the challenge")
async def verify(ctx: discord.ApplicationContext):
    await ctx.defer(ephemeral=True)
    reg = active_registration(ctx.author.id)
    if not reg:
        row = db.execute("SELECT puuid, game_name, tag_line, verified FROM players WHERE discord_id = ?", (ctx.author.id,)).fetchone()
        if not row:
            print("[verify] nothing pending for this user (never started, or it expired)", flush=True)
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
            "Verify your Riot account", f"Let's confirm **{row['game_name']}#{row['tag_line']}** is really yours.", reg["icon"], "/verify"))
    try:
        _, icon_now = await lookup_icon(reg["puuid"])
    except RiotError as e:
        return await ctx.respond(str(e))
    except Exception:
        traceback.print_exc()
        return await ctx.respond("Something went wrong talking to Riot. Try again in a minute.")
    await advance(ctx, reg, icon_now)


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


def team_embed(name, lanes, captain_id, creator, pool):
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
                        value=f"**{p['game_name']}#{p['tag_line']}**{' (captain)' if p['discord_id'] == captain_id else ''}\n"
                              f"{rank_text(p['tier'], p['division'], p['lp'])}{note}")
    captain = next(p for p in members if p["discord_id"] == captain_id)
    if captain["icon_url"]:
        embed.set_thumbnail(url=captain["icon_url"])
    embed.set_footer(text=f"Created by {creator.display_name}")
    return embed


def player_option(n):
    return discord.Option(str, f"Player {n} (Name#TAG)", autocomplete=riot_id_suggestions)


@team.command(name="create", description="Create a team of 5 registered players")
async def team_create(ctx: discord.ApplicationContext, name: discord.Option(str, "Team name"),
                      player1: player_option(1), player2: player_option(2), player3: player_option(3),
                      player4: player_option(4), player5: player_option(5)):
    await ctx.defer(ephemeral=True)          # private until it has worked, so every error below stays private
    name = " ".join(name.split())
    if not 2 <= len(name) <= 32:
        return await ctx.respond("Team names must be 2 to 32 characters.")

    members, missing, unclear = [], [], []
    for rid in (player1, player2, player3, player4, player5):
        rows = find_players(rid)
        if not rows:
            missing.append(rid.strip())
        elif len(rows) > 1:
            unclear.append(rid.strip())
        else:
            members.append(dict(rows[0]))
    if missing:
        return await ctx.respond(f"These players aren't registered yet: {', '.join(f'**{m}**' for m in missing)}.\n"
                                 "They need to run `/register Name#TAG` first, then try again.")
    if unclear:
        return await ctx.respond(f"Several players match {', '.join(f'**{u}**' for u in unclear)}. Include the `#TAG`.")
    ids = [m["discord_id"] for m in members]
    if len(set(ids)) < 5:
        return await ctx.respond("A player is listed more than once. A team needs 5 different players.")

    can_manage = getattr(getattr(ctx.author, "guild_permissions", None), "manage_guild", False)
    if ctx.author.id not in ids and not can_manage:
        return await ctx.respond("You can only create a team that you're on. (Server managers can create teams for anyone.)")
    taken = db.execute(
        f"SELECT p.game_name, p.tag_line, t.name AS team FROM team_members m JOIN players p ON p.discord_id = m.discord_id "
        f"JOIN teams t ON t.id = m.team_id WHERE m.discord_id IN ({', '.join('?' * len(ids))})", ids).fetchall()
    if taken:
        return await ctx.respond("\n".join(f"**{r['game_name']}#{r['tag_line']}** is already on **{r['team']}**." for r in taken))
    if db.execute("SELECT 1 FROM teams WHERE name = ? COLLATE NOCASE", (name,)).fetchone():
        return await ctx.respond(f"A team called **{name}** already exists. Pick another name.")

    lanes = assign_lanes(members)
    # the captain is whoever ran the command if they're on the team, otherwise the highest-ranked player
    captain = ctx.author.id if ctx.author.id in ids else max(
        members, key=lambda m: -1 if rank_value(m) is None else rank_value(m))["discord_id"]
    try:
        with db:                              # one transaction: the team and all five members, or nothing
            tid = db.execute("INSERT INTO teams (name) VALUES (?)", (name,)).lastrowid
            db.executemany("INSERT INTO team_members (team_id, discord_id, slot, is_captain) VALUES (?, ?, ?, ?)",
                           [(tid, p["discord_id"], lane, int(p["discord_id"] == captain)) for lane, p in lanes])
    except sqlite3.IntegrityError:
        return await ctx.respond("Couldn't create the team: one of the players joined another team a moment ago. Try again.")

    await ctx.delete()                        # drop the private placeholder, then announce it publicly
    await ctx.followup.send(embed=team_embed(name, lanes, captain, ctx.author, pool_average()))


bot.run(os.environ["DISCORD_TOKEN"])
