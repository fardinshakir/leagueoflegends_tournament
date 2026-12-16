"""Teams: /team create, info, rename, add, kick, leave, captain and remove."""
import sqlite3

import discord
from discord.ext import commands

from cogs.profiles import ROLES, TIER_COLORS, rank_text
from bracketing import started
from core import STAFF_ROLE, db, is_staff, log, post_public
from roles import CAPTAIN_ROLE, find_role, move_captain_role
from teams import LANES, rank_name, rank_value, team_average


async def can_run_team(ctx, row):
    """The team's captain or staff."""
    return ctx.author.id == row["captain_id"] or await is_staff(ctx)


def in_bracket(tid):
    return db.execute("SELECT 1 FROM matches WHERE team_a = ? OR team_b = ? OR winner = ?", (tid, tid, tid)).fetchone() is not None


async def roster_denied(ctx, row):
    """Why this user may not change the team's roster, or None. Captains can until the team is in the bracket; staff always can."""
    if await is_staff(ctx):
        return None
    if ctx.author.id != row["captain_id"]:
        return f"Only the captain of **{row['name']}** or {STAFF_ROLE} can do that."
    if in_bracket(row["id"]):
        return f"**{row['name']}** is in the bracket, so only {STAFF_ROLE} can change its roster."


async def remove_member(guild, row, uid):
    """Take uid off the team. None if they weren't on it, else "deleted" (it was left empty and isn't in the bracket) or "removed".
    A captain who goes loses the captaincy and the Captain role."""
    with db:
        gone = db.execute("DELETE FROM team_members WHERE team_id = ? AND discord_id = ?", (row["id"], uid)).rowcount
        if gone and uid == row["captain_id"]:
            db.execute("UPDATE teams SET captain_id = NULL WHERE id = ?", (row["id"],))
    if not gone:
        return None
    if uid == row["captain_id"]:
        await move_captain_role(guild, uid, None)
    if not db.execute("SELECT 1 FROM team_members WHERE team_id = ?", (row["id"],)).fetchone() and not in_bracket(row["id"]):
        with db:
            db.execute("DELETE FROM teams WHERE id = ?", (row["id"],))
        return "deleted"
    return "removed"


def name_problem(name):
    """Why a (whitespace-normalised) team name isn't allowed, or None."""
    if not 2 <= len(name) <= 32:
        return "Team names must be 2 to 32 characters."
    if len(name.split()) > 2:
        return "Team names can be at most 2 words."


def find_team(name):
    return db.execute("SELECT id, name, captain_id FROM teams WHERE name = ? COLLATE NOCASE", (" ".join(name.split()),)).fetchone()


def pool_average():
    """Average rank value of every registered, ranked player: what an unranked teammate counts as."""
    vals = [rank_value(dict(r)) for r in db.execute("SELECT tier, division, lp FROM players WHERE tier IS NOT NULL")]
    return sum(vals) / len(vals) if vals else None


def team_embed(name, lanes, footer, pool, title="Team created"):
    """lanes: [(lane, player dict or None for an empty lane)]."""
    members = [p for _, p in lanes if p]
    avg, unranked = team_average(members, pool), sum(1 for p in members if not p["tier"])
    avg_name = rank_name(avg) if avg is not None else "Unranked"
    tier = avg_name.split()[0].upper()
    desc = f"Average rank **{avg_name}**"
    if unranked and avg is not None:          # (no average at all when nobody is ranked, so nothing to count them at)
        desc += f"\n-# {unranked} unranked {'player is' if unranked == 1 else 'players are'} counted at the average rank of all players"
    embed = discord.Embed(title=f"{title}: {name}", description=desc,
                          color=TIER_COLORS.get("MASTER+" if tier in ("MASTER", "GRANDMASTER", "CHALLENGER") else tier, 0x94A3B8))
    for lane, p in lanes:
        if p is None:
            embed.add_field(name=ROLES[lane], value="*Empty*")
            continue
        note = "" if lane in (p["main_role"], p["secondary_role"]) else (" · off-role" if p["main_role"] else " · no role data")
        embed.add_field(name=ROLES[lane],
                        value=f"**{p['game_name']}#{p['tag_line']}**\n"
                              f"{rank_text(p['tier'], p['division'], p['lp'])}{note}")
    embed.set_footer(text=footer)
    return embed


def player_option(role, **kw):
    return discord.Option(discord.Member, f"{role} player (a Discord user)", **kw)


async def team_names(ctx: discord.AutocompleteContext):
    typed = (ctx.value or "").lower()
    names = [r["name"] for r in db.execute("SELECT name FROM teams ORDER BY name COLLATE NOCASE")]
    return [n for n in names if typed in n.lower()][:25]


TEAM_NAME = discord.Option(str, "Team name", autocomplete=team_names)


