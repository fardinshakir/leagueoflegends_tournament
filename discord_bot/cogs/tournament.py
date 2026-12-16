"""Running the tournament: /tournament start, status, reset and /match start, report, result, plus the loop that spots finished games."""
import re
import traceback
from datetime import datetime

import discord
from discord.ext import commands, tasks

import bracketing as B
import riot
from cogs.team import find_team, pool_average, team_names
from core import STAFF_ROLE, bot, db, is_staff, log, loop_failed, report
from matchdata import to_game
from riot import RiotError
from sync import champion_names
from teams import LANES, team_average

POLL_SECONDS = 60
LOBBY = ("Custom game: **Summoner's Rift**, 5v5, **Tournament Draft** (or Draft Pick), spectators **all**. "
         "The blue side's captain creates the lobby and invites the other nine.")


# ---- who is on a team, and matches as the commands refer to them ----
def roster(team_id):
    """[{puuid, platform, discord_id, slot, name}] for one team."""
    return [dict(r) for r in db.execute(
        "SELECT p.puuid, p.platform, p.discord_id, m.slot, p.game_name || '#' || p.tag_line AS name FROM team_members m "
        "JOIN players p ON p.discord_id = m.discord_id WHERE m.team_id = ? ORDER BY m.slot", (team_id,))]


def match_choices(ctx: discord.AutocompleteContext):
    typed = (ctx.value or "").lower()
    rows = db.execute("SELECT * FROM matches WHERE status != 'done' AND team_a IS NOT NULL AND team_b IS NOT NULL ORDER BY stage, round, slot").fetchall()
    return [label for label in (f"#{m['id']} · {B.match_label(db, m)}"[:100] for m in rows) if typed in label.lower()][:25]


MATCH = discord.Option(str, "Match", autocomplete=match_choices)


def find_match(text):
    found = re.match(r"\s*#?(\d+)", text or "")
    return db.execute("SELECT * FROM matches WHERE id = ?", (int(found.group(1)),)).fetchone() if found else None


async def can_run_match(ctx, m):
    """Staff, or the captain of either team."""
    return ctx.author.id in {r["captain_id"] for r in db.execute("SELECT captain_id FROM teams WHERE id IN (?, ?)", (m["team_a"], m["team_b"]))} \
        or await is_staff(ctx)


def match_lines(rows):
    n = B.names(db)
    out = []
    for m in rows:
        a, b = n.get(m["team_a"], "TBD"), n.get(m["team_b"], "TBD") if m["team_b"] or m["stage"] == "knockout" else "bye"
        score = B.series_score(db, m["id"]) if m["team_a"] and m["team_b"] else (0, 0)
        mark = {"live": "🔴 ", "done": "✅ "}.get(m["status"], "")
        out.append(f"{mark}`#{m['id']}` {a} vs {b}" + (f" · {score[0]}–{score[1]}" if sum(score) else "") + f" · Bo{m['best_of']}")
    return "\n".join(out) or "None"


def current_matches():
    """The matches of the stage in progress: the latest Swiss round, or the whole knockout."""
    ko = db.execute("SELECT * FROM matches WHERE stage = 'knockout' ORDER BY round, slot").fetchall()
    if ko:
        return "Knockout", ko
    last = db.execute("SELECT MAX(round) FROM matches WHERE stage = 'swiss'").fetchone()[0]
    return (f"Swiss round {last}", db.execute("SELECT * FROM matches WHERE stage = 'swiss' AND round = ? ORDER BY slot", (last,)).fetchall()) if last else ("", [])


async def announce(channel_id, text=None, embed=None):
    channel = bot.get_channel(channel_id) if channel_id else None
    if channel is None:
        return log(f"[tournament] nowhere to announce: {text or embed.title}")
    try:
        await channel.send(text, embed=embed)
    except discord.HTTPException as e:
        log(f"[tournament] couldn't announce ({e})")


# ---- turning a finished Riot game into a result ----
def assign(match, ra, rb):
    """Which team was on blue: True/False, or None if this game wasn't played by these two teams (4 of 5 players per side must match)."""
    blue = {p["puuid"] for p in match["info"]["participants"] if p["teamId"] == 100}
    red = {p["puuid"] for p in match["info"]["participants"] if p["teamId"] == 200}
    a, b = {r["puuid"] for r in ra}, {r["puuid"] for r in rb}
    as_is, swapped = (len(blue & a), len(red & b)), (len(blue & b), len(red & a))
    if min(as_is) >= 4 and sum(as_is) >= sum(swapped):
        return True
    if min(swapped) >= 4:
        return False
    return None


