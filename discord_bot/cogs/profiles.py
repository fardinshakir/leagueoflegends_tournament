"""Player profiles: the card, /info and /update, and the background work that fills stats in."""
import asyncio
import json
import os
import sqlite3
import traceback
from collections import Counter
from datetime import datetime, timezone

import discord
from discord.ext import commands, tasks

import riot
from core import bot, db, log, loop_failed, post_public, report
from riot import RiotError, fetch_icon, fetch_player
from sync import Syncer, champion_names, set_top_champions, store_rows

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


refresh_loop.error(loop_failed)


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


async def riot_id_suggestions(ctx: discord.AutocompleteContext):
    rows = db.execute(
        "SELECT game_name || '#' || tag_line AS rid FROM players "
        "WHERE verified = 1 AND game_name || '#' || tag_line LIKE ? ORDER BY game_name LIMIT 25", (f"%{ctx.value}%",))
    return [r["rid"] for r in rows]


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



started = False
backfilled = False


class Profiles(commands.Cog):
    @commands.Cog.listener()
    async def on_ready(self):
        global started, backfilled
        if not refresh_loop.is_running():
            refresh_loop.start()
        if not started:
            started = True
            syncer.enqueue_unfinished()                    # anyone whose history wasn't fully analysed before the last restart
            asyncio.create_task(syncer.run())
            asyncio.create_task(profile_worker())
            for r in db.execute("SELECT discord_id, puuid FROM players WHERE verified = 1 AND summoner_level IS NULL AND puuid NOT LIKE 'dummy-%'").fetchall():
                profile_queue.put_nowait((r["discord_id"], r["puuid"], None))      # verified, but the bot stopped before pulling stats
        if backfilled:  # on_ready can fire again after a reconnect
            return
        backfilled = True
        for r in db.execute("SELECT puuid FROM players WHERE verified = 1").fetchall():
            set_top_champions(db, r["puuid"])              # no Riot calls: rebuilt from the games already stored
        # Rows saved before icon_url/platform existed: fill them in so /info and the web page show the icon.
        for r in db.execute("SELECT puuid FROM players WHERE (icon_url IS NULL OR platform IS NULL) AND puuid NOT LIKE 'dummy-%'").fetchall():
            try:
                platform, icon = await fetch_icon(r["puuid"])
                db.execute("UPDATE players SET platform = ?, icon_url = COALESCE(?, icon_url) WHERE puuid = ?",
                           (platform, icon, r["puuid"]))
                db.commit()
                print(f"Backfilled icon/server for {r['puuid'][:8]}…")
            except Exception as e:  # e.g. expired API key: leave the row, /update still fixes it
                print(f"Backfill skipped: {e}")

    @discord.slash_command(description="Show a player's profile (yours by default)")
    async def info(self, ctx: discord.ApplicationContext,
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

    @discord.slash_command(description="Refresh your stats from Riot")
    async def update(self, ctx: discord.ApplicationContext):
        await ctx.defer(ephemeral=True)
        row = db.execute("SELECT puuid, verified FROM players WHERE discord_id = ?", (ctx.author.id,)).fetchone()
        if not row:
            return await ctx.respond("You're not registered yet. Use `/register Name#TAG` first.")
        if not row["verified"]:
            return await ctx.respond("Your account isn't verified yet. Run `/verify` first.")
        await save_and_post(ctx, puuid=row["puuid"])  # by puuid, so it still works after a Riot ID rename


def setup(bot):
    bot.add_cog(Profiles())
