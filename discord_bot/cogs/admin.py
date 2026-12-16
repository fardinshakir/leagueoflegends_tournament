"""Staff and owner tools: /ping, /allowswitch, /unregister, /unverified, /apitest, /inqueue, /dummy."""
import time
import traceback

import discord
from discord.ext import commands

import riot
from database import seed_dummy
from cogs.registration import checked, sweep_stale
from bracketing import started
from cogs.team import remove_member
from core import STAFF_ROLE, bot, can_manage, db, is_staff, log, report
from riot import RiotError
from roles import UNVERIFIED_ROLE, VERIFIED_ROLE, find_role


class Admin(commands.Cog):
    @discord.slash_command(description="Check the bot is alive")
    async def ping(self, ctx: discord.ApplicationContext):
        await ctx.respond("pong")

    @discord.slash_command(description="Let a player on a team switch their Riot account (Staff only)")
    async def allowswitch(self, ctx: discord.ApplicationContext, user: discord.Option(discord.Member, "The player"),
                                allow: discord.Option(bool, "Allow (default) or take the approval back", default=True)):
        await ctx.defer(ephemeral=True)
        if not await is_staff(ctx):
            return await ctx.respond(f"Only {STAFF_ROLE} or server managers can use this command.")
        with db:
            found = db.execute("UPDATE players SET switch_ok = ? WHERE discord_id = ? AND verified = 1", (int(allow), user.id)).rowcount
        if not found:
            return await ctx.respond(f"{user.mention} doesn't have a verified account.")
        log(f"[allowswitch] {user.display_name} -> {allow} by {ctx.author.display_name}")
        await ctx.respond(f"{user.mention} can now switch accounts with `/register` (it's used up once they verify the new one)." if allow
                          else f"{user.mention} can no longer switch accounts.")

    @discord.slash_command(description="Unlink a user's Riot account (Staff only)")
    async def unregister(self, ctx: discord.ApplicationContext, user: discord.Option(discord.Member, "The Discord user to unregister")):
        await ctx.defer(ephemeral=True)
        if not (any(r.name.lower() == STAFF_ROLE.lower() for r in getattr(ctx.author, "roles", [])) or await bot.is_owner(ctx.author)):
            return await ctx.respond(f"Only the {STAFF_ROLE} role can use this command.")
        uid = user.id
        row = db.execute("SELECT game_name, tag_line FROM players WHERE discord_id = ?", (uid,)).fetchone()
        pending = db.execute("SELECT 1 FROM pending_registrations WHERE discord_id = ?", (uid,)).fetchone()
        if not row and not pending:
            return await ctx.respond(f"{user.mention} doesn't have a registered account.")
        for t in db.execute("SELECT t.id, t.name, t.captain_id FROM teams t JOIN team_members m ON m.team_id = t.id WHERE m.discord_id = ?", (uid,)).fetchall():
            await remove_member(ctx.guild, t, uid)   # the team stays one player short (deleted if that was its last, unless it's in the bracket); a captain loses the role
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

    @discord.slash_command(description="Accounts that were registered but never verified (server managers only)")
    async def unverified(self, ctx: discord.ApplicationContext):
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


    @discord.slash_command(description="Check that the Riot API key works (bot owner only)")
    async def apitest(self, ctx: discord.ApplicationContext,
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


    @discord.slash_command(description="Who is waiting to be verified (bot owner only)")
    async def inqueue(self, ctx: discord.ApplicationContext):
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


    dummy = discord.SlashCommandGroup("dummy", "Mock teams and matches for testing the website (bot owner only)")

    @dummy.command(name="create", description="Fill the bot and the /demo web page with made-up teams and matches (replaces earlier dummy data)")
    async def dummy_create(self, ctx: discord.ApplicationContext,
                           kind: discord.Option(str, "What to build", choices=["swiss", "swiss-live", "knockout", "knockout-live"], default="swiss")):
        if not await bot.is_owner(ctx.author):
            return await ctx.respond("Only the bot owner can use this.", ephemeral=True)
        await ctx.defer(ephemeral=True)
        fake = db.execute("SELECT 1 FROM players WHERE puuid LIKE 'dummy-%'").fetchone()
        if started(db) and not fake:
            return await ctx.respond("A real bracket is running; dummy matches would clash with it.")
        summary = seed_dummy.build(db, swiss=kind.startswith("swiss"), live=kind.endswith("live"))
        await ctx.respond(f"{summary}\nShown only on the website's /demo page. Dummy matches count as a started bracket "
                          f"(non-staff can't `/team create`), so run `/dummy remove` when done.")

    @dummy.command(name="remove", description="Delete all dummy teams, players and matches")
    async def dummy_remove(self, ctx: discord.ApplicationContext):
        if not await bot.is_owner(ctx.author):
            return await ctx.respond("Only the bot owner can use this.", ephemeral=True)
        seed_dummy.clear(db)
        await ctx.respond("Dummy data removed, and gone from the website.", ephemeral=True)


def setup(bot):
    bot.add_cog(Admin())