def import_game(m, match, timeline, names, check_time=True):
    """Save a Riot game as the next game of match row m. Returns bracketing.record_game's result; raises ValueError with a reason."""
    ra, rb = roster(m["team_a"]), roster(m["team_b"])
    a_is_blue = assign(match, ra, rb)
    if a_is_blue is None:
        raise ValueError("That game wasn't played by these two teams (at least 4 players per side must be on the rosters).")
    if check_time and m["started_at"] and match["info"].get("gameCreation", 0) < datetime.fromisoformat(m["started_at"]).timestamp() * 1000 - 300_000:
        raise ValueError("That game was played before this match started.")
    ids = {r["puuid"]: str(r["discord_id"]) for r in ra + rb}
    lanes = {r["puuid"]: r["slot"] for r in ra + rb if r["slot"]}
    data, winner_side, seconds = to_game(match, timeline, names, champion_names(), ids, lanes, a_is_blue)
    data["match_id"] = match["metadata"]["matchId"]
    return B.record_game(db, m["id"], match["metadata"]["matchId"], data, m["team_a"] if winner_side == "a" else m["team_b"], seconds)


def result_embed(m, result, game_id):
    n = B.names(db)
    a, b = result["score"]
    row = db.execute("SELECT winner FROM games WHERE riot_match_id = ?", (game_id,)).fetchone()
    embed = discord.Embed(title=f"{n[row['winner']]} win game {a + b}", color=0x4F7DF3,
                          description=f"**{n[m['team_a']]}** {a} – {b} **{n[m['team_b']]}**" + (" · series over" if result["done"] else ""))
    if result["messages"]:
        embed.add_field(name="What's next", value="\n".join(result["messages"])[:1024], inline=False)
    elif not result["done"]:
        embed.add_field(name="What's next", value="The series continues. Start the next game when you're ready.", inline=False)
    embed.set_footer(text=f"{B.match_label(db, m)} · Riot game {game_id}")
    return embed


tried = set()                                   # (match id, Riot game id) pairs already looked at and found not to belong


async def check_live():
    """Look for finished games of every live match: the newest games of one player per team, unseen and not yet saved."""
    riot.PRIORITY.set(1)
    for m in db.execute("SELECT * FROM matches WHERE status = 'live' AND team_a IS NOT NULL AND team_b IS NOT NULL").fetchall():
        probes = [r[0] for r in (roster(m["team_a"]), roster(m["team_b"])) if r]
        try:
            recent = [i for p in probes for i in await riot.recent_ids(p["puuid"], p["platform"] or "na1", 5)]
        except RiotError as e:                                                   # one match's lookup failing mustn't stop the others
            log(f"[tournament] can't look up match #{m['id']}: {e}")
            continue
        for gid in dict.fromkeys(recent):
            if (m["id"], gid) in tried or db.execute("SELECT 1 FROM games WHERE riot_match_id = ?", (gid,)).fetchone():
                continue
            tried.add((m["id"], gid))
            try:
                match, timeline, names = await riot.fetch_game(gid)
                result = import_game(m, match, timeline, names)
            except ValueError:
                continue                                                        # some other game: not this match's
            except RiotError as e:
                tried.discard((m["id"], gid))                                    # try again next time (Riot may not have the timeline yet)
                log(f"[tournament] {gid}: {e}")
                continue
            log(f"[tournament] saved {gid} as a game of match #{m['id']}")
            await announce(m["channel_id"], embed=result_embed(m, result, gid))
            for text in result["messages"]:
                log(f"[tournament] {text}")
            break                                                                # one new game per match per pass


@tasks.loop(seconds=POLL_SECONDS)
async def poll():
    try:
        await check_live()
    except Exception as e:                                                       # expired key, Riot down...: try again next minute
        report(f"[tournament] game check failed ({e})\n{traceback.format_exc()}")


poll.error(loop_failed)