class Team(commands.Cog):
    team = discord.SlashCommandGroup("team", "Create and manage teams")

    @team.command(name="create", description="Create a team of 5 registered players")
    async def team_create(self, ctx: discord.ApplicationContext, name: discord.Option(str, "Team name"),
                                top: player_option("Top"), jungle: player_option("Jungle"), mid: player_option("Mid"),
                                adc: player_option("Bot", name="bot"), support: player_option("Support")):
        await ctx.defer(ephemeral=True)          # private until it has worked, so every error below stays private
        if started(db) and not await is_staff(ctx):
            return await ctx.respond(f"The tournament has started, so new teams are closed. Ask {STAFF_ROLE} if something needs fixing.")
        cap = find_role(ctx.guild, CAPTAIN_ROLE)
        if CAPTAIN_ROLE and not ((cap and cap in ctx.author.roles) or await is_staff(ctx)):
            return await ctx.respond(f"Only members with the {CAPTAIN_ROLE} role can create a team. Ask staff for it.")
        name = " ".join(name.split())
        if bad := name_problem(name):
            return await ctx.respond(bad)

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

        if ctx.author.id not in ids and not await is_staff(ctx):
            return await ctx.respond("You can only create a team that you're on. (Staff can create teams for anyone.)")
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
                tid = db.execute("INSERT INTO teams (name, captain_id) VALUES (?, ?)",
                                 (name, ctx.author.id if ctx.author.id in ids else None)).lastrowid   # captain = creator, if on the team
                db.executemany("INSERT INTO team_members (team_id, discord_id, slot) VALUES (?, ?, ?)",
                               [(tid, p["discord_id"], lane) for lane, p in lanes])
        except sqlite3.IntegrityError:
            return await ctx.respond("Couldn't create the team: one of the players joined another team a moment ago. Try again.")

        foot = f"Captain: {ctx.author.display_name}" if ctx.author.id in ids else f"Created by {ctx.author.display_name}"
        if await post_public(ctx, team_embed(name, lanes, foot, pool_average())):
            await ctx.delete()                    # drop the private placeholder

    @team.command(name="remove", description="Delete a team (staff and server managers)")
    async def team_remove(self, ctx: discord.ApplicationContext,
                                name: discord.Option(str, "Team name", autocomplete=team_names)):
        await ctx.defer(ephemeral=True)
        if not await is_staff(ctx):
            return await ctx.respond(f"Only {STAFF_ROLE} or server managers can remove a team.")
        row = find_team(name)
        if not row:
            return await ctx.respond(f"There's no team called **{name}**.")
        try:
            with db:
                db.execute("DELETE FROM teams WHERE id = ?", (row["id"],))       # the roster rows go with it
        except sqlite3.IntegrityError:                                           # matches point at it
            return await ctx.respond(f"**{row['name']}** is in the bracket, so it can't be removed.")
        log(f"[team remove] {row['name']} by {ctx.author.display_name}")
        await move_captain_role(ctx.guild, row["captain_id"], None)
        await ctx.respond(f"Removed **{row['name']}**. Its players are free to join another team.")

    @team.command(name="info", description="Show a team's roster, ranks and captain")
    async def team_info(self, ctx: discord.ApplicationContext, name: TEAM_NAME):
        await ctx.defer()
        row = find_team(name)
        if not row:
            return await ctx.respond(f"There's no team called **{name}**.", ephemeral=True)
        by_lane = {r["slot"]: dict(r) for r in db.execute(
            "SELECT p.*, m.slot FROM team_members m JOIN players p ON p.discord_id = m.discord_id WHERE m.team_id = ?", (row["id"],))}
        cap = next((p for p in by_lane.values() if p["discord_id"] == row["captain_id"]), None)
        lanes = [(lane, by_lane.get(lane)) for lane in LANES]
        foot = f"Captain: {cap['game_name']}#{cap['tag_line']}" if cap else "No captain"
        await ctx.respond(embed=team_embed(row["name"], lanes, foot, pool_average(), title="Team"))


    @team.command(name="captain", description="Hand the captaincy to another player on the team (captain or staff)")
    async def team_captain(self, ctx: discord.ApplicationContext, name: TEAM_NAME, player: discord.Option(discord.Member, "The new captain")):
        await ctx.defer(ephemeral=True)
        row = find_team(name)
        if not row:
            return await ctx.respond(f"There's no team called **{name}**.")
        if not await can_run_team(ctx, row):
            return await ctx.respond(f"Only the captain of **{row['name']}** or {STAFF_ROLE} can do that.")
        if not db.execute("SELECT 1 FROM team_members WHERE team_id = ? AND discord_id = ?", (row["id"], player.id)).fetchone():
            return await ctx.respond(f"{player.mention} isn't on **{row['name']}**.")
        with db:
            db.execute("UPDATE teams SET captain_id = ? WHERE id = ?", (player.id, row["id"]))
        await move_captain_role(ctx.guild, row["captain_id"], player.id)
        log(f"[team captain] {row['name']} -> {player.display_name} by {ctx.author.display_name}")
        await ctx.respond(f"{player.mention} is now captain of **{row['name']}**.")


    @team.command(name="kick", description="Take a player off a team (captain or staff)")
    async def team_kick(self, ctx: discord.ApplicationContext, name: TEAM_NAME, player: discord.Option(discord.Member, "Player to remove")):
        await ctx.defer(ephemeral=True)
        row = find_team(name)
        if not row:
            return await ctx.respond(f"There's no team called **{name}**.")
        if denied := await roster_denied(ctx, row):
            return await ctx.respond(denied)
        status = await remove_member(ctx.guild, row, player.id)
        if status is None:
            return await ctx.respond(f"{player.mention} isn't on **{row['name']}**.")
        note = " It was left empty, so it's been deleted." if status == "deleted" else (
            " It has no captain now: use `/team captain` to pick one." if player.id == row["captain_id"] else "")
        log(f"[team kick] {player.display_name} from {row['name']} by {ctx.author.display_name}")
        await ctx.respond(f"Removed {player.mention} from **{row['name']}**.{note}")


    @team.command(name="add", description="Put a registered, verified player into an open lane (captain or staff)")
    async def team_add(self, ctx: discord.ApplicationContext, name: TEAM_NAME, player: discord.Option(discord.Member, "Player to add"),
                             lane: discord.Option(str, "Lane", choices=LANES)):
        await ctx.defer(ephemeral=True)
        row = find_team(name)
        if not row:
            return await ctx.respond(f"There's no team called **{name}**.")
        if denied := await roster_denied(ctx, row):
            return await ctx.respond(denied)
        p = db.execute("SELECT verified, summoner_level FROM players WHERE discord_id = ?", (player.id,)).fetchone()
        if not p or not p["verified"]:
            return await ctx.respond(f"{player.mention} needs to `/register` and `/verify` first.")
        if p["summoner_level"] is None:
            return await ctx.respond(f"Still loading stats for {player.mention}. Try again in a few minutes.")
        if db.execute("SELECT 1 FROM team_members WHERE team_id = ? AND slot = ?", (row["id"], lane)).fetchone():
            return await ctx.respond(f"**{row['name']}** already has a {lane} player. `/team kick` them first.")
        try:
            with db:
                db.execute("INSERT INTO team_members (team_id, discord_id, slot) VALUES (?, ?, ?)", (row["id"], player.id, lane))
        except sqlite3.IntegrityError:
            return await ctx.respond(f"{player.mention} is already on a team.")
        log(f"[team add] {player.display_name} to {row['name']} ({lane}) by {ctx.author.display_name}")
        await ctx.respond(f"Added {player.mention} to **{row['name']}** as {lane}.")


    @team.command(name="leave", description="Leave your team")
    async def team_leave(self, ctx: discord.ApplicationContext):
        await ctx.defer(ephemeral=True)
        row = db.execute("SELECT t.id, t.name, t.captain_id FROM teams t JOIN team_members m ON m.team_id = t.id WHERE m.discord_id = ?",
                         (ctx.author.id,)).fetchone()
        if not row:
            return await ctx.respond("You're not on a team.")
        if in_bracket(row["id"]):
            return await ctx.respond(f"**{row['name']}** is in the bracket, so ask {STAFF_ROLE} to change the roster.")
        if ctx.author.id == row["captain_id"] and db.execute("SELECT count(*) FROM team_members WHERE team_id = ?", (row["id"],)).fetchone()[0] > 1:
            return await ctx.respond("You're the captain. Hand it to a teammate with `/team captain` first, then leave.")
        status = await remove_member(ctx.guild, row, ctx.author.id)
        log(f"[team leave] {ctx.author.display_name} from {row['name']}")
        await ctx.respond(f"You left **{row['name']}**." + (" It was empty, so it's been deleted." if status == "deleted" else ""))


    @team.command(name="rename", description="Rename a team (captain or staff)")
    async def team_rename(self, ctx: discord.ApplicationContext, name: TEAM_NAME, new_name: discord.Option(str, "The new name")):
        await ctx.defer(ephemeral=True)
        row = find_team(name)
        if not row:
            return await ctx.respond(f"There's no team called **{name}**.")
        if denied := await roster_denied(ctx, row):
            return await ctx.respond(denied)
        new_name = " ".join(new_name.split())
        if bad := name_problem(new_name):
            return await ctx.respond(bad)
        if db.execute("SELECT 1 FROM teams WHERE name = ? COLLATE NOCASE AND id != ?", (new_name, row["id"])).fetchone():
            return await ctx.respond(f"A team called **{new_name}** already exists. Pick another name.")
        with db:
            db.execute("UPDATE teams SET name = ? WHERE id = ?", (new_name, row["id"]))
        log(f"[team rename] {row['name']} -> {new_name} by {ctx.author.display_name}")
        await ctx.respond(f"Renamed **{row['name']}** to **{new_name}**.")


def setup(bot):
    bot.add_cog(Team())
