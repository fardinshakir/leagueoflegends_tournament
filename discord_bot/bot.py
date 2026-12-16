"""The Discord bot. Run it with `python discord_bot/bot.py`; the commands live in cogs/."""
import os
import traceback

import discord

from core import bot, report

for cog in ("registration", "profiles", "team", "tournament", "admin"):
    bot.load_extension(f"cogs.{cog}")


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user}")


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


bot.run(os.environ["DISCORD_TOKEN"])
