"""The Discord roles the bot hands out: Verified / Unverified, and Captain."""
import os

import discord

from core import log, report

# ---- Discord roles: verified players get one, and lose the "unverified" one ----
VERIFIED_ROLE = os.getenv("VERIFIED_ROLE", "Verified")          # a role name or id. Empty = don't touch roles
UNVERIFIED_ROLE = os.getenv("UNVERIFIED_ROLE", "Unverified")    # taken away at the same time, if it exists (optional)


def find_role(guild, spec):
    """A role by id or (case-insensitive) name; None if unset or not in this server."""
    if not spec or guild is None:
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



CAPTAIN_ROLE = os.getenv("CAPTAIN_ROLE", "Captain")    # a role name or id: only holders (and staff) can /team create. Empty = anyone can


async def move_captain_role(guild, old_id, new_id):
    """The Captain Discord role follows the captaincy. Best effort: the database change has already happened."""
    role = find_role(guild, CAPTAIN_ROLE) if guild else None
    for uid, give in ((old_id, False), (new_id, True)):
        member = role and uid and guild.get_member(uid)
        if member:
            try:
                await (member.add_roles if give else member.remove_roles)(role, reason="Team captain changed")
            except (discord.Forbidden, discord.HTTPException) as e:
                log(f"[roles] couldn't update the Captain role for {member.display_name}: {e}")