# ---- seeding ----
def seeded_teams():
    """(team ids strongest first by average rank, list of problems that stop the tournament from starting)."""
    pool, ranked, problems = pool_average(), [], []
    for t in db.execute("SELECT id, name FROM teams ORDER BY name COLLATE NOCASE").fetchall():
        members = [dict(r) for r in db.execute(
            "SELECT p.*, m.slot FROM team_members m JOIN players p ON p.discord_id = m.discord_id WHERE m.team_id = ?", (t["id"],))]
        if sorted(m["slot"] or "" for m in members) != sorted(LANES):
            problems.append(f"**{t['name']}** doesn't have exactly one player in each lane")
        elif any(m["summoner_level"] is None for m in members):
            problems.append(f"**{t['name']}** has players whose stats are still loading")
        else:
            ranked.append((-(team_average(members, pool) or 0), t["name"].lower(), t["id"]))
    return [t[2] for t in sorted(ranked)], problems


class Tournament(commands.Cog):
    tournament = discord.SlashCommandGroup("tournament", "Run the tournament")
    match = discord.SlashCommandGroup("match", "Start matches and record results")

    @commands.Cog.listener()
    async def on_ready(self):
        if not poll.is_running():
            poll.start()

    @tournament.command(name="start", description="Seed the teams and create Swiss round 1 (Staff)")
    async def tournament_start(self, ctx: discord.ApplicationContext):
        await ctx.defer(ephemeral=True)
        if not await is_staff(ctx):
            return await ctx.respond(f"Only {STAFF_ROLE} or server managers can start the tournament.")
        if B.started(db):
            return await ctx.respond("The tournament has already started. `/tournament reset` clears it.")
        order, problems = seeded_teams()
        if problems:
            return await ctx.respond("Every team needs five players, one per lane, with stats loaded:\n" + "\n".join(problems))
        try:
            B.start(db, order)
        except ValueError as e:
            return await ctx.respond(f"{e} There are {len(order)}.")
        n, (label, rows) = B.names(db), current_matches()
        embed = discord.Embed(title="The tournament has started", color=0x4F7DF3,
                              description="Seeds are by average team rank. Win 3 matches to reach the playoffs, lose 3 and you're out; "
                                          "matches that decide a spot are best of 3." if len(order) >= 12 else
                                          "Seeds are by average team rank. Win 2 matches to reach the playoffs, lose 2 and you're out.")
        embed.add_field(name="Seeds", value="\n".join(f"{i}. {n[t]}" for i, t in enumerate(order, 1))[:1024], inline=False)
        embed.add_field(name=label, value=match_lines(rows)[:1024], inline=False)
        embed.set_footer(text="Captains or Staff: /match start to open a match")
        log(f"[tournament] started by {ctx.author.display_name}: {len(order)} teams")
        await ctx.channel.send(embed=embed)
        await ctx.respond("Started.")

    @tournament.command(name="status", description="Standings and the matches in play")
    async def tournament_status(self, ctx: discord.ApplicationContext):
        if not B.started(db):
            return await ctx.respond("The tournament hasn't started yet.", ephemeral=True)
        label, rows = current_matches()
        standings = B.standings(db)
        mark = {"through": "✅", "out": "❌", "playing": "▫️"}
        embed = discord.Embed(title="Tournament status", color=0x4F7DF3)
        embed.add_field(name="Swiss standings", inline=False, value="\n".join(
            f"{mark[s['status']]} {s['name']} · {s['w']}–{s['l']}" for s in standings)[:1024])
        embed.add_field(name=label, value=match_lines(rows)[:1024], inline=False)
        await ctx.respond(embed=embed)

    @tournament.command(name="reset", description="Delete every match and game and seed again (Staff)")
    async def tournament_reset(self, ctx: discord.ApplicationContext, confirm: discord.Option(bool, "Yes, delete all matches and results")):
        await ctx.defer(ephemeral=True)
        if not await is_staff(ctx):
            return await ctx.respond(f"Only {STAFF_ROLE} or server managers can reset the tournament.")
        if not confirm:
            return await ctx.respond("Nothing was deleted. Run it again with `confirm` set to True.")
        B.reset(db)
        tried.clear()
        log(f"[tournament] reset by {ctx.author.display_name}")
        await ctx.respond("Every match and game was deleted. Teams are unchanged; `/tournament start` seeds again.")

    @match.command(name="start", description="Open a match: it goes live and the lobby details are posted (captain or Staff)")
    async def match_start(self, ctx: discord.ApplicationContext, match: MATCH):
        await ctx.defer(ephemeral=True)
        m = find_match(match)
        if not m or m["team_a"] is None or m["team_b"] is None:
            return await ctx.respond("Pick a match from the list. Both teams have to be known.")
        if not await can_run_match(ctx, m):
            return await ctx.respond(f"Only a captain of these teams or {STAFF_ROLE} can start this match.")
        if m["status"] == "done":
            return await ctx.respond("That match is finished.")
        n = B.names(db)
        won = {r["winner"]: r["c"] for r in db.execute("SELECT winner, COUNT(*) c FROM games WHERE match_id = ? GROUP BY winner", (m["id"],))}
        game_no = sum(won.values()) + 1
        last = db.execute("SELECT winner FROM games WHERE match_id = ? ORDER BY game_no DESC LIMIT 1", (m["id"],)).fetchone()
        picker = m["team_b"] if not last else (m["team_a"] if last["winner"] == m["team_b"] else m["team_b"])       # the lower seed, then whoever just lost
        with db:
            db.execute("UPDATE matches SET status = 'live', started_at = ?, channel_id = ? WHERE id = ?", (B.now(), ctx.channel_id, m["id"]))
        embed = discord.Embed(title=f"Game {game_no}: {n[m['team_a']]} vs {n[m['team_b']]}", color=0xE5484D, description=LOBBY)
        for t in (m["team_a"], m["team_b"]):
            embed.add_field(name=n[t], value="\n".join(f"{r['slot'].title()}: {r['name']}" for r in roster(t))[:1024])
        embed.add_field(name="Sides", inline=False, value=f"**{n[picker]}** choose their side" + (" (the lower seed does in game 1)." if not last else " (the last loser chooses)."))
        embed.set_footer(text=f"{B.round_label(m['stage'], m['round'], B.knockout_rounds(db))} · best of {m['best_of']} · the bot saves the game when it ends")
        log(f"[match start] #{m['id']} game {game_no} by {ctx.author.display_name}")
        await ctx.channel.send(embed=embed)
        await ctx.respond("The match is live.")

    @match.command(name="report", description="Save a finished game by its Riot match id (captain or Staff)")
    async def match_report(self, ctx: discord.ApplicationContext, match: MATCH, game_id: discord.Option(str, "Riot match id, like NA1_5012345678")):
        await ctx.defer(ephemeral=True)
        m = find_match(match)
        if not m or m["team_a"] is None or m["team_b"] is None:
            return await ctx.respond("Pick a match from the list.")
        if not await can_run_match(ctx, m):
            return await ctx.respond(f"Only a captain of these teams or {STAFF_ROLE} can report this match.")
        if m["status"] == "done":
            return await ctx.respond("That match is finished.")
        game_id = game_id.strip()
        if db.execute("SELECT 1 FROM games WHERE riot_match_id = ?", (game_id,)).fetchone():
            return await ctx.respond("That game has already been saved.")
        try:
            game, timeline, names = await riot.fetch_game(game_id)
            result = import_game(m, game, timeline, names, check_time=False)
        except (RiotError, ValueError) as e:
            return await ctx.respond(str(e))
        log(f"[match report] {game_id} for #{m['id']} by {ctx.author.display_name}")
        await announce(m["channel_id"] or ctx.channel_id, embed=result_embed(m, result, game_id))
        await ctx.respond("Saved.")

    @match.command(name="result", description="Set a series winner directly, without games (Staff)")
    async def match_result(self, ctx: discord.ApplicationContext, match: MATCH,
                           winner: discord.Option(str, "The winning team", autocomplete=team_names)):
        await ctx.defer(ephemeral=True)
        if not await is_staff(ctx):
            return await ctx.respond(f"Only {STAFF_ROLE} or server managers can set a result.")
        m, team = find_match(match), find_team(winner)
        if not m or m["team_a"] is None or m["team_b"] is None or m["status"] == "done":
            return await ctx.respond("Pick an open match from the list.")
        if not team or team["id"] not in (m["team_a"], m["team_b"]):
            return await ctx.respond("The winner has to be one of the two teams in that match.")
        messages = B.finish_match(db, m, team["id"])
        log(f"[match result] #{m['id']} -> {team['name']} by {ctx.author.display_name}")
        await announce(m["channel_id"] or ctx.channel_id, "\n".join(messages))
        await ctx.respond("Saved.")


def setup(bot):
    bot.add_cog(Tournament())
