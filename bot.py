#!/usr/bin/env python3
"""
THEMASTEROOGWAY BOT
===================
A single-file Discord bot: moderation, utility and fun commands.

Slash layout: /passwheel holds the wheel group; /spin, /lucky, /pass and
/dshop are top-level shortcuts for the four most-used actions.

QUICK START
-----------
1. pip install -r requirements.txt
2. Paste your bot token below (or set the DISCORD_TOKEN environment variable)
3. python bot.py

Developer Portal checklist:
  * Bot -> Privileged Gateway Intents -> MESSAGE CONTENT INTENT : ON
  * OAuth2 -> scopes: bot + applications.commands
  * Permissions: Administrator (simplest) or at minimum
    Ban Members, Kick Members, Moderate Members, Manage Messages,
    Manage Roles, Manage Channels, Manage Nicknames, Read/Send Messages,
    Add Reactions, Embed Links
"""

from __future__ import annotations

import asyncio
import ast
import base64
import hashlib
import json
import operator
import os
import random
import re
import secrets
import signal
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import quote as urlquote   # 'quote' is a command name here

import discord
from discord.ext import commands, tasks

# ===========================================================================
# CONFIG
# ===========================================================================

def _load_dotenv(path: str = ".env") -> None:
    """Read a simple .env file sitting next to bot.py (no extra packages)."""
    if not os.path.exists(path):
        return
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    except Exception as exc:
        print(f"Could not read {path}: {exc}")


_load_dotenv()

# Paste your token between the quotes when running locally.
# Leave it as-is if you set the DISCORD_TOKEN environment variable instead.
TOKEN: str = os.getenv("DISCORD_TOKEN", "PASTE_YOUR_TOKEN_HERE").strip()

PREFIX: str = os.getenv("PREFIX", "!") or "!"

# The YouTube handle this bot watches for (see !notify)
WATCH_HANDLE: str = os.getenv("WATCH_HANDLE", "themasteroogway_")

# Who gets DMed by !notify. Leave 0 to DM the bot's own application owner.
OWNER_ID: int = int(os.getenv("OWNER_ID", "0") or 0)

# Optional channel id where failed DMs / mod actions are logged. 0 = off.
LOG_CHANNEL_ID: int = int(os.getenv("LOG_CHANNEL_ID", "0") or 0)

# How long one person must wait between !notify DMs (anti-spam), seconds.
NOTIFY_COOLDOWN: int = int(os.getenv("COOLDOWN_SECONDS", "20") or 20)

# Role that can see and answer support tickets. 0 = staff with Manage Channels only.
SUPPORT_ROLE_ID: int = int(os.getenv("SUPPORT_ROLE_ID", "0") or 0)

# Category new ticket channels are created in. 0 = server root.
TICKET_CATEGORY_ID: int = int(os.getenv("TICKET_CATEGORY_ID", "0") or 0)

# Where warnings + giveaways are saved so they survive a restart.
DATA_FILE: str = os.getenv("DATA_FILE", "botdata.json")

# How often pending changes are written to disk (seconds).
AUTOSAVE_SECONDS: float = float(os.getenv("AUTOSAVE_SECONDS", "3") or 3)

# Written every 20s while the bot is healthy; the hosting launcher restarts the
# process when this goes stale, so a hung event loop cannot sit there silently.
ALIVE_FILE: str = os.getenv("BOT_ALIVE_FILE", "bot.alive")
BEACON_STARTED: float = time.time()


@tasks.loop(seconds=20)
async def alive_beacon() -> None:
    try:
        payload = {
            "ts": round(time.time(), 3),
            "ready": bool(bot.is_ready() and not bot.is_closed()),
            "latency_ms": int((bot.latency or 0) * 1000),
            "guilds": len(bot.guilds),
            "uptime_s": int(time.time() - BEACON_STARTED),
        }
        tmp = ALIVE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        os.replace(tmp, ALIVE_FILE)
    except Exception:
        pass

COLOUR_OK = 0x2ECC71
COLOUR_ERR = 0xE74C3C
COLOUR_INFO = 0x3498DB
COLOUR_FUN = 0xFF0033


# ===========================================================================
# BOT SETUP
# ===========================================================================

def _members_intent_allowed() -> bool:
    """Ask Discord whether the Server Members Intent is switched on in the portal.

    Checking the app flags first means we never crash with
    PrivilegedIntentsRequired if the toggle is off.
    """
    override = (os.getenv("MEMBERS_INTENT") or "").strip().lower()
    if override in ("0", "false", "no", "off"):
        return False
    if override in ("1", "true", "yes", "on"):
        return True
    try:
        import json as _json
        import urllib.request

        req = urllib.request.Request(
            "https://discord.com/api/v10/oauth2/applications/@me",
            headers={"Authorization": f"Bot {TOKEN}", "User-Agent": "DiscordBot (synergy, 1.0)"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            flags = int(_json.load(resp).get("flags", 0))
        return bool(flags & ((1 << 14) | (1 << 15)))  # GUILD_MEMBERS / _LIMITED
    except Exception as exc:
        print(f"Could not check the members intent ({exc}) - assuming it is off.")
        return False


intents = discord.Intents.default()
intents.message_content = True
intents.guilds = True
# Must be set before commands.Bot() is built: Client.intents returns a copy,
# so assigning to bot.intents.members later has no effect.
intents.members = _members_intent_allowed()
# If the portal toggle is off, this resolves to False and the bot still starts
# (requesting an ungranted privileged intent would kill the connection).

bot = commands.Bot(
    command_prefix=PREFIX,
    intents=intents,
    help_command=None,
    case_insensitive=True,
    allowed_mentions=discord.AllowedMentions(everyone=False, roles=False),
    activity=discord.Activity(type=discord.ActivityType.watching, name=WATCH_HANDLE),
)


# ===========================================================================
# SMALL HELPERS
# ===========================================================================

def ok(desc: str, title: str = "Done") -> discord.Embed:
    return discord.Embed(title=title, description=desc, colour=COLOUR_OK)


def err(desc: str, title: str = "Nope") -> discord.Embed:
    return discord.Embed(title=title, description=desc, colour=COLOUR_ERR)


def info(desc: str, title: str = "") -> discord.Embed:
    return discord.Embed(title=title or None, description=desc, colour=COLOUR_INFO)


def fun(desc: str, title: str = "") -> discord.Embed:
    return discord.Embed(title=title or None, description=desc, colour=COLOUR_FUN)


def seed(*parts: object) -> int:
    """Deterministic pseudo-random number (same inputs -> same result)."""
    raw = "|".join(str(p) for p in parts)
    return int(hashlib.md5(raw.encode("utf-8")).hexdigest()[:8], 16)


def fmt_duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    parts = []
    for label, size in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        if seconds >= size:
            parts.append(f"{seconds // size}{label}")
            seconds %= size
    return " ".join(parts) or "0s"


DURATION_RE = re.compile(r"(\d+)\s*([smhdw])", re.IGNORECASE)
DUR_RUNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_duration(text: str) -> int:
    """'10m' -> 600. Accepts 30s 5m 2h 1d 1w and combos like 1h30m."""
    total = 0
    for amount, unit in DURATION_RE.findall(text or ""):
        total += int(amount) * DUR_RUNITS[unit.lower()]
    return total


def moderator_block(ctx: commands.Context, member: discord.Member) -> Optional[str]:
    """Return a refusal message if the moderator can't touch this member."""
    if member.id == ctx.guild.owner_id:
        return "That's the server owner — Discord doesn't allow it."
    if member.id == ctx.author.id:
        return "You can't target yourself."
    if ctx.me and member.id == ctx.me.id:
        return "You can't target me."
    if ctx.me and member.top_role >= ctx.me.top_role:
        return f"My highest role is below {member.mention}'s — move my role up first."
    if ctx.author.id != ctx.guild.owner_id and member.top_role >= ctx.author.top_role:
        return f"Your highest role is below {member.mention}'s."
    return None


async def log_action(guild: discord.Guild, text: str) -> None:
    if not LOG_CHANNEL_ID:
        return
    channel = guild.get_channel(LOG_CHANNEL_ID)
    if channel is None:
        return
    try:
        await channel.send(embed=info(text, "Mod log"))
    except Exception:
        pass


async def get_owner() -> Optional[discord.User]:
    if OWNER_ID:
        user = bot.get_user(OWNER_ID)
        if user:
            return user
        try:
            return await bot.fetch_user(OWNER_ID)
        except Exception:
            return None
    try:
        app = await bot.application_info()
        return app.owner
    except Exception:
        return None


# ===========================================================================
# 1. CORE
# ===========================================================================

@bot.hybrid_command(name="ping")
async def ping(ctx: commands.Context) -> None:
    """Check the bot's latency."""
    start = time.perf_counter()
    msg = await ctx.send(embed=info("Pinging..."))
    rtt = (time.perf_counter() - start) * 1000
    # bot.latency is NaN until the gateway has completed a heartbeat
    gw = bot.latency * 1000
    gw = 0 if gw != gw else round(gw)
    await msg.edit(
        embed=info(
            f"**Gateway:** `{gw} ms`\n"
            f"**Round trip:** `{round(rtt)} ms`",
            "🏓 Pong",
        )
    )


@bot.hybrid_command(name="help")
async def help_cmd(ctx: commands.Context, *, command: Optional[str] = None) -> None:
    """Show every command, or details for one command."""
    if command:
        cmd = bot.get_command(command.lstrip(PREFIX))
        if cmd is None:
            await ctx.send(embed=err(f"No command called `{command}`."))
            return
        embed = discord.Embed(
            title=f"{PREFIX}{cmd.qualified_name}",
            description=cmd.help or "No description.",
            colour=COLOUR_INFO,
        )
        if cmd.signature:
            embed.add_field(name="Usage", value=f"`{PREFIX}{cmd.qualified_name} {cmd.signature}`", inline=False)
        aliases = ", ".join(f"`{a}`" for a in cmd.aliases)
        if aliases:
            embed.add_field(name="Aliases", value=aliases, inline=False)
        await ctx.send(embed=embed)
        return

    embed = discord.Embed(
        title="📖 Commands",
        description=f"Prefix: `{PREFIX}`  •  `{len(bot.commands)}` commands  •  `{PREFIX}help <command>` for details",
        colour=COLOUR_INFO,
    )
    for category, names in CATEGORIES.items():
        listed = []
        for name in names:
            cmd = bot.get_command(name)
            if cmd is not None:
                listed.append(f"`{name}`")
        if listed:
            embed.add_field(name=category, value=" ".join(listed), inline=False)
    embed.set_footer(
        text=f"Most commands work as slash too · 📣 announcements are prefix-only · requested by {ctx.author}",
        icon_url=ctx.author.display_avatar.url,
    )
    await ctx.send(embed=embed)


@bot.hybrid_command(name="botinfo", aliases=["about"])
async def botinfo(ctx: commands.Context) -> None:
    """Show information about this bot."""
    embed = discord.Embed(title="Bot info", colour=COLOUR_INFO)
    embed.add_field(name="Servers", value=str(len(bot.guilds)))
    embed.add_field(name="Users", value=str(sum(g.member_count or 0 for g in bot.guilds)))
    embed.add_field(name="Commands", value=str(len(bot.commands)))
    embed.add_field(name="Latency", value=f"{round(bot.latency * 1000)} ms")
    embed.add_field(name="discord.py", value=discord.__version__)
    embed.add_field(name="Python", value=f"{sys.version_info.major}.{sys.version_info.minor}")
    if bot.user:
        embed.set_thumbnail(url=bot.user.display_avatar.url)
    await ctx.send(embed=embed)


START_TIME = time.time()


@bot.hybrid_command(name="uptime")
async def uptime(ctx: commands.Context) -> None:
    """How long the bot has been online."""
    await ctx.send(embed=info(f"Online for **{fmt_duration(time.time() - START_TIME)}**", "⏱ Uptime"))


@bot.hybrid_command(name="invite")
async def invite(ctx: commands.Context) -> None:
    """Get a link to add this bot to another server."""
    perms = discord.Permissions(administrator=True)
    url = discord.utils.oauth_url(bot.user.id, permissions=perms, scopes=("bot", "applications.commands"))
    await ctx.send(embed=info(f"[Click here to invite me]({url})", "➕ Invite"))


async def live_guild_counts(guild: discord.Guild) -> tuple[Optional[int], Optional[int]]:
    """Fetch fresh member/online counts straight from the API.

    The gateway's cached `member_count` goes stale because join/leave events
    need the Server Members Intent, which this bot does not request. Asking the
    REST API every time keeps the number honest.
    """
    try:
        data = await bot.http.get_guild(guild.id, with_counts=True)
        return data.get("approximate_member_count"), data.get("approximate_presence_count")
    except Exception:
        return guild.member_count, None


@bot.hybrid_command(name="membercount", aliases=["mc"])
@commands.guild_only()
async def membercount(ctx: commands.Context) -> None:
    """Show how many people are in the server."""
    g = ctx.guild
    total, online = await live_guild_counts(g)

    lines = [f"**Total:** {total}"]
    if online is not None:
        lines.append(f"**Online now:** {online}")

    cached = g.members
    if cached:
        humans = sum(1 for m in cached if not m.bot)
        lines.append(f"**Humans:** {humans}")
        lines.append(f"**Bots:** {len(cached) - humans}")
    else:
        lines.append(
            "\n_Human/bot split needs the **Server Members Intent**: "
            "Developer Portal \u2192 Bot \u2192 Privileged Gateway Intents._"
        )

    await ctx.send(embed=info("\n".join(lines), f"👥 {g.name}"))


# ===========================================================================
# 2. MODERATION
# ===========================================================================

@bot.hybrid_command(name="ban")
@commands.guild_only()
@commands.has_permissions(ban_members=True)
@commands.bot_has_permissions(ban_members=True)
async def ban(ctx: commands.Context, member: discord.Member, *, reason: str = "No reason given") -> None:
    """Ban a member. Usage: !ban @user [reason]"""
    block = moderator_block(ctx, member)
    if block:
        await ctx.send(embed=err(block))
        return
    await member.ban(reason=f"{ctx.author} ({ctx.author.id}): {reason}", delete_message_days=0)
    await ctx.send(embed=ok(f"🔨 Banned **{member}**\n**Reason:** {reason}"))
    await log_action(ctx.guild, f"{ctx.author.mention} banned {member} — {reason}")


@bot.hybrid_command(name="unban")
@commands.guild_only()
@commands.has_permissions(ban_members=True)
@commands.bot_has_permissions(ban_members=True)
async def unban(ctx: commands.Context, user_id: int, *, reason: str = "No reason given") -> None:
    """Unban a user by ID. Usage: !unban 123456789012345678"""
    try:
        user = await bot.fetch_user(user_id)
        await ctx.guild.unban(user, reason=f"{ctx.author}: {reason}")
    except discord.NotFound:
        await ctx.send(embed=err("That user isn't banned (or the ID is wrong)."))
        return
    await ctx.send(embed=ok(f"✅ Unbanned **{user}**"))
    await log_action(ctx.guild, f"{ctx.author.mention} unbanned {user} — {reason}")


@bot.hybrid_command(name="kick")
@commands.guild_only()
@commands.has_permissions(kick_members=True)
@commands.bot_has_permissions(kick_members=True)
async def kick(ctx: commands.Context, member: discord.Member, *, reason: str = "No reason given") -> None:
    """Kick a member. Usage: !kick @user [reason]"""
    block = moderator_block(ctx, member)
    if block:
        await ctx.send(embed=err(block))
        return
    await member.kick(reason=f"{ctx.author}: {reason}")
    await ctx.send(embed=ok(f"👢 Kicked **{member}**\n**Reason:** {reason}"))
    await log_action(ctx.guild, f"{ctx.author.mention} kicked {member} — {reason}")


@bot.hybrid_command(name="softban")
@commands.guild_only()
@commands.has_permissions(ban_members=True)
@commands.bot_has_permissions(ban_members=True)
async def softban(ctx: commands.Context, member: discord.Member, *, reason: str = "No reason given") -> None:
    """Ban then instantly unban, to delete their recent messages."""
    block = moderator_block(ctx, member)
    if block:
        await ctx.send(embed=err(block))
        return
    await member.ban(reason=f"softban by {ctx.author}: {reason}", delete_message_days=7)
    await ctx.guild.unban(discord.Object(id=member.id), reason="softban - auto unban")
    await ctx.send(embed=ok(f"🧹 Softbanned **{member}** (messages cleared, they can rejoin)"))


@bot.hybrid_command(name="timeout", aliases=["mute"])
@commands.guild_only()
@commands.has_permissions(moderate_members=True)
@commands.bot_has_permissions(moderate_members=True)
async def timeout(ctx: commands.Context, member: discord.Member, duration: str = "10m", *, reason: str = "No reason given") -> None:
    """Timeout a member. Usage: !timeout @user 10m [reason]"""
    block = moderator_block(ctx, member)
    if block:
        await ctx.send(embed=err(block))
        return
    seconds = parse_duration(duration)
    if seconds < 1:
        await ctx.send(embed=err("Give a duration like `30s`, `10m`, `2h` or `1d`."))
        return
    if seconds > 28 * 86400:
        await ctx.send(embed=err("Discord caps timeouts at 28 days."))
        return
    await member.timeout(timedelta(seconds=seconds), reason=f"{ctx.author}: {reason}")
    await ctx.send(embed=ok(f"🔇 **{member}** is timed out for **{fmt_duration(seconds)}**\n**Reason:** {reason}"))


@bot.hybrid_command(name="untimeout", aliases=["unmute"])
@commands.guild_only()
@commands.has_permissions(moderate_members=True)
@commands.bot_has_permissions(moderate_members=True)
async def untimeout(ctx: commands.Context, member: discord.Member) -> None:
    """Remove a timeout from a member."""
    await member.timeout(None, reason=f"untimeout by {ctx.author}")
    await ctx.send(embed=ok(f"🔊 **{member}** can talk again."))


WARNINGS: dict[int, list[tuple[str, str]]] = {}


@bot.hybrid_command(name="warn")
@commands.guild_only()
@commands.has_permissions(manage_messages=True)
async def warn(ctx: commands.Context, member: discord.Member, *, reason: str = "No reason given") -> None:
    """Warn a member (stored in memory). Usage: !warn @user [reason]"""
    block = moderator_block(ctx, member)
    if block:
        await ctx.send(embed=err(block))
        return
    WARNINGS.setdefault(member.id, []).append((str(ctx.author), reason))
    save_data()  # persisted immediately - warnings must never be lost
    total = len(WARNINGS[member.id])
    await ctx.send(embed=ok(f"⚠️ **{member}** warned ({total} total)\n**Reason:** {reason}"))
    try:
        await member.send(embed=info(f"You were warned in **{ctx.guild.name}**\n**Reason:** {reason}", "⚠️ Warning"))
    except discord.Forbidden:
        pass


@bot.hybrid_command(name="warnings", aliases=["warns"])
@commands.guild_only()
async def warnings(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """List a member's warnings."""
    target = member or ctx.author
    entries = WARNINGS.get(target.id, [])
    if not entries:
        await ctx.send(embed=info(f"**{target}** has no warnings. 🎉"))
        return
    lines = [f"`{i}.` {reason} — *by {who}*" for i, (who, reason) in enumerate(entries, 1)]
    await ctx.send(embed=info("\n".join(lines[:20]), f"⚠️ {target} — {len(entries)} warning(s)"))


@bot.hybrid_command(name="clearwarnings", aliases=["clearwarns"])
@commands.guild_only()
@commands.has_permissions(administrator=True)
async def clearwarnings(ctx: commands.Context, member: discord.Member) -> None:
    """Clear all warnings for a member (admin only)."""
    WARNINGS.pop(member.id, None)
    save_data()
    await ctx.send(embed=ok(f"Cleared warnings for **{member}**."))


@bot.hybrid_command(name="purge", aliases=["clear"])
@commands.guild_only()
@commands.has_permissions(manage_messages=True)
@commands.bot_has_permissions(manage_messages=True)
async def purge(ctx: commands.Context, amount: int = 10) -> None:
    """Delete recent messages. Usage: !purge 25 (max 200)"""
    amount = max(1, min(amount, 200))
    deleted = await ctx.channel.purge(limit=amount + 1)
    await ctx.send(embed=ok(f"🗑 Deleted **{len(deleted) - 1}** message(s)."), delete_after=5)


@bot.hybrid_command(name="slowmode")
@commands.guild_only()
@commands.has_permissions(manage_channels=True)
@commands.bot_has_permissions(manage_channels=True)
async def slowmode(ctx: commands.Context, duration: str = "0s") -> None:
    """Set channel slowmode. Usage: !slowmode 10s (0 to disable)"""
    seconds = parse_duration(duration) if duration not in ("0", "off") else 0
    if seconds > 21600:
        await ctx.send(embed=err("Discord caps slowmode at 6 hours."))
        return
    await ctx.channel.edit(slowmode_delay=seconds)
    await ctx.send(embed=ok(f"🐌 Slowmode set to **{fmt_duration(seconds)}**." if seconds else "🐇 Slowmode disabled."))


@bot.hybrid_command(name="lock")
@commands.guild_only()
@commands.has_permissions(manage_channels=True)
@commands.bot_has_permissions(manage_channels=True)
async def lock(ctx: commands.Context) -> None:
    """Stop @everyone from talking in this channel."""
    overwrite = ctx.channel.overwrites_for(ctx.guild.default_role)
    overwrite.send_messages = False
    await ctx.channel.set_permissions(ctx.guild.default_role, overwrite=overwrite)
    await ctx.send(embed=ok("🔒 Channel locked."))


@bot.hybrid_command(name="unlock")
@commands.guild_only()
@commands.has_permissions(manage_channels=True)
@commands.bot_has_permissions(manage_channels=True)
async def unlock(ctx: commands.Context) -> None:
    """Let @everyone talk in this channel again."""
    overwrite = ctx.channel.overwrites_for(ctx.guild.default_role)
    overwrite.send_messages = None
    await ctx.channel.set_permissions(ctx.guild.default_role, overwrite=overwrite)
    await ctx.send(embed=ok("🔓 Channel unlocked."))


@bot.hybrid_command(name="nuke")
@commands.guild_only()
@commands.has_permissions(administrator=True)
@commands.bot_has_permissions(manage_channels=True)
async def nuke(ctx: commands.Context) -> None:
    """Clone this channel and delete the old one (wipes all messages)."""
    channel = ctx.channel
    position = channel.position
    clone = await channel.clone(reason=f"Nuke by {ctx.author}")
    await channel.delete(reason=f"Nuke by {ctx.author}")
    await clone.edit(position=position)
    await clone.send(embed=ok("💥 Channel nuked. Fresh start."))


@bot.hybrid_command(name="addrole", aliases=["giverole"])
@commands.guild_only()
@commands.has_permissions(manage_roles=True)
@commands.bot_has_permissions(manage_roles=True)
async def addrole(ctx: commands.Context, member: discord.Member, *, role: discord.Role) -> None:
    """Give a role to a member."""
    if role >= ctx.guild.me.top_role:
        await ctx.send(embed=err("That role is above my highest role."))
        return
    await member.add_roles(role, reason=f"addrole by {ctx.author}")
    await ctx.send(embed=ok(f"✅ Gave {role.mention} to **{member}**."))


@bot.hybrid_command(name="removerole", aliases=["takerole"])
@commands.guild_only()
@commands.has_permissions(manage_roles=True)
@commands.bot_has_permissions(manage_roles=True)
async def removerole(ctx: commands.Context, member: discord.Member, *, role: discord.Role) -> None:
    """Remove a role from a member."""
    if role >= ctx.guild.me.top_role:
        await ctx.send(embed=err("That role is above my highest role."))
        return
    await member.remove_roles(role, reason=f"removerole by {ctx.author}")
    await ctx.send(embed=ok(f"➖ Removed {role.mention} from **{member}**."))


@bot.hybrid_command(name="nick")
@commands.guild_only()
@commands.has_permissions(manage_nicknames=True)
@commands.bot_has_permissions(manage_nicknames=True)
async def nick(ctx: commands.Context, member: discord.Member, *, nickname: Optional[str] = None) -> None:
    """Change a nickname. Leave blank to reset. Usage: !nick @user NewName"""
    await member.edit(nick=nickname, reason=f"nick by {ctx.author}")
    await ctx.send(embed=ok(f"✏️ Nickname set to **{nickname or member.name}**."))


@bot.hybrid_command(name="say")
@commands.guild_only()
@commands.has_permissions(manage_messages=True)
async def say(ctx: commands.Context, *, text: str) -> None:
    """Make the bot repeat something."""
    if ctx.message is not None:
        await ctx.message.delete()
    await ctx.send(text)


@bot.hybrid_command(name="announce")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def announce(ctx: commands.Context, channel: discord.TextChannel, *, text: str) -> None:
    """Post a fancy announcement. Usage: !announce #general Hello everyone"""
    embed = discord.Embed(title="📢 Announcement", description=text, colour=COLOUR_INFO)
    embed.set_footer(text=f"From {ctx.author}", icon_url=ctx.author.display_avatar.url)
    await channel.send(embed=embed)
    await ctx.send(embed=ok(f"Announcement posted in {channel.mention}."))


# ===========================================================================
# 3. INFO / USER COMMANDS
# ===========================================================================

@bot.hybrid_command(name="userinfo", aliases=["whois"])
@commands.guild_only()
async def userinfo(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """Show information about a member."""
    m = member or ctx.author
    roles = [r.mention for r in getattr(m, "roles", []) if r.name != "@everyone"]
    embed = discord.Embed(title=f"👤 {m}", colour=m.colour if getattr(m, "colour", None) else COLOUR_INFO)
    embed.set_thumbnail(url=m.display_avatar.url)
    embed.add_field(name="ID", value=f"`{m.id}`")
    embed.add_field(name="Bot", value="Yes" if m.bot else "No")
    embed.add_field(name="Created", value=discord.utils.format_dt(m.created_at, "R"))
    if getattr(m, "joined_at", None):
        embed.add_field(name="Joined", value=discord.utils.format_dt(m.joined_at, "R"))
    embed.add_field(name="Top role", value=getattr(m, "top_role", "—").mention if getattr(m, "top_role", None) else "—")
    if roles:
        embed.add_field(name=f"Roles ({len(roles)})", value=", ".join(roles[:20])[:1024], inline=False)
    await ctx.send(embed=embed)


@bot.hybrid_command(name="serverinfo")
@commands.guild_only()
async def serverinfo(ctx: commands.Context) -> None:
    """Show information about this server."""
    g = ctx.guild
    embed = discord.Embed(title=f"🏰 {g.name}", colour=COLOUR_INFO)
    if g.icon:
        embed.set_thumbnail(url=g.icon.url)
    embed.add_field(name="Owner", value=f"<@{g.owner_id}>")
    total, online = await live_guild_counts(g)
    embed.add_field(name="Members", value=str(total))
    embed.add_field(name="Online", value=str(online) if online is not None else "—")
    embed.add_field(name="Channels", value=str(len(g.channels)))
    embed.add_field(name="Roles", value=str(len(g.roles)))
    embed.add_field(name="Boosts", value=f"{g.premium_subscription_count} (level {g.premium_tier})")
    embed.add_field(name="Created", value=discord.utils.format_dt(g.created_at, "R"))
    embed.set_footer(text=f"ID: {g.id}")
    await ctx.send(embed=embed)


@bot.hybrid_command(name="avatar", aliases=["av", "pfp"])
async def avatar(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """Show someone's avatar."""
    m = member or ctx.author
    embed = discord.Embed(title=f"🖼 {m.display_name}'s avatar", colour=COLOUR_INFO)
    embed.set_image(url=m.display_avatar.with_size(1024).url)
    await ctx.send(embed=embed)


@bot.hybrid_command(name="servericon", aliases=["icon"])
@commands.guild_only()
async def servericon(ctx: commands.Context) -> None:
    """Show the server icon."""
    if not ctx.guild.icon:
        await ctx.send(embed=err("This server has no icon."))
        return
    embed = discord.Embed(title=f"🖼 {ctx.guild.name}", colour=COLOUR_INFO)
    embed.set_image(url=ctx.guild.icon.with_size(1024).url)
    await ctx.send(embed=embed)


@bot.hybrid_command(name="roles")
@commands.guild_only()
async def roles(ctx: commands.Context) -> None:
    """List every role in the server."""
    names = [r.mention for r in reversed(ctx.guild.roles) if r.name != "@everyone"]
    chunks, current = [], ""
    for name in names:
        if len(current) + len(name) > 1000:
            chunks.append(current)
            current = ""
        current += name + " "
    if current:
        chunks.append(current)
    embed = discord.Embed(title=f"🎭 Roles ({len(names)})", description=chunks[0] if chunks else "None", colour=COLOUR_INFO)
    await ctx.send(embed=embed)


@bot.hybrid_command(name="channelinfo", aliases=["cinfo"])
@commands.guild_only()
async def channelinfo(ctx: commands.Context, channel: Optional[discord.TextChannel] = None) -> None:
    """Show information about a channel."""
    c = channel or ctx.channel
    embed = discord.Embed(title=f"# {c.name}", colour=COLOUR_INFO)
    embed.add_field(name="ID", value=f"`{c.id}`")
    embed.add_field(name="Type", value=str(c.type))
    embed.add_field(name="Created", value=discord.utils.format_dt(c.created_at, "R"))
    embed.add_field(name="Slowmode", value=f"{c.slowmode_delay}s")
    embed.add_field(name="NSFW", value="Yes" if c.nsfw else "No")
    embed.add_field(name="Topic", value=(c.topic or "—")[:200], inline=False)
    await ctx.send(embed=embed)


SNIPES: dict[int, tuple[str, str]] = {}


@bot.event
async def on_message_delete(message: discord.Message) -> None:
    if message.author.bot or not message.guild:
        return
    SNIPES[message.channel.id] = (str(message.author), message.content or "[attachment]")


@bot.hybrid_command(name="snipe")
@commands.guild_only()
async def snipe(ctx: commands.Context) -> None:
    """Show the most recently deleted message in this channel."""
    data = SNIPES.get(ctx.channel.id)
    if not data:
        await ctx.send(embed=err("Nothing to snipe."))
        return
    author, content = data
    embed = discord.Embed(description=content[:1900], colour=COLOUR_INFO)
    embed.set_author(name=f"{author} said:")
    await ctx.send(embed=embed)


AFK: dict[int, str] = {}


@bot.hybrid_command(name="afk")
async def afk(ctx: commands.Context, *, reason: str = "AFK") -> None:
    """Set an AFK status. Usage: !afk grabbing food"""
    AFK[ctx.author.id] = reason
    await ctx.send(embed=ok(f"💤 **{ctx.author.display_name}** is now AFK: {reason}"))


@bot.hybrid_command(name="remind", aliases=["reminder"])
async def remind(ctx: commands.Context, duration: str, *, text: str = "something") -> None:
    """Set a reminder. Usage: !remind 10m check the oven"""
    seconds = parse_duration(duration)
    if seconds < 1:
        await ctx.send(embed=err("Give a duration like `30s`, `10m`, `2h`, `1d`."))
        return
    if seconds > 86400:
        await ctx.send(embed=err("Keep reminders under 24 hours."))
        return
    await ctx.send(embed=ok(f"⏰ I'll remind you in **{fmt_duration(seconds)}**."))

    async def waiter() -> None:
        await asyncio.sleep(seconds)
        try:
            await ctx.reply(f"⏰ {ctx.author.mention} reminder: **{text}**", mention_author=True)
        except Exception:
            pass

    asyncio.create_task(waiter())


@bot.hybrid_command(name="poll")
@commands.guild_only()
async def poll(ctx: commands.Context, *, text: str) -> None:
    """Create a reaction poll. Usage: !poll Pizza | Sushi | Tacos"""
    parts = [p.strip() for p in text.split("|") if p.strip()]
    if len(parts) < 2:
        await ctx.send(embed=err("Use `|` between options: `!poll Question | A | B`"))
        return
    question, options = parts[0], parts[1:6]
    emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣"]
    lines = [f"{emojis[i]} {opt}" for i, opt in enumerate(options)]
    embed = discord.Embed(title=f"📊 {question}", description="\n".join(lines), colour=COLOUR_INFO)
    embed.set_footer(text=f"Poll by {ctx.author}")
    msg = await ctx.send(embed=embed)
    for i in range(len(options)):
        await msg.add_reaction(emojis[i])


@bot.hybrid_command(name="math", aliases=["calc"])
async def math(ctx: commands.Context, *, expression: str) -> None:
    """Do simple math. Usage: !math (12+8)*3"""
    ops = {
        ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
        ast.Mod: operator.mod, ast.Pow: operator.pow, ast.USub: operator.neg,
        ast.UAdd: operator.pos,
    }

    def ev(node: ast.AST) -> float:
        if isinstance(node, ast.Num):
            return node.n  # type: ignore[attr-defined]
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.BinOp) and type(node.op) in ops:
            left, right = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Pow) and (abs(right) > 64 or abs(left) > 1e6):
                raise ValueError("that exponent is too big")
            return ops[type(node.op)](left, right)
        if isinstance(node, ast.UnaryOp) and type(node.op) in ops:
            return ops[type(node.op)](ev(node.operand))
        raise ValueError("unsupported expression")

    try:
        result = ev(ast.parse(expression, mode="eval").body)
    except Exception:
        await ctx.send(embed=err("I can't evaluate that. Try something like `(12+8)*3`."))
        return
    if isinstance(result, float) and result.is_integer():
        result = int(result)
    await ctx.send(embed=info(f"`{expression}` = **{result}**", "🧮 Result"))


@bot.hybrid_command(name="b64")
async def b64(ctx: commands.Context, mode: str, *, text: str) -> None:
    """Base64 encode or decode. Usage: !b64 encode hello  /  !b64 decode aGVsbG8="""
    if mode.lower().startswith("e"):
        out = base64.b64encode(text.encode()).decode()
    elif mode.lower().startswith("d"):
        try:
            out = base64.b64decode(text, validate=True).decode()
        except Exception:
            await ctx.send(embed=err("That isn't valid base64."))
            return
    else:
        await ctx.send(embed=err("Use `encode` or `decode`."))
        return
    await ctx.send(embed=info(f"```{out[:1800]}```", "🔐 Base64"))


@bot.hybrid_command(name="password")
async def password(ctx: commands.Context, length: int = 16) -> None:
    """Generate a random password. Usage: !password 20"""
    length = max(6, min(length, 128))
    alphabet = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789!@#$%^&*-_=+"
    pwd = "".join(secrets.choice(alphabet) for _ in range(length))
    await ctx.send(embed=info(f"```{pwd}```\nCopy it somewhere safe — this message is public.", "🔑 Password"))


@bot.hybrid_command(name="randomnumber", aliases=["randnum"])
async def randomnumber(ctx: commands.Context, low: int = 1, high: int = 100) -> None:
    """Random number in a range. Usage: !randomnumber 1 10"""
    if low > high:
        low, high = high, low
    await ctx.send(embed=fun(f"🎲 **{random.randint(low, high)}** (from {low}–{high})"))


@bot.hybrid_command(name="uuidgen", aliases=["uuid"])
async def uuidgen(ctx: commands.Context) -> None:
    """Generate a random UUID v4."""
    import uuid as _uuid
    await ctx.send(embed=info(f"`{_uuid.uuid4()}`", "🔖 UUID"))


@bot.command(name="lmgtfy")
async def lmgtfy(ctx: commands.Context, *, query: str) -> None:
    """Let me Google that for you."""
    from urllib.parse import quote_plus
    url = f"https://www.google.com/search?q={quote_plus(query)}"
    await ctx.send(embed=info(f"[{query}]({url})", "🔍 Search"))


@bot.hybrid_command(name="timestamp")
async def timestamp(ctx: commands.Context, duration: str = "1h") -> None:
    """Get a Discord timestamp for a time from now. Usage: !timestamp 2d"""
    seconds = parse_duration(duration) or 3600
    moment = discord.utils.utcnow() + timedelta(seconds=seconds)
    await ctx.send(embed=info(f"`{discord.utils.format_dt(moment, 'f')}`\n"
                              f"`<t:{int(moment.timestamp())}:R>`", "🕐 Timestamp"))


# ===========================================================================
# 4. FUN
# ===========================================================================

@bot.hybrid_command(name="8ball")
async def eightball(ctx: commands.Context, *, question: str) -> None:
    """Ask the magic 8-ball a question."""
    answers = [
        "It is certain.", "Without a doubt.", "Yes, definitely.", "Most likely.",
        "Yes.", "Signs point to yes.", "Reply hazy, try again.", "Ask again later.",
        "Better not tell you now.", "Cannot predict now.", "Don't count on it.",
        "My reply is no.", "Very doubtful.", "Absolutely not.", "Outlook not so good.",
    ]
    embed = discord.Embed(title="🎱 " + question[:200], description=f"**{random.choice(answers)}**", colour=COLOUR_FUN)
    await ctx.send(embed=embed)


@bot.hybrid_command(name="roll", aliases=["dice"])
async def roll(ctx: commands.Context, dice: str = "1d6") -> None:
    """Roll dice. Usage: !roll 2d20"""
    match = re.fullmatch(r"(\d{1,2})d(\d{1,3})", dice.lower().replace(" ", ""))
    if not match:
        await ctx.send(embed=err("Format is `NdM`, e.g. `1d6` or `2d20`."))
        return
    count, sides = int(match.group(1)), int(match.group(2))
    if not 1 <= count <= 20 or not 2 <= sides <= 1000:
        await ctx.send(embed=err("Keep it to 1–20 dice with 2–1000 sides."))
        return
    rolls = [random.randint(1, sides) for _ in range(count)]
    total = sum(rolls)
    desc = f"**{' + '.join(map(str, rolls))}** = **{total}**" if count > 1 else f"**{total}**"
    await ctx.send(embed=fun(desc, f"🎲 {dice}"))


@bot.hybrid_command(name="coinflip", aliases=["flip"])
async def coinflip(ctx: commands.Context) -> None:
    """Flip a coin."""
    await ctx.send(embed=fun(f"🪙 **{random.choice(['Heads', 'Tails'])}**"))


@bot.hybrid_command(name="choose", aliases=["pick"])
async def choose(ctx: commands.Context, *, options: str) -> None:
    """Pick between options. Usage: !choose pizza | burger | salad"""
    parts = [p.strip() for p in re.split(r"[|,]", options) if p.strip()]
    if len(parts) < 2:
        await ctx.send(embed=err("Separate options with `|`: `!choose A | B`"))
        return
    await ctx.send(embed=fun(f"👉 **{random.choice(parts)}**", "I choose..."))


@bot.hybrid_command(name="rps")
async def rps(ctx: commands.Context, choice: str) -> None:
    """Rock paper scissors. Usage: !rps rock"""
    c = choice.lower().rstrip("s")
    if c not in ("rock", "paper", "scissor"):
        c = {"r": "rock", "p": "paper", "s": "scissor"}.get(c, "")
    if not c:
        await ctx.send(embed=err("Choose `rock`, `paper` or `scissors`."))
        return
    bot_choice = random.choice(["rock", "paper", "scissor"])
    if bot_choice == c:
        verdict = "It's a tie! 🤝"
    elif (c, bot_choice) in {("rock", "scissor"), ("paper", "rock"), ("scissor", "paper")}:
        verdict = "You win! 🎉"
    else:
        verdict = "I win! 🤖"
    await ctx.send(embed=fun(f"You: **{c}**\nMe: **{bot_choice}**\n\n{verdict}", "✊✋✌️"))


JOKES = [
    "Why don't skeletons fight each other? They don't have the guts.",
    "I told my Wi-Fi we needed to talk. Now we have no connection.",
    "Why did the scarecrow win an award? He was outstanding in his field.",
    "I'm reading a book about anti-gravity. It's impossible to put down.",
    "Why do programmers prefer dark mode? Because light attracts bugs.",
    "What do you call a fake noodle? An impasta.",
    "I used to hate facial hair, but then it grew on me.",
    "Why did the coffee file a police report? It got mugged.",
    "What's a skeleton's least favourite instrument? The trom-bone.",
    "I only know 25 letters of the alphabet. I don't know y.",
]

DADJOKES = [
    "I'm afraid for the calendar. Its days are numbered.",
    "What do you call a factory that makes okay products? A satisfactory.",
    "Did you hear about the cheese factory exploding? There was nothing left but de-brie.",
    "I only have one child... named Kyle.",
    "Why can't your nose be 12 inches long? Because then it'd be a foot.",
    "I don't trust stairs. They're always up to something.",
]

QUOTES = [
    "“The secret of getting ahead is getting started.” — Mark Twain",
    "“It always seems impossible until it's done.” — Nelson Mandela",
    "“Whether you think you can or you can't, you're right.” — Henry Ford",
    "“Do or do not. There is no try.” — Yoda",
    "“Fall seven times, stand up eight.” — Japanese proverb",
    "“Simplicity is the soul of efficiency.” — Austin Freeman",
    "“The best way to predict the future is to invent it.” — Alan Kay",
]

FACTS = [
    "Honey never spoils — 3,000-year-old honey from Egyptian tombs is still edible.",
    "Octopuses have three hearts and blue blood.",
    "A day on Venus is longer than a year on Venus.",
    "Bananas are berries, but strawberries aren't.",
    "Sharks existed before trees did.",
    "The Eiffel Tower grows about 15 cm taller in summer from thermal expansion.",
    "Wombats produce cube-shaped droppings.",
    "There are more possible chess games than atoms in the observable universe.",
    "Sea otters hold hands while sleeping so they don't drift apart.",
    "A cloud can weigh over a million pounds.",
]

COMPLIMENTS = [
    "You're the human equivalent of a perfectly timed coffee.",
    "Your energy is genuinely contagious — in the good way.",
    "You make this server noticeably better just by being in it.",
    "If good vibes were a currency, you'd be rich beyond measure.",
    "You have excellent taste in Discord servers, clearly.",
    "Your brain is doing great work today.",
    "You're the reason people stay in this server.",
    "Nobody does it quite like you — and that's a compliment.",
]

ROASTS = [
    "You're the reason shampoo has instructions.",
    "You bring everyone so much joy... when you leave the room.",
    "Your keyboard must hate you for how you type.",
    "You're not the dumbest person in the room, but better hope they don't leave.",
    "You have the confidence of someone who's never been checked.",
    "If laziness were an Olympic sport, you'd finish fourth and be proud of it.",
    "You're proof that training doesn't always stick.",
    "Your opinions are like your Wi-Fi — mostly noise, sometimes a signal.",
]

RIDDLES = [
    ("I speak without a mouth and hear without ears. I have no body, but I come alive with wind. What am I?", "an echo"),
    ("The more you take, the more you leave behind. What am I?", "footsteps"),
    ("I have keys but no locks, space but no room. What am I?", "a keyboard"),
    ("What has a head, a tail, but no body?", "a coin"),
    ("What gets wetter the more it dries?", "a towel"),
    ("I'm tall when I'm young and short when I'm old. What am I?", "a candle"),
    ("What can travel around the world while staying in a corner?", "a stamp"),
]

FORTUNES = [
    "A golden opportunity is closer than it looks.",
    "Say yes to the thing you keep almost doing.",
    "Your next upload is going to do numbers.",
    "Someone you haven't spoken to in a while will surprise you.",
    "Good things come to those who post consistently.",
    "Expect a small win in the next 48 hours.",
    "The answer you've been circling is the obvious one.",
    "Sleep earlier tonight. It'll fix more than you think.",
]


@bot.hybrid_command(name="joke")
async def joke(ctx: commands.Context) -> None:
    """Tell a random joke."""
    await ctx.send(embed=fun(random.choice(JOKES), "😂"))


@bot.hybrid_command(name="dadjoke")
async def dadjoke(ctx: commands.Context) -> None:
    """A painfully dad-tier joke."""
    await ctx.send(embed=fun(random.choice(DADJOKES), "👨 Joke"))


@bot.hybrid_command(name="quote")
async def quote(ctx: commands.Context) -> None:
    """Random motivational quote."""
    await ctx.send(embed=fun(random.choice(QUOTES), "💬 Quote"))


@bot.hybrid_command(name="fact")
async def fact(ctx: commands.Context) -> None:
    """Random useless fact."""
    await ctx.send(embed=fun(random.choice(FACTS), "🧠 Fact"))


@bot.hybrid_command(name="compliment")
async def compliment(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """Compliment someone."""
    target = member or ctx.author
    await ctx.send(embed=fun(f"{target.mention} {random.choice(COMPLIMENTS)}", "💐"))


@bot.hybrid_command(name="roast")
async def roast(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """Playfully roast someone."""
    target = member or ctx.author
    await ctx.send(embed=fun(f"{target.mention} {random.choice(ROASTS)}", "🔥"))


@bot.hybrid_command(name="ship")
async def ship(ctx: commands.Context, first: str, second: Optional[str] = None) -> None:
    """Ship two users. Usage: !ship @a @b"""
    a = first
    b = second or str(ctx.author)
    percent = seed("ship", a, b) % 101
    bar = "█" * (percent // 10) + "░" * (10 - percent // 10)
    verdict = "Perfect match 💞" if percent > 85 else "Could work 👀" if percent > 60 else \
              "Mild vibes 😐" if percent > 35 else "Run 🏃"
    await ctx.send(embed=fun(f"{a} ❤️ {b}\n`{bar}` **{percent}%**\n{verdict}", "💘 Ship"))


@bot.hybrid_command(name="rate")
async def rate(ctx: commands.Context, *, thing: str) -> None:
    """Rate anything out of 10."""
    score = seed("rate", thing) % 11
    await ctx.send(embed=fun(f"**{thing}** → **{score}/10**\n" + "⭐" * score, "📊 Rating"))


@bot.hybrid_command(name="iq")
async def iq(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """Totally scientific IQ test."""
    target = member or ctx.author
    await ctx.send(embed=fun(f"🧠 **{target.display_name}**'s IQ: **{60 + seed('iq', target.id) % 85}**", "IQ"))


@bot.command(name="gayrate", aliases=["gay"])
async def gayrate(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """Silly 0-100 metric. All in good fun."""
    target = member or ctx.author
    await ctx.send(embed=fun(f"🌈 **{target.display_name}** is **{seed('g', target.id) % 101}%** today.", "🌈"))


@bot.hybrid_command(name="reverse")
async def reverse(ctx: commands.Context, *, text: str) -> None:
    """Reverse your text."""
    await ctx.send(embed=fun(f"`{text[::-1][:1900]}`"))


@bot.hybrid_command(name="mock")
async def mock(ctx: commands.Context, *, text: str) -> None:
    """sPoNgEbOb-ify your text."""
    out = "".join(c.upper() if i % 2 else c.lower() for i, c in enumerate(text))
    await ctx.send(embed=fun(f"`{out[:1900]}`"))


@bot.hybrid_command(name="emojify")
async def emojify(ctx: commands.Context, *, text: str) -> None:
    """Turn text into regional-indicator emoji letters."""
    out = []
    for ch in text.lower()[:120]:
        if "a" <= ch <= "z":
            out.append(chr(0x1F1E6 + ord(ch) - ord("a")))
        elif ch == " ":
            out.append("  ")
        else:
            out.append(ch)
    await ctx.send(" ".join(out))


@bot.hybrid_command(name="clap")
async def clap(ctx: commands.Context, *, text: str) -> None:
    """Add 👏 between words."""
    await ctx.send(" 👏 ".join(text.split())[:1900])


@bot.hybrid_command(name="scream")
async def scream(ctx: commands.Context, *, text: str) -> None:
    """YELL YOUR TEXT."""
    await ctx.send(embed=fun(f"**{text.upper()}!!!**"))


@bot.hybrid_command(name="spoiler")
async def spoiler(ctx: commands.Context, *, text: str) -> None:
    """Hide text behind a spoiler tag."""
    await ctx.send(f"||{text[:1900]}||")


@bot.hybrid_command(name="hug")
async def hug(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """Hug someone."""
    target = member or ctx.author
    await ctx.send(embed=fun(f"🤗 **{ctx.author.display_name}** hugs **{target.display_name}**!"))


@bot.hybrid_command(name="pat")
async def pat(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """Pat someone on the head."""
    target = member or ctx.author
    await ctx.send(embed=fun(f"👋 **{ctx.author.display_name}** pats **{target.display_name}**."))


@bot.hybrid_command(name="slap")
async def slap(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """Slap someone with a large fish."""
    target = member or ctx.author
    await ctx.send(embed=fun(f"🐟 **{ctx.author.display_name}** slaps **{target.display_name}** with a trout."))


@bot.hybrid_command(name="highfive")
async def highfive(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """High five someone."""
    target = member or ctx.author
    await ctx.send(embed=fun(f"🙌 **{ctx.author.display_name}** high-fives **{target.display_name}**!"))


@bot.hybrid_command(name="slots")
async def slots(ctx: commands.Context) -> None:
    """Spin the slot machine."""
    symbols = ["🍒", "🍋", "🔔", "⭐", "💎", "7️⃣"]
    result = [random.choice(symbols) for _ in range(3)]
    if len(set(result)) == 1:
        verdict = "🎉 JACKPOT!"
    elif len(set(result)) == 2:
        verdict = "✨ Two of a kind!"
    else:
        verdict = "💸 No luck."
    await ctx.send(embed=fun(f"{' | '.join(result)}\n\n{verdict}", "🎰 Slots"))


@bot.hybrid_command(name="trivia")
async def trivia(ctx: commands.Context) -> None:
    """Answer a trivia question within 15 seconds."""
    questions = [
        ("What planet is known as the Red Planet?", "mars"),
        ("How many continents are there?", "7"),
        ("What is the largest ocean on Earth?", "pacific"),
        ("Who painted the Mona Lisa?", "da vinci"),
        ("What is the chemical symbol for gold?", "au"),
        ("How many sides does a hexagon have?", "6"),
        ("What year did the first YouTube video go up?", "2005"),
        ("What is the capital of Japan?", "tokyo"),
    ]
    question, answer = random.choice(questions)
    await ctx.send(embed=info(f"**{question}**\nYou have 15 seconds.", "❓ Trivia"))

    def check(m: discord.Message) -> bool:
        return m.channel == ctx.channel and not m.author.bot

    try:
        msg = await bot.wait_for("message", timeout=15.0, check=check)
    except asyncio.TimeoutError:
        await ctx.send(embed=err(f"⏰ Time's up! The answer was **{answer}**."))
        return
    if answer in msg.content.lower():
        await msg.reply(embed=ok("✅ Correct!", "🎉"))
    else:
        await msg.reply(embed=err(f"❌ Not quite. The answer was **{answer}**."))


@bot.hybrid_command(name="riddle")
async def riddle(ctx: commands.Context) -> None:
    """Give a riddle with the answer hidden in a spoiler."""
    q, a = random.choice(RIDDLES)
    await ctx.send(embed=fun(f"{q}\n\nAnswer: ||{a}||", "🧩 Riddle"))


@bot.hybrid_command(name="fortune")
async def fortune(ctx: commands.Context) -> None:
    """Open a fortune cookie."""
    await ctx.send(embed=fun(f"🥠 {random.choice(FORTUNES)}", "Fortune"))


@bot.hybrid_command(name="numberbetween", aliases=["numguess"])
async def numberbetween(ctx: commands.Context, low: int = 1, high: int = 10) -> None:
    """Guess a number between two values in 10 seconds."""
    if low > high:
        low, high = high, low
    if high - low > 1000:
        await ctx.send(embed=err("Keep the range under 1000."))
        return
    secret = random.randint(low, high)
    await ctx.send(embed=info(f"I picked a number between **{low}** and **{high}**. Guess it (10s)!", "🔢"))

    def check(m: discord.Message) -> bool:
        return m.channel == ctx.channel and not m.author.bot

    try:
        msg = await bot.wait_for("message", timeout=10.0, check=check)
    except asyncio.TimeoutError:
        await ctx.send(embed=err(f"⏰ Time's up — it was **{secret}**."))
        return
    try:
        guess = int(msg.content.strip())
    except ValueError:
        await ctx.send(embed=err(f"Not a number. It was **{secret}**."))
        return
    if guess == secret:
        await msg.reply(embed=ok(f"🎯 Correct! It was **{secret}**."))
    else:
        await msg.reply(embed=err(f"Nope — it was **{secret}**."))


@bot.command(name="bofh", aliases=["excuse"])
async def bofh(ctx: commands.Context) -> None:
    """Random tech excuse."""
    excuses = [
        "Cosmic rays flipped a bit. Nothing we can do.",
        "It works on my machine, so it's a you problem.",
        "That's a known issue with the version you're not on.",
        "The server was rebooted by the cleaning staff.",
        "DNS. It's always DNS.",
        "Someone pushed directly to main.",
        "The cache is angry. Give it 20 minutes.",
        "It's not a bug, it's an undocumented feature.",
    ]
    await ctx.send(embed=fun(random.choice(excuses), "🧑‍💻 Excuse"))


@bot.hybrid_command(name="owo")
async def owo(ctx: commands.Context, *, text: str = "hello") -> None:
    """owo-ify text."""
    table = str.maketrans({"l": "w", "r": "w", "L": "W", "R": "W"})
    await ctx.send(embed=fun(f"{text.translate(table)} owo"))


@bot.hybrid_command(name="tableflip")
async def tableflip(ctx: commands.Context) -> None:
    """(╯°□°）╯︵ ┻━┻"""
    await ctx.send("(╯°□°）╯︵ ┻━┻")


@bot.hybrid_command(name="unflip")
async def unflip(ctx: commands.Context) -> None:
    """┬─┬ ノ( ゜-゜ノ)"""
    await ctx.send("┬─┬ ノ( ゜-゜ノ)")


@bot.hybrid_command(name="lenny")
async def lenny(ctx: commands.Context) -> None:
    """( ͡° ͜ʖ ͡°)"""
    await ctx.send("( ͡° ͜ʖ ͡°)")


@bot.hybrid_command(name="vibecheck")
async def vibecheck(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """Check someone's vibes."""
    target = member or ctx.author
    score = seed("vibe", target.id) % 101
    verdict = "immaculate ✨" if score > 80 else "solid 😎" if score > 50 else "concerning 😐" if score > 25 else "failed 💀"
    await ctx.send(embed=fun(f"**{target.display_name}**'s vibe: **{score}/100** — {verdict}", "🎧 Vibe check"))


# ===========================================================================
# 5. HANDLE WATCHER  ->  DM the owner when @themasteroogway_ is mentioned
# ===========================================================================

def _core(handle: str) -> str:
    return re.sub(r"[^a-z0-9]", "", handle.lower())


def _compile(handle: str) -> Optional[re.Pattern[str]]:
    letters = _core(handle)
    if not letters:
        return None
    body = r"[\W_]{0,3}".join(re.escape(c) for c in letters)
    return re.compile(rf"@?{body}", re.IGNORECASE)


WATCH_PATTERN = _compile(WATCH_HANDLE)
_last_notify: dict[int, float] = {}


def find_mentions(text: str) -> list[str]:
    if WATCH_PATTERN is None:
        return []
    return [m.group(0) for m in WATCH_PATTERN.finditer(text)]


@bot.hybrid_command(name="notify")
async def notify(ctx: commands.Context, *, text: Optional[str] = None) -> None:
    """DM the owner when your message contains @themasteroogway_."""
    if not text:
        await ctx.send(embed=info(
            f"**Usage:** `{PREFIX}notify <your message>`\n"
            f"**Example:** `{PREFIX}notify new upload from {WATCH_HANDLE}`\n"
            f"A DM is only sent if the message contains the handle."
        ))
        return

    hits = find_mentions(text)
    if not hits:
        await ctx.send(embed=err(f"Nothing sent — that didn't contain `{WATCH_HANDLE}`."))
        return

    now = time.monotonic()
    last = _last_notify.get(ctx.author.id, 0.0)
    if now - last < NOTIFY_COOLDOWN:
        await ctx.send(embed=err(f"Slow down — try again in {int(NOTIFY_COOLDOWN - (now - last))}s."))
        return
    _last_notify[ctx.author.id] = now

    owner = await get_owner()
    if owner is None:
        await ctx.send(embed=err("Owner isn't configured (set `OWNER_ID`)."))
        return

    embed = discord.Embed(
        title=f"New {WATCH_HANDLE} mention",
        description=(
            f"**User:** {ctx.author} (`{ctx.author.id}`)\n"
            f"**Text:** {text[:1500]}\n"
            f"**Matched:** {', '.join(f'`{h}`' for h in hits)}"
        ),
        colour=COLOUR_FUN,
    )
    try:
        await owner.send(embed=embed)
    except discord.Forbidden:
        await ctx.send(embed=err("I can't DM the owner — their DMs are closed."))
        if ctx.guild:
            await log_action(ctx.guild, f"Unsent notify from {ctx.author}: {text}")
        return
    try:
        if ctx.message is not None:
            await ctx.message.add_reaction("📩")
    except Exception:
        pass
    await ctx.send(embed=ok("Sent to the owner's DMs 📩"))


@bot.hybrid_command(name="watched")
async def watched(ctx: commands.Context) -> None:
    """Show which handle triggers a DM."""
    await ctx.send(embed=info(f"Watching for: `{WATCH_HANDLE}`\nAny spelling works — "
                              f"`@The Master Oogway`, `themasteroogway_`, full channel URLs."))


# ===========================================================================
# 6. GIVEAWAYS
# ===========================================================================

@dataclass
class Giveaway:
    message_id: int
    channel_id: int
    prize: str
    winner_count: int
    ends_at: float
    host_id: int
    entrants: set[int] = field(default_factory=set)
    ended: bool = False
    winners: list[int] = field(default_factory=list)


GIVEAWAYS: dict[int, Giveaway] = {}


def gw_embed(gw: Giveaway) -> discord.Embed:
    embed = discord.Embed(
        title=f"🎉 {gw.prize}",
        description=(
            "Press **Enter** below for a chance to win!\n"
            "Press it again to leave.\n\n"
            f"**Winners:** {gw.winner_count}\n"
            f"**Entries:** {len(gw.entrants)}\n"
            f"**Ends:** <t:{int(gw.ends_at)}:R> (<t:{int(gw.ends_at)}:f>)"
        ),
        colour=COLOUR_FUN,
    )
    embed.set_footer(text=f"Hosted by {gw.host_id} • Giveaway ID {gw.message_id}")
    return embed


def gw_ended_embed(gw: Giveaway) -> discord.Embed:
    if gw.winners:
        desc = "**Winners:** " + ", ".join(f"<@{w}>" for w in gw.winners)
    else:
        desc = "**Winners:** none — nobody entered. 😢"
    embed = discord.Embed(
        title=f"🎉 {gw.prize} — ENDED",
        description=f"{desc}\n\n**Entries:** {len(gw.entrants)}",
        colour=COLOUR_OK if gw.winners else COLOUR_ERR,
    )
    embed.set_footer(text=f"Giveaway ID {gw.message_id}")
    return embed


async def end_giveaway(gw: Giveaway) -> None:
    """Close a giveaway, edit its message and announce the winners."""
    if gw.ended:
        return
    gw.ended = True

    channel = bot.get_channel(gw.channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(gw.channel_id)
        except Exception:
            return

    entrants = [uid for uid in gw.entrants]
    if entrants and gw.winner_count > 0:
        gw.winners = random.sample(entrants, min(gw.winner_count, len(entrants)))

    try:
        message = await channel.fetch_message(gw.message_id)  # type: ignore[union-attr]
        await message.edit(embed=gw_ended_embed(gw), view=None)
    except Exception:
        pass

    if gw.winners:
        try:
            await channel.send(  # type: ignore[union-attr]
                content=" ".join(f"<@{w}>" for w in gw.winners),
                embed=ok(f"You won **{gw.prize}**! Contact the host to claim it.", "🎊 Winner"),
                allowed_mentions=discord.AllowedMentions(users=True),
            )
        except Exception:
            pass

    save_data()  # keep the finished result for !greroll after a restart


async def _gw_timer(gw: Giveaway) -> None:
    delay = max(0.0, gw.ends_at - time.time())
    try:
        await asyncio.sleep(delay)
        await end_giveaway(gw)
    except asyncio.CancelledError:
        pass


class GiveawayView(discord.ui.View):
    """Persistent enter button (survives restarts)."""

    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(label="Enter", emoji="🎉", style=discord.ButtonStyle.success, custom_id="gw:enter")
    async def enter(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        gw = GIVEAWAYS.get(interaction.message.id) if interaction.message else None
        if gw is None:
            await interaction.response.send_message("This giveaway is no longer tracked.", ephemeral=True)
            return
        if gw.ended:
            await interaction.response.send_message("This giveaway has already ended.", ephemeral=True)
            return

        if interaction.user.id in gw.entrants:
            gw.entrants.discard(interaction.user.id)
            await interaction.response.send_message("You left the giveaway.", ephemeral=True)
        else:
            gw.entrants.add(interaction.user.id)
            await interaction.response.send_message(
                f"You're in! Total entries: **{len(gw.entrants)}**", ephemeral=True
            )
        mark_dirty()  # flushed within a few seconds
        try:
            await interaction.message.edit(embed=gw_embed(gw))
        except Exception:
            pass


@bot.hybrid_command(name="gstart", aliases=["giveaway"], usage="<time> <winners> <prize>")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def gstart(ctx: commands.Context, duration: str, winners: int, *, prize: str) -> None:
    """Start a giveaway. Usage: !gstart 10m 1 Nitro Classic"""
    seconds = parse_duration(duration)
    if seconds < 5:
        await ctx.send(embed=err("Duration must be at least 5 seconds — e.g. `30s`, `10m`, `2h`, `1d`."))
        return
    if seconds > 30 * 86400:
        await ctx.send(embed=err("Keep giveaways under 30 days."))
        return

    winners = max(1, min(winners, 50))
    gw = Giveaway(
        message_id=0,
        channel_id=ctx.channel.id,
        prize=prize[:200],
        winner_count=winners,
        ends_at=time.time() + seconds,
        host_id=ctx.author.id,
    )
    msg = await ctx.send(embed=gw_embed(gw), view=GiveawayView())
    gw.message_id = msg.id
    GIVEAWAYS[msg.id] = gw
    save_data()
    asyncio.create_task(_gw_timer(gw))

    await ctx.send(
        embed=ok(
            f"Giveaway for **{prize}** started in {ctx.channel.mention}.\n"
            f"Ends in **{fmt_duration(seconds)}** • ID `{msg.id}`",
            "🎉 Giveaway started",
        )
    )


@bot.hybrid_command(name="gend", aliases=["giveawayend"])
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def gend(ctx: commands.Context, message_id: Optional[int] = None) -> None:
    """End a giveaway early. Usage: !gend 1234567890 (or !gend for the newest one)"""
    gw = _find_giveaway(ctx, message_id)
    if gw is None:
        await ctx.send(embed=err("No active giveaway found here. Pass the giveaway message ID."))
        return
    if gw.ended:
        await ctx.send(embed=err("That giveaway has already ended."))
        return
    await end_giveaway(gw)
    await ctx.send(embed=ok(f"Ended **{gw.prize}** — {len(gw.winners)} winner(s) picked."))


@bot.hybrid_command(name="greroll", aliases=["giveawayreroll"])
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def greroll(ctx: commands.Context, message_id: Optional[int] = None) -> None:
    """Pick new winners for a finished giveaway. Usage: !greroll 1234567890"""
    gw = _find_giveaway(ctx, message_id)
    if gw is None:
        await ctx.send(embed=err("Giveaway not found. Pass the message ID."))
        return
    if not gw.ended:
        await ctx.send(embed=err("That giveaway is still running — use `!gend` first."))
        return

    pool = [uid for uid in gw.entrants if uid not in gw.winners]
    if not pool:
        pool = list(gw.entrants)
    if not pool:
        await ctx.send(embed=err("Nobody entered that giveaway."))
        return

    picks = random.sample(pool, min(gw.winner_count, len(pool)))
    gw.winners = picks
    save_data()
    channel = bot.get_channel(gw.channel_id) or ctx.channel
    await channel.send(  # type: ignore[union-attr]
        content=" ".join(f"<@{w}>" for w in picks),
        embed=ok(f"Rerolled! New winner(s) for **{gw.prize}**.", "🔄 Reroll"),
        allowed_mentions=discord.AllowedMentions(users=True),
    )


def _find_giveaway(ctx: commands.Context, message_id: Optional[int]) -> Optional[Giveaway]:
    if message_id:
        return GIVEAWAYS.get(message_id)
    for gw in GIVEAWAYS.values():
        if gw.channel_id == ctx.channel.id and not gw.ended:
            return gw
    for gw in GIVEAWAYS.values():
        if gw.channel_id == ctx.channel.id:
            return gw
    return None


@bot.hybrid_command(name="gentries", aliases=["glist"])
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def gentries(ctx: commands.Context, message_id: Optional[int] = None) -> None:
    """List who entered a giveaway (staff only)."""
    gw = _find_giveaway(ctx, message_id)
    if gw is None:
        await ctx.send(embed=err("Giveaway not found."))
        return
    if not gw.entrants:
        await ctx.send(embed=info(f"**{gw.prize}** has no entries yet."))
        return
    names = ", ".join(f"<@{uid}>" for uid in list(gw.entrants)[:40])
    await ctx.send(embed=info(f"Entries ({len(gw.entrants)}):\n{names}", f"🎉 {gw.prize}"))


# ===========================================================================
# 7. TICKETS
# ===========================================================================

TICKET_MARKER = "ticket-owner:"
TRANSCRIPT_DIR: str = os.getenv("TRANSCRIPT_DIR", "transcripts")
MAX_TICKET_HISTORY = 100


@dataclass
class Ticket:
    channel_id: int
    guild_id: int
    owner_id: int
    opened_at: float
    claimed_by: int = 0
    status: str = "open"          # "open" or "closed"
    closed_at: float = 0.0
    closed_by: int = 0


TICKETS: dict[int, Ticket] = {}    # keyed by channel id


def ticket_owner_id(channel: discord.abc.GuildChannel) -> Optional[int]:
    """Read the opener's ID from the channel topic (survives restarts on its own)."""
    topic = getattr(channel, "topic", None) or ""
    match = re.search(rf"{TICKET_MARKER}(\d+)", topic)
    return int(match.group(1)) if match else None


def open_ticket_count(guild_id: Optional[int] = None) -> int:
    return sum(
        1 for t in TICKETS.values()
        if t.status == "open" and (guild_id is None or t.guild_id == guild_id)
    )


async def save_transcript(channel: discord.TextChannel, owner_id: Optional[int]) -> Optional[str]:
    """Write the conversation to a .txt file before the channel is deleted."""
    try:
        os.makedirs(TRANSCRIPT_DIR, exist_ok=True)
        lines = [
            f"Transcript for #{channel.name}",
            f"Server: {channel.guild.name} ({channel.guild.id})",
            f"Channel ID: {channel.id}",
            f"Opened by: {owner_id}",
            f"Closed: {discord.utils.utcnow():%Y-%m-%d %H:%M:%S} UTC",
            "-" * 60,
        ]
        count = 0
        async for msg in channel.history(limit=1000, oldest_first=True):
            stamp = msg.created_at.strftime("%Y-%m-%d %H:%M:%S")
            body = msg.content or ""
            if msg.attachments:
                body += " " + " ".join(a.url for a in msg.attachments)
            if msg.embeds and not body:
                body = "[embed]"
            lines.append(f"[{stamp}] {msg.author}: {body}")
            count += 1
        lines.append("-" * 60)
        lines.append(f"{count} message(s)")

        path = os.path.join(
            TRANSCRIPT_DIR, f"{channel.name}-{int(time.time())}.txt"
        )
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
        print(f"Transcript saved: {path}")
        return path
    except Exception as exc:
        print(f"Could not write transcript: {exc}")
        return None


async def close_ticket(
    channel: discord.TextChannel,
    closed_by: discord.abc.User,
    announce: bool = True,
) -> str:
    """Close a ticket: transcript, mark the record closed, tell the log, delete the channel."""
    ticket = TICKETS.get(channel.id)
    owner_id = ticket.owner_id if ticket else ticket_owner_id(channel)

    path = await save_transcript(channel, owner_id)

    if ticket is None:
        ticket = Ticket(
            channel_id=channel.id,
            guild_id=channel.guild.id,
            owner_id=owner_id or 0,
            opened_at=channel.created_at.timestamp(),
        )
        TICKETS[channel.id] = ticket
    ticket.status = "closed"
    ticket.closed_at = time.time()
    ticket.closed_by = closed_by.id
    save_data()

    # Drop the transcript into the log channel if one is configured
    if LOG_CHANNEL_ID and path:
        log_channel = channel.guild.get_channel(LOG_CHANNEL_ID)
        if log_channel is not None:
            try:
                await log_channel.send(
                    embed=info(
                        f"**Ticket:** #{channel.name}\n"
                        f"**Opened by:** <@{owner_id}>\n"
                        f"**Closed by:** {closed_by.mention}",
                        "📄 Ticket closed",
                    ),
                    file=discord.File(path),
                )
            except Exception as exc:
                print(f"Could not send transcript to log channel: {exc}")

    await log_action(channel.guild, f"Ticket #{channel.name} closed by {closed_by}")

    if announce and isinstance(channel, discord.TextChannel):
        try:
            await channel.send(embed=ok("🔒 Deleting this channel in 5 seconds..."))
        except Exception:
            pass
        await asyncio.sleep(5)

    try:
        await channel.delete(reason=f"Ticket closed by {closed_by}")
    except Exception:
        pass
    return path or ""


async def reconcile_tickets() -> None:
    """Re-sync the ticket registry with what actually exists in Discord.

    Runs on every login, so tickets survive restarts even if botdata.json is
    lost or was never written.
    """
    live: set[int] = set()
    added = 0
    for guild in bot.guilds:
        for channel in guild.text_channels:
            owner = ticket_owner_id(channel)
            if owner is None:
                continue
            live.add(channel.id)
            if channel.id not in TICKETS:
                TICKETS[channel.id] = Ticket(
                    channel_id=channel.id,
                    guild_id=guild.id,
                    owner_id=owner,
                    opened_at=channel.created_at.timestamp(),
                )
                added += 1

    # Any ticket whose channel disappeared is considered closed
    orphans = 0
    for ticket in TICKETS.values():
        if ticket.status == "open" and ticket.channel_id not in live:
            ticket.status = "closed"
            ticket.closed_at = ticket.closed_at or time.time()
            orphans += 1

    # Keep only the most recent closed records
    closed = sorted((t for t in TICKETS.values() if t.status == "closed"),
                    key=lambda t: t.closed_at, reverse=True)
    for old in closed[MAX_TICKET_HISTORY:]:
        TICKETS.pop(old.channel_id, None)

    if added or orphans:
        print(f"Ticket reconciliation: +{added} recovered, {orphans} marked closed.")
    print(f"Open tickets: {open_ticket_count()}")
    save_data()


class TicketCloseView(discord.ui.View):
    """Persistent close button shown inside a ticket channel."""

    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(label="Close ticket", emoji="🔒", style=discord.ButtonStyle.danger, custom_id="ticket:close")
    async def close(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message("Not a ticket channel.", ephemeral=True)
            return

        owner_id = ticket_owner_id(channel)
        is_owner = owner_id is not None and interaction.user.id == owner_id
        is_staff = bool(getattr(interaction.user.guild_permissions, "manage_channels", False))
        if not (is_owner or is_staff):
            await interaction.response.send_message("Only the ticket opener or staff can close this.", ephemeral=True)
            return

        await interaction.response.send_message("🔒 Closed — saving transcript and deleting in 5 seconds...")
        await close_ticket(channel, interaction.user, announce=False)


class TicketPanelView(discord.ui.View):
    """Persistent 'Open a ticket' button."""

    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(label="Open a ticket", emoji="📩", style=discord.ButtonStyle.primary, custom_id="ticket:open")
    async def open_ticket(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message("Tickets only work in a server.", ephemeral=True)
            return

        # One open ticket per person
        for ch in guild.text_channels:
            if ticket_owner_id(ch) == interaction.user.id:
                await interaction.response.send_message(
                    f"You already have a ticket open: {ch.mention}", ephemeral=True
                )
                return

        overwrites: dict = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            interaction.user: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True,
                attach_files=True, embed_links=True,
            ),
        }
        if guild.me is not None:
            overwrites[guild.me] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True,
                manage_channels=True, attach_files=True, embed_links=True,
            )
        support_role = guild.get_role(SUPPORT_ROLE_ID) if SUPPORT_ROLE_ID else None
        if support_role is not None:
            overwrites[support_role] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True,
                attach_files=True, embed_links=True,
            )

        category = guild.get_channel(TICKET_CATEGORY_ID) if TICKET_CATEGORY_ID else None
        name = re.sub(r"[^a-z0-9-]", "", interaction.user.name.lower().replace(" ", "-"))[:20] or "user"

        try:
            channel = await guild.create_text_channel(
                f"ticket-{name}",
                overwrites=overwrites,
                category=category,  # type: ignore[arg-type]
                topic=f"{TICKET_MARKER}{interaction.user.id}",
                reason=f"Ticket opened by {interaction.user}",
            )
        except discord.Forbidden:
            await interaction.response.send_message(
                "I need **Manage Channels** to create tickets.", ephemeral=True
            )
            return

        # Persist the ticket record immediately, so a crash can't lose it
        TICKETS[channel.id] = Ticket(
            channel_id=channel.id,
            guild_id=guild.id,
            owner_id=interaction.user.id,
            opened_at=time.time(),
        )
        save_data()

        ping = interaction.user.mention + (f" <@&{SUPPORT_ROLE_ID}>" if support_role else "")
        await channel.send(
            content=ping,
            embed=info(
                f"Hey {interaction.user.mention}, thanks for reaching out!\n"
                "Describe your issue and a staff member will be with you shortly.\n\n"
                "Press **Close ticket** when you're done.",
                "📩 Support ticket",
            ),
            view=TicketCloseView(),
            allowed_mentions=discord.AllowedMentions(users=True, roles=bool(support_role)),
        )
        await interaction.response.send_message(f"Your ticket is open: {channel.mention}", ephemeral=True)
        await log_action(guild, f"{interaction.user} opened ticket {channel.mention} ({open_ticket_count(guild.id)} open now)")


@bot.hybrid_command(name="ticketpanel", aliases=["tpanel", "ticket"])
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
@commands.bot_has_permissions(manage_channels=True)
async def ticketpanel(ctx: commands.Context) -> None:
    """Post the 'Open a ticket' panel in this channel."""
    embed = discord.Embed(
        title="📩 Support tickets",
        description=(
            "Need help? Press the button below and a **private channel** will be "
            "created just for you and the staff team.\n\n"
            "• One ticket per person at a time\n"
            "• Only you and staff can see it\n"
            "• Press **Close ticket** inside to finish"
        ),
        colour=COLOUR_INFO,
    )
    await ctx.send(embed=embed, view=TicketPanelView())
    await ctx.send(embed=ok("Ticket panel posted."), delete_after=5)


@bot.hybrid_command(name="tclose", aliases=["closeticket"])
@commands.guild_only()
async def tclose(ctx: commands.Context) -> None:
    """Close the current ticket channel (saves a transcript first)."""
    owner_id = ticket_owner_id(ctx.channel)
    is_owner = owner_id is not None and ctx.author.id == owner_id
    is_staff = bool(getattr(ctx.author.guild_permissions, "manage_channels", False))
    if not (is_owner or is_staff):
        await ctx.send(embed=err("Only the ticket opener or staff can close this ticket."))
        return
    await close_ticket(ctx.channel, ctx.author)


@bot.hybrid_command(name="tlist", aliases=["tickets"])
@commands.guild_only()
@commands.has_permissions(manage_channels=True)
async def tlist(ctx: commands.Context) -> None:
    """List every open ticket on this server (staff only)."""
    open_tickets = [t for t in TICKETS.values() if t.status == "open" and t.guild_id == ctx.guild.id]
    if not open_tickets:
        await ctx.send(embed=info("No open tickets right now.", "🎫 Tickets"))
        return

    lines = []
    for t in sorted(open_tickets, key=lambda t: t.opened_at)[:25]:
        channel = ctx.guild.get_channel(t.channel_id)
        where = channel.mention if channel else f"`deleted` ({t.channel_id})"
        claimed = f"<@{t.claimed_by}>" if t.claimed_by else "unclaimed"
        age = fmt_duration(time.time() - t.opened_at)
        lines.append(f"{where} — <@{t.owner_id}> • {age} • {claimed}")

    embed = discord.Embed(
        title=f"🎫 Open tickets ({len(open_tickets)})",
        description="\n".join(lines)[:4000],
        colour=COLOUR_INFO,
    )
    closed = sum(1 for t in TICKETS.values() if t.status == "closed")
    embed.set_footer(text=f"{closed} closed ticket(s) in history • survives restarts")
    await ctx.send(embed=embed)


@bot.hybrid_command(name="tclaim")
@commands.guild_only()
@commands.has_permissions(manage_channels=True)
async def tclaim(ctx: commands.Context) -> None:
    """Claim the current ticket so others know you're handling it."""
    if ticket_owner_id(ctx.channel) is None:
        await ctx.send(embed=err("This isn't a ticket channel."))
        return
    ticket = TICKETS.get(ctx.channel.id)
    if ticket is None:
        ticket = Ticket(
            channel_id=ctx.channel.id, guild_id=ctx.guild.id,
            owner_id=ticket_owner_id(ctx.channel) or 0,
            opened_at=ctx.channel.created_at.timestamp(),
        )
        TICKETS[ctx.channel.id] = ticket
    if ticket.claimed_by == ctx.author.id:
        await ctx.send(embed=err("You already claimed this ticket."))
        return
    ticket.claimed_by = ctx.author.id
    save_data()
    await ctx.send(embed=ok(f"{ctx.author.mention} is handling this ticket.", "🎯 Claimed"))


@bot.hybrid_command(name="tadd")
@commands.guild_only()
@commands.has_permissions(manage_channels=True)
async def tadd(ctx: commands.Context, member: discord.Member) -> None:
    """Add a user to the current ticket."""
    if ticket_owner_id(ctx.channel) is None:
        await ctx.send(embed=err("This isn't a ticket channel."))
        return
    await ctx.channel.set_permissions(
        member, view_channel=True, send_messages=True, read_message_history=True, attach_files=True
    )
    await ctx.send(embed=ok(f"Added {member.mention} to this ticket."))


@bot.hybrid_command(name="tremove")
@commands.guild_only()
@commands.has_permissions(manage_channels=True)
async def tremove(ctx: commands.Context, member: discord.Member) -> None:
    """Remove a user from the current ticket."""
    if ticket_owner_id(ctx.channel) is None:
        await ctx.send(embed=err("This isn't a ticket channel."))
        return
    await ctx.channel.set_permissions(member, overwrite=None)
    await ctx.send(embed=ok(f"Removed {member.mention} from this ticket."))


# ===========================================================================
# 7b. EXTRA COMMAND GROUPS  (hybrid groups: !fun pun  AND  /fun pun)
# ===========================================================================
#
# Why groups: Discord allows 100 top-level slash commands. The bot already uses
# 93, so each new group is 1 slot and holds up to 25 subcommands.

ECONOMY: dict[str, dict] = {}   # user_id -> {"bal": int, "daily": ts, "work": ts, "rob": ts}
ECO_START = 100                 # starting balance for new users
ECO_DAILY = 250
ECO_DAILY_COOLDOWN = 24 * 3600
ECO_WORK_COOLDOWN = 3600
ECO_ROB_COOLDOWN = 300


ECO_DEFAULTS: dict = {
    "bal": ECO_START,
    "daily": 0.0, "weekly": 0.0, "work": 0.0, "rob": 0.0,
    # lifetime stats, shown by !eco profile
    "earned": 0, "gambles": 0, "gamble_wins": 0, "robs": 0, "rob_wins": 0,
}


def _eco(user_id: int) -> dict:
    key = str(user_id)
    wallet = ECONOMY.get(key)
    if wallet is None:
        ECONOMY[key] = dict(ECO_DEFAULTS)
        return ECONOMY[key]
    # migrate wallets saved before the stats existed
    for field, default in ECO_DEFAULTS.items():
        wallet.setdefault(field, default)
    return wallet


def _coins(n: int) -> str:
    return f"🪙 **{n:,}**"


@bot.hybrid_group(name="fun", description="Extra fun commands", invoke_without_command=True)
async def fun_group(ctx: commands.Context) -> None:
    """Extra fun and text toys."""
    subs = sorted(
        f"`{PREFIX}fun {c.name}`" for c in bot.get_command("fun").commands  # type: ignore[union-attr]
    )
    await ctx.send(embed=fun(" ".join(subs)[:3900], "🎲 Fun — subcommands"))


PUNS = [
    "I'm reading a book on anti-gravity. It's impossible to put down.",
    "Time flies like an arrow. Fruit flies like a banana.",
    "I used to be a banker, but I lost interest.",
    "The past, present and future walked into a bar. It was tense.",
    "Broken pencils are pointless.",
    "I'm in a glass case of emotion.",
    "Velcro — what a rip off.",
]

PICKUPS = [
    "Are you a Wi-Fi signal? Because I'm feeling a connection.",
    "Do you have a map? I keep getting lost in your eyes.",
    "Are you a magician? Every time I look at you, everyone else disappears.",
    "If you were a vegetable, you'd be a cute-cumber.",
    "Are you French? Because Eiffel for you.",
    "Is your name Google? Because you're exactly what I've been searching for.",
]

TRUTHS = [
    "What's the most embarrassing thing you've searched for online?",
    "Who in this server would you swap lives with for a week?",
    "What's a lie you've told that you still feel guilty about?",
    "What's the last thing you cried about?",
    "What's your most irrational fear?",
    "Whose profile picture have you stared at the longest?",
    "What's the pettiest reason you've ever unfollowed someone?",
]

DARES = [
    "Send the 5th photo in your camera roll, no editing.",
    "Type your next 3 messages with your eyes closed.",
    "Change your nickname to the last thing you ate.",
    "Voice-note yourself singing the chorus of the last song you played.",
    "Send a message to the 3rd person in your DMs saying 'it's done'.",
    "Post the last emoji you used, explained in 10 words.",
]

WYR = [
    ("Always be 10 minutes late", "Always be 20 minutes early"),
    ("Have unlimited money but no friends", "Have great friends but no money"),
    ("Never use social media again", "Never watch another video again"),
    ("Only be able to whisper", "Only be able to shout"),
    ("Read every mind for a day", "Be invisible for a day"),
    ("Always have to sing instead of speak", "Always have to dance instead of walk"),
]

NEVERHAVE = [
    "stayed up past 4am scrolling",
    "pretended to be offline to avoid someone",
    "sent a message to the wrong person",
    "laughed so hard you cried",
    "lied about your plans",
    "sang in the shower at full volume",
    "rewatched a whole series instead of sleeping",
]

HAIKU_LINES = {
    "five": ["quiet autumn rain", "your voice in the dark", "cold coffee at noon",
             "the last train home", "sky the colour of", "static on the screen"],
    "seven": ["a thousand drafts I never sent", "the lamp hums a single note",
              "someone else's playlist", "the moon does not check in",
              "every tab is still open", "silence in the group chat grows"],
}

BINGO_ITEMS = [
    "NFT shill", "self-promo", "good morning", "someone at 3am", "voice note",
    "nitro gift", "mod ping", "edit dropped", "raid", "typo in announcements",
    "link with no context", "typing... forever", "deleted message", "hot take",
    "reply to old message", "new member", "cap", "real", "lmao", "ratio",
    "emoji spam", "late night call", "soundboard", "lore post", "drama",
]

MORSE = {
    "a": ".-", "b": "-...", "c": "-.-.", "d": "-..", "e": ".", "f": "..-.",
    "g": "--.", "h": "....", "i": "..", "j": ".---", "k": "-.-", "l": ".-..",
    "m": "--", "n": "-.", "o": "---", "p": ".--.", "q": "--.-", "r": ".-.",
    "s": "...", "t": "-", "u": "..-", "v": "...-", "w": ".--", "x": "-..-",
    "y": "-.--", "z": "--..", "0": "-----", "1": ".----", "2": "..---",
    "3": "...--", "4": "....-", "5": ".....", "6": "-....", "7": "--...",
    "8": "---..", "9": "----.", ".": ".-.-.-", ",": "--..--", "?": "..--..",
    "!": "-.-.--", " ": "/",
}
MORSE_REVERSE = {v: k for k, v in MORSE.items()}


@fun_group.command(name="pun", description="A terrible pun")
async def fun_pun(ctx: commands.Context) -> None:
    """Get a pun."""
    await ctx.send(embed=fun(random.choice(PUNS), "😅 Pun"))


@fun_group.command(name="pickup", description="A pickup line")
async def fun_pickup(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """Get a pickup line."""
    line = random.choice(PICKUPS)
    target = f"{member.mention} " if member else ""
    await ctx.send(embed=fun(f"{target}{line}", "💘"))


@fun_group.command(name="truth", description="A truth question")
async def fun_truth(ctx: commands.Context) -> None:
    """Truth question for truth-or-dare."""
    await ctx.send(embed=fun(random.choice(TRUTHS), "🫢 Truth"))


@fun_group.command(name="dare", description="A dare")
async def fun_dare(ctx: commands.Context) -> None:
    """Dare for truth-or-dare."""
    await ctx.send(embed=fun(random.choice(DARES), "😈 Dare"))


@fun_group.command(name="wyr", description="Would you rather...")
async def fun_wyr(ctx: commands.Context) -> None:
    """Would you rather — vote with reactions."""
    a, b = random.choice(WYR)
    msg = await ctx.send(embed=fun(f"🅰️ {a}\n\n🅱️ {b}", "🤔 Would you rather"))
    try:
        await msg.add_reaction("🅰️")
        await msg.add_reaction("🅱️")
    except Exception:
        pass


@fun_group.command(name="neverhave", description="Never have I ever...")
async def fun_neverhave(ctx: commands.Context) -> None:
    """Never have I ever."""
    await ctx.send(embed=fun(f"Never have I ever **{random.choice(NEVERHAVE)}**.", "🙈"))


@fun_group.command(name="haiku", description="Generate a haiku")
async def fun_haiku(ctx: commands.Context) -> None:
    """Generate a 5-7-5 haiku."""
    five = random.sample(HAIKU_LINES["five"], 2)
    seven = random.choice(HAIKU_LINES["seven"])
    text = f"{five[0]}\n{seven}\n{five[1]}"
    await ctx.send(embed=fun(f"*{text}*", "🍃 Haiku"))


@fun_group.command(name="story", description="Generate a tiny story")
async def fun_story(ctx: commands.Context, *, name: str = "someone") -> None:
    """Mad-libs style micro story."""
    name = name[:40]
    templates = [
        "{n} opened the door and the room was already on fire. Nobody had lit it.",
        "{n} said \"one more video\" at 11pm. The sun disagreed.",
        "The last message from {n} was a single period. Everyone noticed.",
        "{n} typed for four minutes, then sent \"ok\".",
        "{n} found the server's oldest message and immediately regretted it.",
    ]
    await ctx.send(embed=fun(random.choice(templates).format(n=name), "📖 Micro story"))


@fun_group.command(name="bingo", description="Random bingo card")
async def fun_bingo(ctx: commands.Context) -> None:
    """Server bingo card."""
    picks = random.sample(BINGO_ITEMS, 9)
    grid = "\n".join(
        " · ".join(f"{p[:14]:14}" for p in picks[i:i + 3]) for i in (0, 3, 6)
    )
    await ctx.send(embed=fun(f"```\n{grid}\n```", "🎯 Bingo card"))


@fun_group.command(name="anagram", description="Scramble a word")
async def fun_anagram(ctx: commands.Context, *, word: str) -> None:
    """Scramble a word."""
    word = word.strip()[:30]
    if len(word) < 2:
        await ctx.send(embed=err("Give me a word with at least 2 letters."))
        return
    letters = list(word)
    for _ in range(10):
        random.shuffle(letters)
        if "".join(letters) != word:
            break
    await ctx.send(embed=fun(f"`{''.join(letters)}`", "🔀 Anagram"))


@fun_group.command(name="caesar", description="Caesar-shift text")
async def fun_caesar(ctx: commands.Context, shift: int, *, text: str) -> None:
    """Shift letters by N. Usage: !fun caesar 3 hello"""
    shift %= 26
    out = []
    for ch in text[:500]:
        if ch.isupper():
            out.append(chr((ord(ch) - 65 + shift) % 26 + 65))
        elif ch.islower():
            out.append(chr((ord(ch) - 97 + shift) % 26 + 97))
        else:
            out.append(ch)
    await ctx.send(embed=fun(f"Shift **{shift}**\n```{''.join(out)}```", "🔐 Caesar"))


@fun_group.command(name="morse", description="Morse encode or decode")
async def fun_morse(ctx: commands.Context, mode: str, *, text: str) -> None:
    """Usage: !fun morse encode sos  /  !fun morse decode ... --- ..."""
    if mode.lower().startswith("e"):
        out = " ".join(MORSE.get(c, c) for c in text.lower())[:1500]
    elif mode.lower().startswith("d"):
        parts = text.replace("/", " / ").split()
        out = "".join(MORSE_REVERSE.get(p, "?" if p != "/" else " ") for p in parts)[:1500]
    else:
        await ctx.send(embed=err("Use `encode` or `decode`."))
        return
    await ctx.send(embed=fun(f"```{out}```", "📡 Morse"))


@fun_group.command(name="binary", description="Text to binary or back")
async def fun_binary(ctx: commands.Context, mode: str, *, text: str) -> None:
    """Usage: !fun binary encode hi  /  !fun binary decode 01101000 01101001"""
    if mode.lower().startswith("e"):
        out = " ".join(f"{ord(c):08b}" for c in text[:200])
    elif mode.lower().startswith("d"):
        try:
            out = "".join(chr(int(b, 2)) for b in text.split()[:200] if b)
        except ValueError:
            await ctx.send(embed=err("That isn't valid binary."))
            return
    else:
        await ctx.send(embed=err("Use `encode` or `decode`."))
        return
    await ctx.send(embed=fun(f"```{out[:1500]}```", "💻 Binary"))


@fun_group.command(name="color", description="Random colour")
async def fun_color(ctx: commands.Context) -> None:
    """Random hex colour."""
    hexv = f"{random.randint(0, 0xFFFFFF):06X}"
    embed = discord.Embed(title=f"#{hexv}", description=f"rgb({int(hexv[0:2],16)}, {int(hexv[2:4],16)}, {int(hexv[4:6],16)})",
                          colour=int(hexv, 16))
    await ctx.send(embed=embed)


@fun_group.command(name="countdown", description="Days until a date (YYYY-MM-DD)")
async def fun_countdown(ctx: commands.Context, date: str, *, label: str = "") -> None:
    """Count down to a date. Usage: !fun countdown 2027-01-01 New year"""
    from datetime import datetime, timezone
    try:
        target = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        await ctx.send(embed=err("Use `YYYY-MM-DD`, e.g. `2027-01-01`."))
        return
    delta = (target - datetime.now(timezone.utc)).days
    if delta > 0:
        body = f"**{delta}** days until **{target:%d %b %Y}**"
    elif delta == 0:
        body = f"That's **today** — {target:%d %b %Y}"
    else:
        body = f"That was **{abs(delta)}** days ago ({target:%d %b %Y})"
    if label:
        body += f"\n*{label[:100]}*"
    await ctx.send(embed=fun(body, "📅 Countdown"))


@bot.hybrid_group(name="eco", description="Economy commands", invoke_without_command=True)
async def eco_group(ctx: commands.Context) -> None:
    """Coins, work, gambling. Anyone can play."""
    you = _eco(ctx.author.id)
    await ctx.send(embed=fun(
        f"You have {_coins(you['bal'])}\n\n"
        f"`{PREFIX}eco profile` · `{PREFIX}eco stats` · `{PREFIX}eco daily` · `{PREFIX}eco work`\n"
        f"`{PREFIX}eco balance`\n"
        f"`{PREFIX}eco gamble <amount>` · `{PREFIX}eco pay @user <amount>`\n"
        f"`{PREFIX}eco rob @user` · `{PREFIX}eco leaderboard`\n\n"
        f"**Everything item-related lives in** `{PREFIX}market`\n"
        f"-# shop · dailyshop · buy · sell · sellall · restock · auction · bid\n"
        f"-# inventory · use · gift · trade",
        "🪙 Economy",
    ))


@eco_group.command(name="balance", description="Check your coins")
async def eco_balance(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """Show a balance."""
    target = member or ctx.author
    await ctx.send(embed=fun(f"{target.mention} has {_coins(_eco(target.id)['bal'])}", "🪙 Balance"))


@eco_group.command(name="daily", description="Claim your daily coins")
async def eco_daily(ctx: commands.Context) -> None:
    """Claim once every 24 hours."""
    you = _eco(ctx.author.id)
    wait = ECO_DAILY_COOLDOWN - (time.time() - you["daily"])
    if wait > 0:
        await ctx.send(embed=err(f"Already claimed. Come back in **{fmt_duration(wait)}**."))
        return
    you["daily"] = time.time()
    you["bal"] += ECO_DAILY
    you["earned"] = you.get("earned", 0) + ECO_DAILY
    save_data()
    await ctx.send(embed=ok(f"+{_coins(ECO_DAILY)} — you now have {_coins(you['bal'])}", "💰 Daily"))


@eco_group.command(name="work", description="Work for coins")
async def eco_work(ctx: commands.Context) -> None:
    """Earn 40–120 coins hourly."""
    you = _eco(ctx.author.id)
    wait = ECO_WORK_COOLDOWN - (time.time() - you["work"])
    if wait > 0:
        await ctx.send(embed=err(f"You're tired. Rest **{fmt_duration(wait)}**."))
        return
    earned = random.randint(40, 120)
    if _owned(ctx.author.id, "pickaxe"):
        earned = int(earned * 1.25)
    if _buff_active(ctx.author.id, "turbo"):
        earned *= 2
    you["work"] = time.time()
    you["bal"] += earned
    you["earned"] = you.get("earned", 0) + earned
    save_data()
    jobs = ["streamed for an hour", "edited a thumbnail", "moderated chat", "wrote a script",
            "answered support tickets", "uploaded a short"]
    await ctx.send(embed=ok(f"You {random.choice(jobs)} and earned **{earned}** coins.\n"
                            f"Balance: {_coins(you['bal'])}", "💼 Work"))


@eco_group.command(name="gamble", description="Bet your coins")
async def eco_gamble(ctx: commands.Context, amount: int) -> None:
    """50/50 double or nothing."""
    you = _eco(ctx.author.id)
    if amount < 1:
        await ctx.send(embed=err("Bet at least 1 coin."))
        return
    if amount > you["bal"]:
        await ctx.send(embed=err(f"You only have {_coins(you['bal'])}."))
        return
    chance = 0.47 + (0.07 if _owned(ctx.author.id, "lucky") else 0.0)
    you["gambles"] = you.get("gambles", 0) + 1
    if random.random() < chance:
        you["bal"] += amount
        you["gamble_wins"] = you.get("gamble_wins", 0) + 1
        you["earned"] = you.get("earned", 0) + amount
        result = f"🎉 You won **{amount}** coins! Balance: {_coins(you['bal'])}"
        emb, ttl = ok(result, "🎲 Gamble"), None
    else:
        you["bal"] -= amount
        emb = err(f"💸 You lost **{amount}** coins. Balance: {_coins(you['bal'])}", "🎲 Gamble")
    save_data()
    await ctx.send(embed=emb)


@eco_group.command(name="pay", description="Send coins to someone")
async def eco_pay(ctx: commands.Context, member: discord.Member, amount: int) -> None:
    """Transfer coins."""
    if member.bot:
        await ctx.send(embed=err("Bots don't need coins."))
        return
    if member.id == ctx.author.id:
        await ctx.send(embed=err("You can't pay yourself."))
        return
    sender, receiver = _eco(ctx.author.id), _eco(member.id)
    if amount < 1:
        await ctx.send(embed=err("Send at least 1 coin."))
        return
    if amount > sender["bal"]:
        await ctx.send(embed=err(f"You only have {_coins(sender['bal'])}."))
        return
    sender["bal"] -= amount
    receiver["bal"] += amount
    save_data()
    await ctx.send(embed=ok(f"Sent **{amount}** coins to {member.mention}.\n"
                            f"Your balance: {_coins(sender['bal'])}", "💸 Payment"))


@eco_group.command(name="rob", description="Try to rob someone")
async def eco_rob(ctx: commands.Context, member: discord.Member) -> None:
    """Risky: steal 10-25% of their coins."""
    if member.bot or member.id == ctx.author.id:
        await ctx.send(embed=err("Pick a real person."))
        return
    thief, victim = _eco(ctx.author.id), _eco(member.id)
    wait = ECO_ROB_COOLDOWN - (time.time() - thief["rob"])
    if wait > 0:
        await ctx.send(embed=err(f"Lay low for **{fmt_duration(wait)}**."))
        return
    thief["rob"] = time.time()
    thief["robs"] = thief.get("robs", 0) + 1
    if victim["bal"] < 50:
        await ctx.send(embed=err(f"{member.mention} is broke. Have some mercy."))
        return

    # Shield buff: blocks the attempt for as long as it is active
    if _buff_active(member.id, "shield"):
        expiry = int(_buffs(member.id)["shield"])
        await ctx.send(embed=err(
            f"🛡 {member.mention}'s guard absorbed the attempt. "
            f"It expires <t:{expiry}:R>.", "🕵️ Robbery"
        ))
        return

    stake = max(1, int(victim["bal"] * random.uniform(0.10, 0.25)))
    if _owned(member.id, "vault"):
        stake = max(1, int(stake * 0.85))
    chance = 0.35 + (0.15 if _owned(ctx.author.id, "lure") else 0.0)
    if _buff_active(ctx.author.id, "cloak"):
        chance += 0.35
    chance = min(chance, 0.95)

    if random.random() < chance:
        thief["bal"] += stake
        victim["bal"] -= stake
        thief["rob_wins"] = thief.get("rob_wins", 0) + 1
        thief["earned"] = thief.get("earned", 0) + stake
        msg = f"🕵️ Success! You took **{stake}** coins from {member.mention}."
        emb = ok(msg, "🕵️ Robbery")
    else:
        fine = min(thief["bal"], max(1, int(stake * 0.5)))
        thief["bal"] -= fine
        victim["bal"] += fine
        emb = err(f"🚨 Caught! You paid {member.mention} **{fine}** coins.", "🕵️ Robbery")
    save_data()
    await ctx.send(embed=emb)


@eco_group.command(name="profile", description="Your full economy profile")
async def eco_profile(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """Balance, inventory, buffs, lifetime earnings and win rates."""
    target = member or ctx.author
    wallet = _eco(target.id)
    inv = _inv(target.id)
    buffs = _buffs(target.id)

    # rank among all wallets, richest first
    ranked = sorted(ECONOMY.items(), key=lambda kv: kv[1].get("bal", 0), reverse=True)
    rank = next((i for i, (uid, _) in enumerate(ranked, 1) if uid == str(target.id)), None)
    rank_txt = f"#{rank} of {len(ranked)}" if rank else "—"

    embed = discord.Embed(
        title=f"🪙 {target.display_name}",
        colour=COLOUR_FUN,
    )
    embed.set_thumbnail(url=target.display_avatar.url)

    embed.add_field(name="Balance", value=f"{wallet['bal']:,} coins", inline=True)
    embed.add_field(name="Total earned", value=f"{wallet.get('earned', 0):,} coins", inline=True)
    embed.add_field(name="Rank", value=rank_txt, inline=True)

    # gambling win rate
    gambles = wallet.get("gambles", 0)
    gwins = wallet.get("gamble_wins", 0)
    if gambles:
        rate = gwins / gambles * 100
        gamble_txt = f"**{rate:.1f}%** ({gwins}/{gambles})"
    else:
        gamble_txt = "no games played"

    # robbery win rate
    robs = wallet.get("robs", 0)
    rwins = wallet.get("rob_wins", 0)
    rob_txt = f"**{rwins / robs * 100:.1f}%** ({rwins}/{robs})" if robs else "no attempts"

    embed.add_field(name="🎲 Gamble win rate", value=gamble_txt, inline=True)
    embed.add_field(name="🕵️ Rob win rate", value=rob_txt, inline=True)
    embed.add_field(name="🎒 Items owned", value=str(sum(inv.values())), inline=True)

    if inv:
        items = " · ".join(
            f"{SHOP[i]['emoji']} {SHOP[i]['name']} ×{n}"
            for i, n in sorted(inv.items(), key=lambda kv: -kv[1]) if i in SHOP
        )
    else:
        items = "nothing yet"
    embed.add_field(name="Inventory", value=items[:1024], inline=False)

    if buffs:
        active = "\n".join(
            f"{SHOP[i]['emoji']} {SHOP[i]['name']} — expires <t:{int(exp)}:R>"
            for i, exp in sorted(buffs.items(), key=lambda kv: -kv[1]) if i in SHOP
        )
    else:
        active = "none active"
    embed.add_field(name="✨ Active buffs", value=active[:1024], inline=False)

    embed.set_footer(text=f"!market shop · !market use <item> · !eco daily")
    await ctx.send(embed=embed)


ECO_MIN_SAMPLE = 3          # attempts needed before a win rate is ranked


def _board_earned(limit: int) -> list[tuple[str, str]]:
    rows = sorted(
        ((uid, w.get("earned", 0)) for uid, w in ECONOMY.items()),
        key=lambda r: -r[1],
    )
    return [(uid, f"{v:,} coins") for uid, v in rows if v > 0][:limit]


def _board_rate(kind: str, limit: int) -> list[tuple[str, str]]:
    wins_key, total_key = (
        ("gamble_wins", "gambles") if kind == "gamble" else ("rob_wins", "robs")
    )
    rows = []
    for uid, w in ECONOMY.items():
        total = w.get(total_key, 0)
        if total < ECO_MIN_SAMPLE:
            continue
        wins = w.get(wins_key, 0)
        rows.append((uid, wins, total))
    rows.sort(key=lambda r: (-(r[1] / r[2]), -r[2]))
    return [(uid, f"{w / t * 100:.1f}% ({w}/{t})") for uid, w, t in rows][:limit]


def _render_board(title: str, rows: list[tuple[str, str]], empty: str) -> str:
    if not rows:
        return empty
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    return "\n".join(
        f"{medals.get(i, f'`{i}.`')} <@{uid}> — {value}"
        for i, (uid, value) in enumerate(rows, 1)
    )


@eco_group.command(name="stats", description="Top members by earnings and win rates")
async def eco_stats(ctx: commands.Context, board: Optional[str] = None) -> None:
    """Rankings. Usage: !eco stats  /  !eco stats earned|gamble|rob"""
    picked = (_core(board) or "").lower() if board else ""

    names = {"earned": "earned", "gamble": "gamble", "rob": "rob"}
    if picked:
        match = next((v for k, v in names.items() if k.startswith(picked)), None)
        if match is None and picked != "earned":
            await ctx.send(embed=err(
                f"Unknown board `{board}`. Try `earned`, `gamble` or `rob`."
            ))
            return
        picked = match or "earned"

    title = "📊 Economy rankings"
    embed = fun("", title)

    if picked == "earned" or not picked:
        embed.add_field(
            name="💰 Total earned",
            value=_render_board("earned", _board_earned(10 if picked else 5),
                                "nobody has earned coins yet"),
            inline=False,
        )
    if picked == "gamble" or not picked:
        embed.add_field(
            name="🎲 Gamble win rate",
            value=_render_board("gamble", _board_rate("gamble", 10 if picked else 5),
                                f"nobody has played {ECO_MIN_SAMPLE}+ gambles yet"),
            inline=False,
        )
    if picked == "rob" or not picked:
        embed.add_field(
            name="🕵️ Rob win rate",
            value=_render_board("rob", _board_rate("rob", 10 if picked else 5),
                                f"nobody has made {ECO_MIN_SAMPLE}+ robbery attempts yet"),
            inline=False,
        )

    embed.set_footer(
        text=f"Win rates need {ECO_MIN_SAMPLE}+ attempts to rank  •  {PREFIX}eco stats earned|gamble|rob"
    )
    await ctx.send(embed=embed)


@eco_group.command(name="leaderboard", description="Richest members")
async def eco_leaderboard(ctx: commands.Context) -> None:
    """Top 10 by balance."""
    rows = sorted(ECONOMY.items(), key=lambda kv: kv[1]["bal"], reverse=True)[:10]
    if not rows:
        await ctx.send(embed=info("Nobody has coins yet. Try `!eco daily`."))
        return
    lines = []
    for i, (uid, data) in enumerate(rows, 1):
        medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(i, f"`{i}.`")
        lines.append(f"{medal} <@{uid}> — {data['bal']:,}")
    await ctx.send(embed=fun("\n".join(lines), "🏆 Richest members"))


# ---------------------------------------------------------------------------
# Shop + inventory
# ---------------------------------------------------------------------------
# Items are real, not decoration: they change the odds in gamble/work/rob.

SHOP: dict[str, dict] = {
    # --- passive: always on while you own one -----------------------------
    "lucky": {
        "name": "Lucky charm", "emoji": "🍀", "price": 500, "max": 1, "kind": "passive",
        "effect": "+7% gamble win chance.",
    },
    "lure": {
        "name": "Lure", "emoji": "🎣", "price": 350, "max": 1, "kind": "passive",
        "effect": "+15% robbery success rate.",
    },
    "pickaxe": {
        "name": "Pickaxe", "emoji": "⛏", "price": 250, "max": 1, "kind": "passive",
        "effect": "+25% coins from work.",
    },
    "vault": {
        "name": "Vault", "emoji": "🔒", "price": 750, "max": 1, "kind": "passive",
        "effect": "Robbers take 15% less from you.",
    },
    "badge": {
        "name": "Badge", "emoji": "🌟", "price": 1200, "max": 3, "kind": "passive",
        "effect": "Pure flex — shows in your inventory.",
    },
    # --- active: consume one with !market use for a timed buff ----------------
    "shield": {
        "name": "Shield", "emoji": "🛡", "price": 400, "max": 5, "kind": "active",
        "duration": 1800, "effect": "Robberies against you fail while active.",
        "use": "guard for 30 minutes",
    },
    "cloak": {
        "name": "Cloak", "emoji": "🥷", "price": 600, "max": 3, "kind": "active",
        "duration": 1200, "effect": "+35% robbery success while active.",
        "use": "robbery boost for 20 minutes",
    },
    "turbo": {
        "name": "Turbo", "emoji": "⚡", "price": 450, "max": 3, "kind": "active",
        "duration": 900, "effect": "Double work earnings while active.",
        "use": "double work pay for 15 minutes",
    },
    # --- instant: consume one with !market use for an immediate effect --------
    "lockpick": {
        "name": "Lockpick", "emoji": "🔑", "price": 300, "max": 5, "kind": "instant",
        "effect": "Clears your robbery cooldown instantly.",
        "use": "reset robbery cooldown",
    },
    "chest": {
        "name": "Chest", "emoji": "🎁", "price": 500, "max": 10, "kind": "instant",
        "effect": "Opens for 100-900 coins.",
        "use": "open for random coins",
    },
}

# Active buffs: user_id -> {item_id: expiry timestamp}
BUFFS: dict[str, dict[str, float]] = {}


def _buffs(user_id: int) -> dict[str, float]:
    """Live buffs only — expired entries are pruned on read."""
    key = str(user_id)
    data = BUFFS.get(key)
    if not data:
        return {}
    now = time.time()
    for iid in [i for i, exp in data.items() if exp <= now]:
        data.pop(iid, None)
    if not data:
        BUFFS.pop(key, None)
        return {}
    return data


def _buff_active(user_id: int, item_id: str) -> bool:
    return item_id in _buffs(user_id)


def _add_buff(user_id: int, item_id: str, seconds: int) -> float:
    """Stack duration instead of overwriting, so hoarding isn't punished."""
    key = str(user_id)
    now = time.time()
    current = BUFFS.setdefault(key, {}).get(item_id, 0.0)
    expiry = max(now, current) + seconds
    BUFFS[key][item_id] = expiry
    return expiry


def _live_buffs() -> dict[str, dict[str, float]]:
    """Only unexpired buffs, and prune the expired ones from memory too."""
    now = time.time()
    out: dict[str, dict[str, float]] = {}
    for uid in list(BUFFS):
        live = {i: exp for i, exp in BUFFS[uid].items() if exp > now}
        if live:
            BUFFS[uid] = live
            out[uid] = live
        else:
            BUFFS.pop(uid, None)
    return out


def _kind_label(item: dict) -> str:
    kind = item.get("kind", "passive")
    if kind == "active":
        return f"use · {fmt_duration(item.get('duration', 0))}"
    if kind == "instant":
        return "use · instant"
    return "passive"

SALE_RATE = 0.5          # sell back for half price
# ---------------------------------------------------------------------------
# Shop stock: a rotating, limited supply that restocks on a timer
# ---------------------------------------------------------------------------
RESTOCK_SECONDS = 2 * 3600        # every 2 hours
STOCK_MAX = 99                    # cap when a restock pushes past the max

STOCK: dict = {"period": 0, "nonce": 0, "stock": {}}


def _restock_period() -> int:
    return int(time.time() // RESTOCK_SECONDS)


def _restock_lot(period: int, nonce: int = 0) -> dict[str, int]:
    """Deterministic supply for a cycle: 6 of the 10 items, 3-8 units each."""
    rng = random.Random(f"stock-{period}-{nonce}")
    ids = list(SHOP)
    rng.shuffle(ids)
    return {iid: rng.randint(3, 8) for iid in ids[:6]}


def _stock_sync() -> None:
    """Roll over to a new supply when the cycle changes."""
    period = _restock_period()
    if STOCK.get("period") != period or not STOCK.get("stock"):
        STOCK["period"] = period
        STOCK["nonce"] = 0
        STOCK["stock"] = _restock_lot(period, 0)
        save_data()


def _stock_of(iid: str) -> int:
    _stock_sync()
    return int(STOCK["stock"].get(iid, 0))


def _restock_seconds_left() -> int:
    return RESTOCK_SECONDS - int(time.time() % RESTOCK_SECONDS)


INVENTORY: dict[str, dict[str, int]] = {}


def _inv(user_id: int) -> dict[str, int]:
    key = str(user_id)
    if key not in INVENTORY:
        INVENTORY[key] = {}
    return INVENTORY[key]


def _owned(user_id: int, item_id: str) -> int:
    return _inv(user_id).get(item_id, 0)


def _resolve_item(text: str) -> Optional[str]:
    """Accept an id ('shield') or a display name ('Lucky Charm')."""
    q = (_core(text) or "").lower()
    if not q:
        return None
    for iid, item in SHOP.items():
        if q == iid or q == (_core(item["name"]) or "").lower():
            return iid
    return None


def _add_item(user_id: int, item_id: str, amount: int) -> None:
    inv = _inv(user_id)
    inv[item_id] = max(0, inv.get(item_id, 0) + amount)
    if inv[item_id] == 0:
        inv.pop(item_id, None)


@bot.hybrid_group(name="market", description="Shop, items, trades and auctions", invoke_without_command=True)
async def market_group(ctx: commands.Context) -> None:
    """Shop, daily deals and the auction house."""
    group = bot.get_command("market")
    subs = sorted(f"`{PREFIX}market {c.name}`" for c in (group.commands if group else []))
    embed = fun(" · ".join(subs) if subs else "No subcommands loaded.", "🛒 Market")
    embed.set_footer(text=f"Coins, items and auctions  •  {PREFIX}eco profile for your balance")
    await ctx.send(embed=embed)


@market_group.command(name="shop", description="Browse the shop")
async def eco_shop(ctx: commands.Context) -> None:
    """List everything for sale and what you already own."""
    inv = _inv(ctx.author.id)
    lines = []
    for iid, item in SHOP.items():
        own = inv.get(iid, 0)
        tag = f"  ·  own **{own}**" if own else ""
        off = _discount_for(iid)
        if off:
            tag += f"  ·  **-{off}%** today"
        price = _shop_price(iid)
        shown = f"~~{item['price']:,}~~ {price:,}" if price != item["price"] else f"{price:,}"
        stock = _stock_of(iid)
        stock_tag = "  ·  **SOLD OUT**" if stock == 0 else f"  ·  stock **{stock}**"
        lines.append(f"{item['emoji']} **{item['name']}** — {shown}{tag}{stock_tag}")
        lines.append(f"-# `{iid}` · {_kind_label(item)} · {item['effect']}")
    bal = _eco(ctx.author.id)["bal"]
    embed = fun("\n".join(lines)[:3900], "🛒 Shop")
    embed.set_footer(
        text=f"Your balance: {bal:,} coins  •  restocks in {fmt_duration(_restock_seconds_left())}"
    )
    await ctx.send(embed=embed)


@market_group.command(name="buy", description="Buy an item")
async def eco_buy(ctx: commands.Context, item: str, amount: int = 1) -> None:
    """Usage: !market buy shield  /  !market buy lucky 1"""
    iid = _resolve_item(item)
    if iid is None:
        await ctx.send(embed=err(f"No such item. Try `{PREFIX}market shop`."))
        return
    if amount < 1:
        await ctx.send(embed=err("Buy at least 1."))
        return

    meta = SHOP[iid]
    wallet = _eco(ctx.author.id)
    owned = _owned(ctx.author.id, iid)

    stock = _stock_of(iid)
    if stock <= 0:
        await ctx.send(embed=err(
            f"{meta['emoji']} **{meta['name']}** is sold out. "
            f"Restock in **{fmt_duration(_restock_seconds_left())}**."
        ))
        return
    if amount > stock:
        await ctx.send(embed=err(
            f"Only **{stock}** {meta['name']} left in stock. "
            f"Use `{PREFIX}market restock` to see supplies."
        ))
        return

    if owned + amount > meta["max"]:
        await ctx.send(embed=err(
            f"You can only hold **{meta['max']}** {meta['name']} (you have {owned})."
        ))
        return

    unit = _shop_price(iid)
    cost = unit * amount
    off = _discount_for(iid)
    if wallet["bal"] < cost:
        await ctx.send(embed=err(
            f"That costs **{cost:,}** coins. You have **{wallet['bal']:,}**."
        ))
        return

    wallet["bal"] -= cost
    _add_item(ctx.author.id, iid, amount)
    STOCK["stock"][iid] = stock - amount
    save_data()
    deal = f" (**-{off}%** daily deal)" if off else ""
    await ctx.send(embed=ok(
        f"{meta['emoji']} Bought **{amount}× {meta['name']}** for **{cost:,}** coins{deal}.\n"
        f"Balance: {_coins(wallet['bal'])}",
        "🛒 Purchased",
    ))


@market_group.command(name="use", description="Use an item")
async def eco_use(ctx: commands.Context, item: str) -> None:
    """Activate a timed buff, or trigger an instant item."""
    iid = _resolve_item(item)
    if iid is None:
        await ctx.send(embed=err(f"No such item. Try `{PREFIX}market inventory`."))
        return

    meta = SHOP[iid]
    kind = meta.get("kind", "passive")

    if kind == "passive":
        await ctx.send(embed=info(
            f"{meta['emoji']} **{meta['name']}** is passive — it works automatically "
            f"while you own it, nothing to use.\n-# {meta['effect']}",
            "Passive item",
        ))
        return

    owned = _owned(ctx.author.id, iid)
    if owned < 1:
        await ctx.send(embed=err(f"You don't own any {meta['name']}. Try `{PREFIX}market shop`."))
        return

    wallet = _eco(ctx.author.id)

    if kind == "active":
        duration = int(meta.get("duration", 600))
        expiry = _add_buff(ctx.author.id, iid, duration)
        _add_item(ctx.author.id, iid, -1)
        save_data()
        await ctx.send(embed=ok(
            f"{meta['emoji']} Used **{meta['name']}** — {meta['use']}.\n"
            f"Active until <t:{int(expiry)}:t> (<t:{int(expiry)}:R>). "
            f"You have **{_owned(ctx.author.id, iid)}** left.",
            "✅ Activated",
        ))
        return

    if iid == "lockpick":
        wallet["rob"] = 0.0
        _add_item(ctx.author.id, iid, -1)
        save_data()
        await ctx.send(embed=ok(
            "🔑 Lockpick used — your robbery cooldown is cleared.", "✅ Used"
        ))
        return

    if iid == "chest":
        prize = random.randint(100, 900)
        wallet["bal"] += prize
        wallet["earned"] = wallet.get("earned", 0) + prize
        _add_item(ctx.author.id, iid, -1)
        save_data()
        await ctx.send(embed=fun(
            f"🎁 You opened a chest and found **{prize:,}** coins!\n"
            f"Balance: {_coins(wallet['bal'])}",
            "Chest opened",
        ))
        return

    await ctx.send(embed=err("That item has no use effect yet."))


@market_group.command(name="inventory", description="Show what you own")
async def eco_inventory(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """Usage: !market inventory  /  !market inventory @user"""
    target = member or ctx.author
    inv = _inv(target.id)
    wallet = _eco(target.id)

    if not inv:
        await ctx.send(embed=info(
            f"{target.mention} owns nothing yet.\nTry `{PREFIX}market shop`.", "🎒 Inventory"
        ))
        return

    lines = []
    for iid, count in sorted(inv.items(), key=lambda kv: -kv[1]):
        meta = SHOP.get(iid)
        if meta is None:
            continue
        lines.append(f"{meta['emoji']} **{meta['name']}** × **{count}**  ·  {_kind_label(meta)}")
        lines.append(f"-# {meta['effect']}")

    active = _buffs(target.id)
    if active:
        lines.append("")
        lines.append("**Active effects**")
        for iid, exp in sorted(active.items(), key=lambda kv: -kv[1]):
            meta = SHOP.get(iid)
            if meta:
                lines.append(f"{meta['emoji']} {meta['name']} — expires <t:{int(exp)}:R>")

    embed = fun("\n".join(lines)[:3900], f"🎒 {target.display_name}'s inventory")
    embed.set_footer(text=f"Balance: {wallet['bal']:,} coins")
    await ctx.send(embed=embed)


@market_group.command(name="sell", description="Sell an item back")
async def eco_sell(ctx: commands.Context, item: str, amount: int = 1) -> None:
    """Sell for half price. Usage: !market sell shield 2"""
    iid = _resolve_item(item)
    if iid is None:
        await ctx.send(embed=err(f"No such item. Try `{PREFIX}market inventory`."))
        return
    if amount < 1:
        await ctx.send(embed=err("Sell at least 1."))
        return

    owned = _owned(ctx.author.id, iid)
    if owned < amount:
        await ctx.send(embed=err(f"You only have **{owned}** {SHOP[iid]['name']}."))
        return

    refund = int(SHOP[iid]["price"] * SALE_RATE) * amount
    wallet = _eco(ctx.author.id)
    _add_item(ctx.author.id, iid, -amount)
    wallet["bal"] += refund
    save_data()
    await ctx.send(embed=ok(
        f"Sold **{amount}× {SHOP[iid]['name']}** for **{refund:,}** coins.\n"
        f"Balance: {_coins(wallet['bal'])}",
        "💱 Sold",
    ))


@market_group.command(name="gift", description="Give an item to someone")
async def eco_gift(ctx: commands.Context, member: discord.Member, item: str, amount: int = 1) -> None:
    """Usage: !market gift @user shield 1"""
    if member.bot:
        await ctx.send(embed=err("Bots don't carry items."))
        return
    if member.id == ctx.author.id:
        await ctx.send(embed=err("Gifting yourself does nothing."))
        return

    iid = _resolve_item(item)
    if iid is None:
        await ctx.send(embed=err(f"No such item. Try `{PREFIX}market inventory`."))
        return
    if amount < 1:
        await ctx.send(embed=err("Gift at least 1."))
        return

    owned = _owned(ctx.author.id, iid)
    if owned < amount:
        await ctx.send(embed=err(f"You only have **{owned}** {SHOP[iid]['name']}."))
        return

    receiver_total = _owned(member.id, iid)
    if receiver_total + amount > SHOP[iid]["max"]:
        await ctx.send(embed=err(
            f"{member.mention} can only hold **{SHOP[iid]['max']}** {SHOP[iid]['name']}."
        ))
        return

    _add_item(ctx.author.id, iid, -amount)
    _add_item(member.id, iid, amount)
    save_data()
    await ctx.send(embed=ok(
        f"{SHOP[iid]['emoji']} Gave **{amount}× {SHOP[iid]['name']}** to {member.mention}.",
        "🎁 Gifted",
    ))


# ---------------------------------------------------------------------------
# Weekly coins, daily shop, auction, trades
# ---------------------------------------------------------------------------

ECO_WEEKLY = 1000
ECO_WEEKLY_COOLDOWN = 7 * 86400          # 7 days
AUCTION_SECONDS = 6 * 3600               # auction rotates every 6 hours
AUCTION_MIN_STEP = 25                    # minimum raise
TRADE_TTL = 600                          # trade offer expires after 10 min

# Current auction. Escrow model: coins leave the wallet at bid time and are
# refunded the moment someone outbids, so a winner can never fail to pay.
AUCTION: dict = {"period": 0, "item": "", "bid": 0, "bidder": 0, "ends_at": 0.0}

# trade id -> offer. Persisted so a restart mid-trade doesn't silently drop it.
TRADES: dict[str, dict] = {}


def _daily_key() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _daily_shop() -> list[tuple[str, int]]:
    """Today's discounted stock. Same list all day, changes at UTC midnight."""
    _stock_sync()
    available = [i for i, n in STOCK["stock"].items() if n > 0] or list(SHOP)
    rng = random.Random(f"shop-{_daily_key()}-{STOCK['period']}")
    picks = rng.sample(available, k=min(4, len(available)))
    out = []
    for iid in picks:
        discount = rng.choice([10, 15, 20, 25, 30])
        out.append((iid, max(1, int(SHOP[iid]["price"] * (100 - discount) / 100))))
    return out


def _discount_for(iid: str) -> int:
    """Percent off today, or 0 if not in the daily rotation."""
    base = SHOP[iid]["price"]
    for sid, price in _daily_shop():
        if sid == iid:
            return int(round((base - price) / base * 100))
    return 0


def _shop_price(iid: str) -> int:
    for sid, price in _daily_shop():
        if sid == iid:
            return price
    return SHOP[iid]["price"]


def _auction_period() -> int:
    return int(time.time() // AUCTION_SECONDS)


def _auction_lot(period: int) -> tuple[str, int]:
    rng = random.Random(f"auction-{period}")
    iid = rng.choice(list(SHOP))
    return iid, max(100, int(SHOP[iid]["price"] * rng.choice([0.8, 1.0, 1.2])))


def _auction_sync() -> str:
    """Close the finished auction and open the next one. Returns a notice or ''."""
    global AUCTION
    period = _auction_period()
    if AUCTION.get("period") == period:
        return ""

    notice = ""
    if AUCTION.get("bidder"):
        item_id = AUCTION["item"]
        winner = AUCTION["bidder"]
        price = AUCTION["bid"]
        if _owned(winner, item_id) >= SHOP[item_id]["max"]:
            _eco(winner)["bal"] += price          # at cap: refund instead of losing coins
            notice = f"⚠️ <@{winner}> already holds the max {SHOP[item_id]['name']}, so **{price:,}** coins were refunded."
        else:
            _add_item(winner, item_id, 1)
            notice = f"🔔 <@{winner}> won **{SHOP[item_id]['name']}** for **{price:,}** coins."

    item_id, start = _auction_lot(period)
    AUCTION = {
        "period": period,
        "item": item_id,
        "bid": 0,
        "bidder": 0,
        "ends_at": (period + 1) * AUCTION_SECONDS,
    }
    save_data()
    return notice


@eco_group.command(name="weekly", description="Claim your weekly coins")
async def eco_weekly(ctx: commands.Context) -> None:
    """Big payout once every 7 days."""
    you = _eco(ctx.author.id)
    wait = ECO_WEEKLY_COOLDOWN - (time.time() - you.get("weekly", 0.0))
    if wait > 0:
        await ctx.send(embed=err(f"Already claimed. Next one in **{fmt_duration(wait)}**."))
        return
    you["weekly"] = time.time()
    you["bal"] += ECO_WEEKLY
    you["earned"] = you.get("earned", 0) + ECO_WEEKLY
    save_data()
    await ctx.send(embed=ok(
        f"+{_coins(ECO_WEEKLY)} — you now have {_coins(you['bal'])}", "📅 Weekly"
    ))


@market_group.command(name="dailyshop", description="Today's discounted stock")
async def eco_dailyshop(ctx: commands.Context) -> None:
    """Rotating daily deals — buy with !market buy."""
    lines = []
    for iid, price in _daily_shop():
        item = SHOP[iid]
        off = _discount_for(iid)
        was = f" ~~{item['price']:,}~~" if off else ""
        lines.append(f"{item['emoji']} **{item['name']}** — {price:,}{was}  ·  **-{off}%**")
        lines.append(f"-# `{iid}` · {_kind_label(item)} · {item['effect']}")
    reset_in = 86400 - (int(time.time()) % 86400)
    embed = fun("\n".join(lines)[:3900], "🏷 Daily shop")
    embed.set_footer(text=f"Buy with {PREFIX}market buy <item>  •  resets in {fmt_duration(reset_in)}")
    await ctx.send(embed=embed)


@market_group.command(name="restock", description="Shop supply and next restock")
async def market_restock(ctx: commands.Context, force: bool = False) -> None:
    """See what is in stock. Staff can force a restock with force:True."""
    _stock_sync()

    if force:
        perms = getattr(ctx.author, "guild_permissions", None)
        if perms is None or not perms.manage_guild:
            await ctx.send(embed=err("Only staff with **Manage Server** can force a restock."))
            return
        STOCK["nonce"] = int(STOCK.get("nonce", 0)) + 1
        STOCK["stock"] = _restock_lot(STOCK["period"], STOCK["nonce"])
        save_data()
        await ctx.send(embed=ok(
            f"🔄 Forced a restock — **{sum(STOCK['stock'].values())}** units across "
            f"**{len(STOCK['stock'])}** items.", "🔄 Restocked"
        ))
        return

    lines = []
    for iid, qty in sorted(STOCK["stock"].items(), key=lambda kv: -kv[1]):
        item = SHOP[iid]
        bar = "█" * min(qty, 10)
        lines.append(f"{item['emoji']} **{item['name']}** — {qty} left  `{bar}`")
    missing = [SHOP[i]["name"] for i in SHOP if i not in STOCK["stock"]]
    if missing:
        lines.append(f"-# Not in this rotation: {', '.join(missing)}")

    embed = fun("\n".join(lines)[:3900], "📦 Current stock")
    embed.set_footer(
        text=f"Restocks in {fmt_duration(_restock_seconds_left())}  •  "
             f"{PREFIX}market buy <item>"
    )
    await ctx.send(embed=embed)


@market_group.command(name="sellall", description="Sell duplicate items for coins")
async def market_sellall(ctx: commands.Context, confirm: bool = False) -> None:
    """Sells everything past the first copy of each item."""
    inv = _inv(ctx.author.id)
    dupes = {iid: n - 1 for iid, n in inv.items() if iid in SHOP and n > 1}

    if not dupes:
        await ctx.send(embed=info(
            "No duplicates to sell — `sellall` keeps one of each item.", "🪙 Sell duplicates"
        ))
        return

    total = sum(int(SHOP[i]["price"] * SALE_RATE) * n for i, n in dupes.items())
    count = sum(dupes.values())

    if not confirm:
        lines = [
            f"{SHOP[i]['emoji']} {SHOP[i]['name']} ×{n} — "
            f"{int(SHOP[i]['price'] * SALE_RATE) * n:,} coins"
            for i, n in sorted(dupes.items(), key=lambda kv: -kv[1])
        ]
        lines.append(f"\n**Total:** {count} item(s) for **{total:,}** coins")
        embed = info("\n".join(lines)[:3900], "🪙 Sell duplicates?")
        embed.set_footer(text=f"Run {PREFIX}market sellall confirm:true to confirm")
        await ctx.send(embed=embed)
        return

    for iid, n in dupes.items():
        _add_item(ctx.author.id, iid, -n)
    wallet = _eco(ctx.author.id)
    wallet["bal"] += total
    save_data()

    await ctx.send(embed=ok(
        f"Sold **{count}** duplicate item(s) for **{total:,}** coins.\n"
        f"Balance: {_coins(wallet['bal'])}",
        "💰 Sold duplicates",
    ))


@market_group.command(name="auction", description="Show the running auction")
async def eco_auction(ctx: commands.Context) -> None:
    """Rotating item auction, every 6 hours."""
    notice = _auction_sync()
    item = SHOP[AUCTION["item"]]
    left = max(0, int(AUCTION["ends_at"] - time.time()))
    if AUCTION["bidder"]:
        top = f"**{AUCTION['bid']:,}** coins by <@{AUCTION['bidder']}>"
        nxt = AUCTION["bid"] + AUCTION_MIN_STEP
    else:
        top = "No bids yet"
        nxt = AUCTION_MIN_STEP
    embed = fun(
        f"{item['emoji']} **{item['name']}**\n-# {item['effect']}\n\n"
        f"**Current bid:** {top}\n"
        f"**Minimum next bid:** {nxt:,} coins\n"
        f"**Ends:** <t:{int(AUCTION['ends_at'])}:R>",
        "🔨 Auction",
    )
    embed.set_footer(text=f"Bid with {PREFIX}market bid <amount>  •  coins are held until you're outbid")
    if notice:
        embed.add_field(name="Last result", value=notice, inline=False)
    await ctx.send(embed=embed)


@market_group.command(name="bid", description="Bid on the auction item")
async def eco_bid(ctx: commands.Context, amount: int) -> None:
    """Coins are escrowed immediately and refunded if you're outbid."""
    notice = _auction_sync()
    item = SHOP[AUCTION["item"]]

    if AUCTION["bidder"] == ctx.author.id:
        await ctx.send(embed=err("You're already the highest bidder."))
        return

    minimum = (AUCTION["bid"] + AUCTION_MIN_STEP) if AUCTION["bidder"] else AUCTION_MIN_STEP
    if amount < minimum:
        await ctx.send(embed=err(f"Minimum bid is **{minimum:,}** coins."))
        return

    wallet = _eco(ctx.author.id)
    if wallet["bal"] < amount:
        await ctx.send(embed=err(f"You only have {_coins(wallet['bal'])}."))
        return
    if _owned(ctx.author.id, AUCTION["item"]) >= item["max"]:
        await ctx.send(embed=err(f"You already hold the max {item['name']}."))
        return

    refunded = ""
    if AUCTION["bidder"]:
        prev = AUCTION["bidder"]
        _eco(prev)["bal"] += AUCTION["bid"]
        refunded = f"\n<@{prev}> was outbid and refunded **{AUCTION['bid']:,}** coins."

    wallet["bal"] -= amount
    AUCTION["bid"] = amount
    AUCTION["bidder"] = ctx.author.id
    save_data()

    await ctx.send(embed=ok(
        f"🔨 Bid **{amount:,}** coins on {item['emoji']} **{item['name']}**."
        f"{refunded}\n\nEnds <t:{int(AUCTION['ends_at'])}:R>. "
        f"Balance: {_coins(wallet['bal'])}",
        "Bid placed",
    ))
    if notice:
        await ctx.send(embed=info(notice, "Previous auction"))


# ---------------------------------------------------------------------------
# Trades
# ---------------------------------------------------------------------------

def _trade_id() -> str:
    return secrets.token_hex(3)


def _my_trade(user_id: int) -> Optional[dict]:
    now = time.time()
    for tid in [k for k, t in TRADES.items() if now > t.get("expires", 0)]:
        TRADES.pop(tid, None)
    for tid, t in TRADES.items():
        if user_id in (t["a"], t["b"]):
            return t
    return None


def _trade_embed(t: dict, title: str = "🤝 Trade offer") -> discord.Embed:
    def side(uid: int, items: dict, coins: int, ok_flag: bool) -> str:
        bits = [f"{SHOP[i]['emoji']} {SHOP[i]['name']} ×{n}" for i, n in items.items() if n]
        if coins:
            bits.append(f"🪙 {coins:,} coins")
        body = "\n".join(f"-# {b}" for b in bits) if bits else "-# nothing yet"
        return f"**<@{uid}>** {'✅' if ok_flag else '⏳'}\n{body}"

    embed = fun(
        f"{side(t['a'], t['items_a'], t['coins_a'], t['conf_a'])}\n\n"
        f"↕️\n\n"
        f"{side(t['b'], t['items_b'], t['coins_b'], t['conf_b'])}\n\n"
        f"Both sides must run `{PREFIX}market tradeconfirm`. "
        f"Expires <t:{int(t['expires'])}:R>.",
        title,
    )
    embed.set_footer(text=f"Add: {PREFIX}market tradeadd <item> | {PREFIX}market tradecoins <amount> | {PREFIX}market tradecancel")
    return embed


def _trade_side(t: dict, uid: int) -> tuple[dict, str, str]:
    """Return (items, coins_key, confirm_key) for one participant."""
    if uid == t["a"]:
        return t["items_a"], "coins_a", "conf_a"
    return t["items_b"], "coins_b", "conf_b"


@market_group.command(name="trade", description="Start a trade with a member")
async def eco_trade(ctx: commands.Context, member: discord.Member) -> None:
    """Open a trade. Then add items/coins and both confirm."""
    if member.bot:
        await ctx.send(embed=err("Bots don't trade."))
        return
    if member.id == ctx.author.id:
        await ctx.send(embed=err("You can't trade with yourself."))
        return
    if _my_trade(ctx.author.id) or _my_trade(member.id):
        await ctx.send(embed=err("One of you already has a trade open. Finish or cancel it first."))
        return

    tid = _trade_id()
    TRADES[tid] = {
        "a": ctx.author.id, "b": member.id,
        "items_a": {}, "items_b": {},
        "coins_a": 0, "coins_b": 0,
        "conf_a": False, "conf_b": False,
        "expires": time.time() + TRADE_TTL,
        "channel": getattr(ctx.channel, "id", 0),
    }
    save_data()
    await ctx.send(content=member.mention, embed=_trade_embed(TRADES[tid]))


@market_group.command(name="tradeadd", description="Add an item to your side of the trade")
async def eco_tradeadd(ctx: commands.Context, item: str, amount: int = 1) -> None:
    """Usage: !market tradeadd shield 2"""
    t = _my_trade(ctx.author.id)
    if t is None:
        await ctx.send(embed=err(f"No open trade. Start one with `{PREFIX}market trade @user`."))
        return
    iid = _resolve_item(item)
    if iid is None:
        await ctx.send(embed=err(f"No such item. Try `{PREFIX}market inventory`."))
        return
    if amount < 1:
        await ctx.send(embed=err("Add at least 1."))
        return

    items, _, _ = _trade_side(t, ctx.author.id)
    if _owned(ctx.author.id, iid) < items.get(iid, 0) + amount:
        await ctx.send(embed=err(f"You only have **{_owned(ctx.author.id, iid)}** {SHOP[iid]['name']}."))
        return

    items[iid] = items.get(iid, 0) + amount
    t["conf_a"] = t["conf_b"] = False
    save_data()
    await ctx.send(embed=_trade_embed(t, "🤝 Trade updated"))


@market_group.command(name="tradecoins", description="Set how many coins you're offering")
async def eco_tradecoins(ctx: commands.Context, amount: int) -> None:
    """Usage: !market tradecoins 250 (0 clears)"""
    t = _my_trade(ctx.author.id)
    if t is None:
        await ctx.send(embed=err(f"No open trade. Start one with `{PREFIX}market trade @user`."))
        return
    if amount < 0:
        await ctx.send(embed=err("Use 0 to clear your coin offer."))
        return
    if amount > _eco(ctx.author.id)["bal"]:
        await ctx.send(embed=err(f"You only have {_coins(_eco(ctx.author.id)['bal'])}."))
        return

    _, coins_key, _ = _trade_side(t, ctx.author.id)
    t[coins_key] = amount
    t["conf_a"] = t["conf_b"] = False
    save_data()
    await ctx.send(embed=_trade_embed(t, "🤝 Trade updated"))


@market_group.command(name="tradeconfirm", description="Confirm the trade")
async def eco_tradeconfirm(ctx: commands.Context) -> None:
    """Both sides must confirm — then items and coins swap."""
    t = _my_trade(ctx.author.id)
    if t is None:
        await ctx.send(embed=err("No open trade to confirm."))
        return

    _, _, conf_key = _trade_side(t, ctx.author.id)
    t[conf_key] = True

    if not (t["conf_a"] and t["conf_b"]):
        save_data()
        other = t["b"] if ctx.author.id == t["a"] else t["a"]
        await ctx.send(embed=_trade_embed(t, "🤝 Waiting for confirmation"))
        await ctx.send(f"<@{other}> — confirm with `{PREFIX}market tradeconfirm`.")
        return

    # --- execute ---
    problems = []
    for uid, items, coins in ((t["a"], t["items_a"], t["coins_a"]),
                              (t["b"], t["items_b"], t["coins_b"])):
        for iid, n in items.items():
            if _owned(uid, iid) < n:
                problems.append(f"<@{uid}> no longer has **{n}× {SHOP[iid]['name']}**")
        if _eco(uid)["bal"] < coins:
            problems.append(f"<@{uid}> no longer has **{coins:,}** coins")

    if problems:
        TRADES.pop(next((k for k, v in TRADES.items() if v is t), ""), None)
        save_data()
        await ctx.send(embed=err("Trade cancelled — " + "; ".join(problems) + ".", "❌ Trade failed"))
        return

    for uid, other, items, coins in ((t["a"], t["b"], t["items_a"], t["coins_a"]),
                                     (t["b"], t["a"], t["items_b"], t["coins_b"])):
        for iid, n in items.items():
            _add_item(uid, iid, -n)
            _add_item(other, iid, n)
        if coins:
            _eco(uid)["bal"] -= coins
            _eco(other)["bal"] += coins

    for tid in [k for k, v in TRADES.items() if v is t]:
        TRADES.pop(tid, None)
    save_data()
    embed = ok("Trade complete. Items and coins have been swapped.", "🤝 Traded")
    embed.add_field(name=f"<@{t['a']}> gave", value=("nothing" if not t["items_a"] and not t["coins_a"] else
        ", ".join([f"{SHOP[i]['name']} ×{n}" for i, n in t["items_a"].items()] + ([f"{t['coins_a']:,} coins"] if t["coins_a"] else []))))
    embed.add_field(name=f"<@{t['b']}> gave", value=("nothing" if not t["items_b"] and not t["coins_b"] else
        ", ".join([f"{SHOP[i]['name']} ×{n}" for i, n in t["items_b"].items()] + ([f"{t['coins_b']:,} coins"] if t["coins_b"] else []))))
    await ctx.send(embed=embed)


@market_group.command(name="tradecancel", description="Cancel your open trade")
async def eco_tradecancel(ctx: commands.Context) -> None:
    """Cancel and release both sides."""
    t = _my_trade(ctx.author.id)
    if t is None:
        await ctx.send(embed=err("No open trade."))
        return
    for tid in [k for k, v in TRADES.items() if v is t]:
        TRADES.pop(tid, None)
    save_data()
    other = t["b"] if ctx.author.id == t["a"] else t["a"]
    await ctx.send(embed=info(f"Trade cancelled by {ctx.author.mention}. <@{other}> is free again.", "❌ Cancelled"))


# ---------------------------------------------------------------------------
# Short prefix shortcuts
# ---------------------------------------------------------------------------
# Hybrid: both !shop and /shop work. Each costs one of Discord's 100 top-level
# slash slots, and delegates to the real implementation in /market.


@bot.command(name="shop")
async def shop_shortcut(ctx: commands.Context) -> None:
    """Shortcut for !market shop."""
    await eco_shop.callback(ctx)          # type: ignore[union-attr]


@bot.command(name="wallet", aliases=["bal"])
async def wallet_shortcut(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """Shortcut for !eco balance — shows a wallet."""
    await eco_balance.callback(ctx, member)   # type: ignore[union-attr]


@bot.command(name="inv")
async def inv_shortcut(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """Shortcut for !market inventory."""
    await eco_inventory.callback(ctx, member)   # type: ignore[union-attr]


# ===========================================================================
# 7c. WELCOME (auto-role + owner DM) AND THE YOUTUBER COLLECTING GAME
# ===========================================================================
#
# Prefix-only on purpose: the bot sits at 98/100 top-level slash commands, so a
# new group would leave one slot before Discord starts rejecting the whole sync.

YT_EVERY_MESSAGES = 30        # a YouTuber drop every 30 messages
PROMO_EVERY_MESSAGES = 80     # support message every 80 messages
PROMO_TEXT = "Want to support us? Join the server → https://discord.gg/a2zDpWpXbu"
RARITY_ORDER = ["legendary", "epic", "rare", "common"]

YOUTUBERS: list[dict] = [
    {"id": "mrbeast", "name": "MrBeast", "emoji": "🦁", "rarity": "legendary", "handle": "MrBeast", "verified_handle": True,
     "aliases": ["mr beast", "jimmy donaldson"], "hint": "Massive challenges, bigger giveaways", "verified_handle": True, "image": "https://yt3.googleusercontent.com/nxYrc_1_2f77DoBadyxMTmv7ZpRZapHR5jbuYe7PlPd5cIRJxtNNEYyOC0ZsxaDyJJzXrnJiuDE"},
    {"id": "pewdiepie", "name": "PewDiePie", "emoji": "👑", "rarity": "legendary", "handle": "PewDiePie", "verified_handle": True,
     "aliases": ["pewds", "felix"], "hint": "The most-subscribed individual for years", "verified_handle": True, "image": "https://yt3.googleusercontent.com/vik8mAiwHQbXiFyKfZ3__p55_VBdGvwxPpuPJBBwdbF0PjJxikXhrP-C3nLQAMAxGNd_-xQCIg"},
    {"id": "markrober", "name": "Mark Rober", "emoji": "🔬", "rarity": "epic", "handle": "MarkRober", "verified_handle": True,
     "aliases": ["mark rober", "rober"], "hint": "Ex-NASA engineer, builds ridiculous science", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_ksXY2REjZ6gYKSgnWT5jC_zT9mX900vyFtVinR8KbHww"},
    {"id": "ksi", "name": "KSI", "emoji": "🥊", "rarity": "epic", "handle": "KSI", "verified_handle": True,
     "aliases": ["jj olatunji"], "hint": "Sidemen co-founder, boxing matches, music", "verified_handle": True, "image": "https://yt3.googleusercontent.com/2f8wOz76TImPcmiuUYSgJQbQnjEKXlD01_kw284BOI_DrQS4tYS6Q97DMW-yffRT-pVYIs6a"},
    {"id": "loganpaul", "name": "Logan Paul", "emoji": "🍾", "rarity": "rare", "handle": "LoganPaul", "verified_handle": True,
     "aliases": ["logan"], "hint": "WWE wrestler turned podcast host", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_ltcpgwsF77fVG5xlQpHtPczqs4j60VkUzbtBrDBP_8QFY"},
    {"id": "dudeperfect", "name": "Dude Perfect", "emoji": "🏀", "rarity": "epic", "handle": "DudePerfect", "verified_handle": True,
     "aliases": ["dudes"], "hint": "Five friends, impossible trick shots", "verified_handle": True, "image": "https://yt3.googleusercontent.com/nZRsCgyfOVFhBzY-YFV8AhdMcYAybNZ8uttjcsrUGOnGRSVF5yKqRh6XHIs_o03TcbixvlOZ"},
    {"id": "dream", "name": "Dream", "emoji": "💚", "rarity": "epic", "handle": "dream", "verified_handle": True,
     "aliases": [], "hint": "Minecraft manhunt, green smiley mask", "verified_handle": True, "image": "https://yt3.googleusercontent.com/In7JtEzLm2klae8nEa04D9OEYn_Sz8DUCEEs3lon3db0d2B7Ng4-jNRWv3C5hetujaqAj9mwBg"},
    {"id": "technoblade", "name": "Technoblade", "emoji": "🐷", "rarity": "legendary", "handle": "Technothepig", "verified_handle": True,
     "aliases": ["techno", "technoblade"], "hint": "The Blade never dies", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_lrcAGP3htFIscbmyoevZ_YtEXgpuW1YvtnCs5PY4CK0NA"},
    {"id": "jacksepticeye", "name": "Jacksepticeye", "emoji": "🎙", "rarity": "rare", "handle": "jacksepticeye", "verified_handle": True,
     "aliases": ["jack septic eye", "sean"], "hint": "Irish, very loud, PMA", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_m7K306sLhJfQqGAMnuHdEBTwdqBA4gVTGa_FtEmarXd34"},
    {"id": "moistcr1tikal", "name": "MoistCr1TiKaL", "emoji": "🥤", "rarity": "rare", "handle": "penguinz0", "verified_handle": True,
     "aliases": ["cr1tikal", "critical", "penguinz0", "moist"], "hint": "Deadpan white t-shirt guy", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_kOWn68FmChjExAEGw0vjLBpiP907ccNT5wASHcBjZeEuA"},
    {"id": "vanoss", "name": "VanossGaming", "emoji": "🦉", "rarity": "rare", "handle": "VanossGaming", "verified_handle": True,
     "aliases": ["vanoss"], "hint": "Owl mask, GTA and Gmod chaos", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_mrzXEes8j0Li9x1M2wO0dif1mW10t_lmgrDcxllRfaJNE"},
    {"id": "dantdm", "name": "DanTDM", "emoji": "💎", "rarity": "rare", "handle": "DanTDM", "verified_handle": True,
     "aliases": ["dan tdm", "the diamond minecart"], "hint": "Blue hair, Minecraft royalty", "verified_handle": True, "image": "https://yt3.googleusercontent.com/1IPv4TRdl3RaT1HEsqdvjzqA0OvBHbVxZFt2U5QZHKDgbEGosdazeBqyJH9ZU5rhs9kfC8dGXRc"},
    {"id": "sssniperwolf", "name": "SSSniperWolf", "emoji": "🐺", "rarity": "rare", "handle": "SSSniperWolf", "verified_handle": True,
     "aliases": ["sniperwolf", "lia"], "hint": "Reaction videos, wolf in the name", "verified_handle": True, "image": "https://yt3.googleusercontent.com/zmwPW6LtafadphG0c5qdxTY11Tx6hGwMCiBVQGrsDQRjf2-5oGlC_hPawSrmbNk5mo5Xpx9rag"},
    {"id": "ryantrahan", "name": "Ryan Trahan", "emoji": "🍞", "rarity": "epic", "handle": "RyanTrahan", "verified_handle": True,
     "aliases": ["ryan"], "hint": "Travelled across America on one penny a day", "verified_handle": True, "image": "https://yt3.googleusercontent.com/fiJrCXLTjjY531uelhbpUD21Cb0iMb6vF21M6-H7ZhjMZPe2cAkIeB9yWUHtENkFhq1F3oVbgg"},
    {"id": "airrack", "name": "Airrack", "emoji": "🎈", "rarity": "rare", "handle": "airrack", "verified_handle": True,
     "aliases": [], "hint": "Rented an entire island, absurd stunts", "verified_handle": True, "image": "https://yt3.googleusercontent.com/B6mcXnYXqha3Aaofo5J_jqP6XBUEW9GvMQMNGvwFN93UvNwF7kdlKNnxEQ5HBmYHpRq-SBogxg"},
    {"id": "mkbhd", "name": "Marques Brownlee", "emoji": "📱", "rarity": "epic", "handle": "mkbhd", "verified_handle": True,
     "aliases": ["mkbhd", "marques"], "hint": "The phone review guy, crisp studio", "verified_handle": True, "image": "https://yt3.googleusercontent.com/qu4TmIaYUlS41-dJ9gZ7DUR3nilvmB5_11i6OKSdvNnBNiyOusZP1bMN6ICnuxtjFBb6ioKgRQ"},
    {"id": "unspeakable", "name": "Unspeakable", "emoji": "🧢", "rarity": "common", "handle": "Unspeakable", "verified_handle": True,
     "aliases": [], "hint": "Blue cap, insane challenges", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_l9fWjJ_HbQgKpYTpi5Y21Cwow2-m0OBsxwzXyf6CE28ro"},
    {"id": "lazarbeam", "name": "LazarBeam", "emoji": "🦘", "rarity": "common", "handle": "LazarBeam", "verified_handle": True,
     "aliases": ["lannan"], "hint": "Australian, Fortnite and bad ideas", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_kaAARWaab8Y9Jt3yWZb2IKs4qgJSHAye7qdbz2VfXacoE"},
    {"id": "sidemen", "name": "Sidemen", "emoji": "⚽", "rarity": "epic", "handle": "Sidemen", "verified_handle": True,
     "aliases": ["the sidemen"], "hint": "Seven British lads, charity matches", "verified_handle": True, "image": "https://yt3.googleusercontent.com/xVXPh2t4Z7pYetsrxf_paFtTQ7SOGHmx1WlRzZVTJ5S2cPAsUOtZRLisFFlnvQPnKAoIur0X"},
    {"id": "mrwhosetheboss", "name": "Mrwhosetheboss", "emoji": "🔌", "rarity": "rare", "handle": "Mrwhosetheboss", "verified_handle": True,
     "aliases": ["arun"], "hint": "British tech reviews, very orange set", "verified_handle": True, "image": "https://yt3.googleusercontent.com/QFI5OsUuSRHV-YpwksnVqpqWC19gjU55smnxPzLVU5Y5ohqKIkxq21nV_VfBJhvanYeMBot21A"},
    {"id": "kryvora", "name": "Kryvora", "emoji": "🎬", "rarity": "legendary", "handle": "Kryvora", "subs": 351,
     "aliases": [], "hint": "351 subscribers — and climbing", "verified_handle": True, "image": "https://yt3.googleusercontent.com/NtefgeaqSvXRWOClFFOKSWcDS1Epb3OL94ChlxRRNy7nepsDfykRaCnBVpksDAcSJsaOGRvp"},
    {"id": "ninja", "name": "Ninja", "emoji": "🎬", "rarity": "legendary", "handle": "Ninja",
     "aliases": [], "hint": "The blue-haired Fortnite pro who blew up on Twitch", "verified_handle": True, "image": "https://yt3.googleusercontent.com/U1fckzNGBn8FcM29b2TkMMzWPb_AZaFFme90rACZA_rux_aZczVzDMLpTkmu1GroycEcbcgM"},
    {"id": "pokimane", "name": "Pokimane", "emoji": "🎬", "rarity": "legendary", "handle": "pokimane",
     "aliases": [], "hint": "One of Twitch's most-followed streamers", "verified_handle": True, "image": "https://yt3.googleusercontent.com/zLnHIkM51I6geJNta534_0eFyjKkvMMKuQB_GJhmm7qmOS_J0Kx-fHgaSP0Q7tjSrHBg803wbpE"},
    {"id": "xqc", "name": "xQc", "emoji": "🎬", "rarity": "legendary", "handle": "xQc",
     "aliases": [], "hint": "Overwatch pro turned chaotic variety streamer", "verified_handle": True, "image": "https://yt3.googleusercontent.com/PMeukBwPjWGLxnGauK3n8e41PbKZtQPJ-LLUnlmnCBldo7h-Bi358zmDptx4PFmO-4N7o355Lg"},
    {"id": "ludwig", "name": "Ludwig", "emoji": "🎬", "rarity": "legendary", "handle": "Ludwig",
     "aliases": [], "hint": "Chess boxing and Mogul Chessboxing", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_nBvD2_i9JPqMIZoH-3Pct438PAEd1d4rLEd1LCCLEEmKc"},
    {"id": "valkyrae", "name": "Valkyrae", "emoji": "🎬", "rarity": "epic", "handle": "Valkyrae",
     "aliases": [], "hint": "100 Thieves co-owner, Among Us queen", "verified_handle": True, "image": "https://yt3.googleusercontent.com/BEeAjAhce4iNmxLeyeEldK0vUwotb6lU4m0ZRjX-GvagXQpWlhlcY_c7RxtfHhwlcy-N8-ZTUg"},
    {"id": "sykkuno", "name": "Sykkuno", "emoji": "🎬", "rarity": "epic", "handle": "Sykkuno",
     "aliases": [], "hint": "Soft-spoken, defies every streaming expectation", "verified_handle": True, "image": "https://yt3.googleusercontent.com/OG5cPGb5BWnM53McZo2oSeiiibA3FNyFVJKFSL6YfbRWjepWxRZBKq9g-ydBgcWIhndla7EC_w"},
    {"id": "disguisedtoast", "name": "Disguised Toast", "emoji": "🎬", "rarity": "epic", "handle": "DisguisedToast",
     "aliases": [], "hint": "Card games, then everything else", "verified_handle": True, "image": "https://yt3.googleusercontent.com/dFi9dtsGd8bcJtIsTMNnLNChfn-IlPlqdqiU9_ofPmUi2qrrP_0o1RGmpcxaCvf3lKv8KvywVg"},
    {"id": "timthetatman", "name": "TimTheTatman", "emoji": "🎬", "rarity": "epic", "handle": "TimTheTatman",
     "aliases": [], "hint": "Big laugh, bigger Warzone plays", "verified_handle": True, "image": "https://yt3.googleusercontent.com/WQmLLfBXgZ5axWYZbRgBsSrpePHVP-70gwnU0IWKz1o-7VeAZ-O1fCqYlz9r296mU5ltqgKgGA"},
    {"id": "drdisrespect", "name": "Dr Disrespect", "emoji": "🎬", "rarity": "legendary", "handle": "DrDisrespect",
     "aliases": [], "hint": "Two-time back-to-back champion", "verified_handle": True, "image": "https://yt3.googleusercontent.com/_0_SuenjzMocr2OTOHbGjEin5FcHOy-vRroLcEZtj0WfUMEQXVQqbtEuRaa-tIewyjbAkffR"},
    {"id": "hasanabi", "name": "HasanAbi", "emoji": "🎬", "rarity": "epic", "handle": "HasanAbi",
     "aliases": [], "hint": "Politics and reaction streams, very loud", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_n5ebqncYr_RQi6dwWsZ_oZtI4M6MsC7d_jjCNYpp5Et68"},
    {"id": "sypherpk", "name": "SypherPK", "emoji": "🎬", "rarity": "rare", "handle": "SypherPK",
     "aliases": [], "hint": "Fortnite tips with a calming voice", "verified_handle": True, "image": "https://yt3.googleusercontent.com/obTtPNyUpQf3BrbkchYmndABRVJR4FqVslO6ahW_T8tD3prxnswFFvmS6onB1MS62clf1hutz6o"},
    {"id": "nickmercs", "name": "NICKMERCS", "emoji": "🎬", "rarity": "rare", "handle": "NICKMERCS",
     "aliases": [], "hint": "MNM gaming, Warzone drops", "verified_handle": True, "image": "https://yt3.googleusercontent.com/zDlHdBVWPQkUwFhs-sNHs00-DtFWZ523BfpJQ0evXftiIXr5lGS8l2-6DHBybuOB3hZSkqbEfg"},
    {"id": "courage", "name": "CouRage", "emoji": "🎬", "rarity": "rare", "handle": "couragejd",
     "aliases": [], "hint": "High-energy casting turned streaming", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_moDsebZSiQzpsHf6nAHCtuiS6Q-hD-oIVVOzngVUwXPj0"},
    {"id": "drlupo", "name": "DrLupo", "emoji": "🎬", "rarity": "rare", "handle": "DrLupo",
     "aliases": [], "hint": "Charity streams, calm aim", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_mrPwJojxS9F7m1kzaDreQPXcWWnGYm1ZZHPYjVh6mhFgo"},
    {"id": "summit1g", "name": "summit1g", "emoji": "🎬", "rarity": "rare", "handle": "summit1g",
     "aliases": [], "hint": "Counter-Strike veteran, variety now", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_l-fF6fxRLYK5btlh-Xfpj6eKhUHSxbSe_6-GljJO5rfYk"},
    {"id": "jerma985", "name": "Jerma985", "emoji": "🎬", "rarity": "epic", "handle": "Jerma985",
     "aliases": [], "hint": "The one who is definitely a real person", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_kCqAmQlk_TDrs8-MvVmF3TtCpOV4ydXkS8aTzEEgDSiv8"},
    {"id": "northernlion", "name": "Northernlion", "emoji": "🎬", "rarity": "rare", "handle": "Northernlion",
     "aliases": [], "hint": "Binding of Isaac forever", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_mZSSRynYDl-MtAWGJNtmT9jCjFc4MWUPo5_5gGaErnfA"},
    {"id": "tommyinnit", "name": "TommyInnit", "emoji": "🎬", "rarity": "epic", "handle": "TommyInnit",
     "aliases": [], "hint": "Loud British Minecraft chaos", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_nKI4I6HlD1WXXXLig8UdltE92jpUSW6ng8P0cUUPUhKzw"},
    {"id": "wilbursoot", "name": "Wilbur Soot", "emoji": "🎬", "rarity": "epic", "handle": "WilburSoot",
     "aliases": [], "hint": "Musician and Minecraft storyteller", "verified_handle": True, "image": "https://yt3.googleusercontent.com/vVSOylltdRg4-qzoUARVx8Y4Sl5HgS931RbDzWPbPpPLs2Q1ksYBZ6NlWEgEOayiBgHBwJwEWDU"},
    {"id": "quackity", "name": "Quackity", "emoji": "🎬", "rarity": "rare", "handle": "Quackity",
     "aliases": [], "hint": "Spanish and English, endless projects", "verified_handle": True, "image": "https://yt3.googleusercontent.com/txw2-fUANYre7lGfJzMQf4mHnO6vgVavREPCQhAJu3mZaVt5qiBrVvQ8dRBAUt3xc6Rjk5pB"},
    {"id": "georgenotfound", "name": "GeorgeNotFound", "emoji": "🎬", "rarity": "rare", "handle": "GeorgeNotFound",
     "aliases": [], "hint": "Dream's colour-blind friend", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_m1rQBE9mRK7nnv532ja0Djt3DazkS7PwoHlEuvexK81Qs"},
    {"id": "sapnap", "name": "Sapnap", "emoji": "🎬", "rarity": "rare", "handle": "Sapnap",
     "aliases": [], "hint": "Minecraft PvP, green and orange", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_kgPyP9SDWY6nqraEhDZx0zOtc4KzNplc7MZrCz3ghd8A"},
    {"id": "karljacobs", "name": "Karl Jacobs", "emoji": "🎬", "rarity": "rare", "handle": "KarlJacobs",
     "aliases": [], "hint": "Tales from the SMP, bright hoodies", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_mXZLcu3tnFrCoCbTN0zCJheydnbG13PWI-a4urQZrqZQ"},
    {"id": "tubbo", "name": "Tubbo", "emoji": "🎬", "rarity": "common", "handle": "Tubbo",
     "aliases": [], "hint": "Bees, nukes and Minecraft", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_nZT5KreUXUL4Yp8hLMsZnDweb8-NGKBkXXT2Yc5KoK7dA"},
    {"id": "ranboo", "name": "Ranboo", "emoji": "🎬", "rarity": "rare", "handle": "Ranboo",
     "aliases": [], "hint": "Memory-loss jokes and genloss", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_nU-7qBH4MkvXhxPJ-MRApIb8_myr4-xq61STOHrLGUpg"},
    {"id": "philza", "name": "Philza", "emoji": "🎬", "rarity": "rare", "handle": "Philza",
     "aliases": [], "hint": "Hardcore Minecraft, crow father", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ioNLqg7_tT-ByG1l_GbjV6yNnbkfharWNAeNP_F4QEeALwF5aduS4C387bSDfGE8iDIzO4sVTw"},
    {"id": "corpsehusband", "name": "Corpse Husband", "emoji": "🎬", "rarity": "epic", "handle": "CorpseHusband",
     "aliases": [], "hint": "That voice, no face", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_nd_hFnUHAASvFICHe3BJr7ktacJJemBQ6iXfswNW5wR-0"},
    {"id": "preston", "name": "Preston", "emoji": "🎬", "rarity": "common", "handle": "PrestonPlayz",
     "aliases": [], "hint": "Minecraft and Fortnite challenges", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_lsdcmmUcwdYIBXTz4H3bae3QalHQcbCHg9aJs6ve4HZZM"},
    {"id": "codyko", "name": "Cody Ko", "emoji": "🎬", "rarity": "rare", "handle": "codyko",
     "aliases": [], "hint": "That's cringe, commentary king", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_kBqMZqaPB_MqoFYJUCPQYvyTF0xswg5LG8CKomt5wlgZg"},
    {"id": "noelmiller", "name": "Noel Miller", "emoji": "🎬", "rarity": "common", "handle": "NoelMiller",
     "aliases": [], "hint": "Cody's podcast partner in crime", "verified_handle": True, "image": "https://yt3.googleusercontent.com/6BWV2pyBEcJIgbzxCAHQX0EQtqRD23vyZsaUrHwAS2oPSuNPvOI5nELBB6fJPQA1xaxxTnTP"},
    {"id": "kurtisconner", "name": "Kurtis Conner", "emoji": "🎬", "rarity": "rare", "handle": "kurtisconner",
     "aliases": [], "hint": "Canadian commentary, big hair", "verified_handle": True, "image": "https://yt3.googleusercontent.com/gymXnzJs6g7N3U1ferseSCoMaiq05JOskMHcqrIaJ2clxbJY4bNaivEdxIAufhoa20XIVnnLig"},
    {"id": "dannygonzalez", "name": "Danny Gonzalez", "emoji": "🎬", "rarity": "rare", "handle": "dannygonzalez",
     "aliases": [], "hint": "Greg, and questionable content", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_kqdMbZ32UBjXkldPXNZTXuhQWMMWCPS_2YueoeiOlktQ0"},
    {"id": "drewgooden", "name": "Drew Gooden", "emoji": "🎬", "rarity": "rare", "handle": "drewgooden",
     "aliases": [], "hint": "Road work ahead? Deadpan reviews", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_meVweJTuxidVbea_mHLmv6DrVou5pfOKil3fg5BrJysg"},
    {"id": "jarvisjohnson", "name": "Jarvis Johnson", "emoji": "🎬", "rarity": "rare", "handle": "JarvisJohnson",
     "aliases": [], "hint": "Ex-tech, now commentary gold", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_mrS55KGO2FnGxvpJTKfSidRgyRY4MSVEj5dt10KUHaz1g"},
    {"id": "eddyburback", "name": "Eddy Burback", "emoji": "🎬", "rarity": "common", "handle": "eddyburback",
     "aliases": [], "hint": "Theme parks and internet rabbit holes", "verified_handle": True, "image": "https://yt3.googleusercontent.com/aBhyHi5ajOdhOA44JjECJmbEg1UYdQOqjQudF-rLOA5I37gwIVyAH664t6UCD4NRA9-gCYtG"},
    {"id": "philipdefranco", "name": "Philip DeFranco", "emoji": "🎬", "rarity": "epic", "handle": "PhilipDeFranco",
     "aliases": [], "hint": "Daily news, 'sup you beautiful bastards", "verified_handle": True, "image": "https://yt3.googleusercontent.com/EVLSNMtuPc2KUy44v0kWydLd-Chv8D_CpyvyB6g4Ol8HM-51jxEzUCNo1oj9RtMmB5cC0fw6pQ"},
    {"id": "h3podcast", "name": "H3 Podcast", "emoji": "🎬", "rarity": "rare", "handle": "H3Podcast",
     "aliases": [], "hint": "Ethan and Hila, long-form pods", "verified_handle": True, "image": "https://yt3.googleusercontent.com/pAs36K_9aufyo8lveD9vjh02dRWPbsiZovqp6gxcIM6jIusLhwS2eU1VOMHlLyOT8UJ2FPKG6-I"},
    {"id": "dharmann", "name": "Dhar Mann", "emoji": "🎬", "rarity": "common", "handle": "DharMann",
     "aliases": [], "hint": "So you see, morals are important", "verified_handle": True, "image": "https://yt3.googleusercontent.com/osxs7UlkTYpb0Ug57x02xu87r5jRTLh8q7LIsBEPJaqoplqfHSdSN3xi86AEetbJBvXFO1qonQ"},
    {"id": "ryanhiga", "name": "Ryan Higa", "emoji": "🎬", "rarity": "rare", "handle": "RyanHiga",
     "aliases": [], "hint": "NigaHiga, the OG of YouTube comedy", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_nMUN37skTBXBLde59aWMknwocv8-yZazE3Q_vUPuBSGJY"},
    {"id": "zachking", "name": "Zach King", "emoji": "🎬", "rarity": "epic", "handle": "ZachKing",
     "aliases": [], "hint": "Magic vines, digital illusions", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_kik7i7hId8EjFMERTw3_j8ODyhoot8JF3iUJRs53htOJc"},
    {"id": "safiyanygaard", "name": "Safiya Nygaard", "emoji": "🎬", "rarity": "rare", "handle": "SafiyaNygaard",
     "aliases": [], "hint": "Bad makeup science and experiments", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_kWVZIZfrF5u_NlubEAQgXoegyKOPih60YMyYxWtCGFkxo"},
    {"id": "simplynailogical", "name": "Simply Nailogical", "emoji": "🎬", "rarity": "common", "handle": "SimplyNailogical",
     "aliases": [], "hint": "Holo, and nail art chaos", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_n7DQWXbtL-nFJVzhc6acqWogx-A0zNRzQ6LK2YachYCMA"},
    {"id": "goodmythicalmorning", "name": "Good Mythical Morning", "emoji": "🎬", "rarity": "epic", "handle": "GoodMythicalMorning",
     "aliases": [], "hint": "Rhett and Link, daily morning show", "verified_handle": True, "image": "https://yt3.googleusercontent.com/wgE-FDE-6LkWcVtmWpUipGSttE3CI-hYTJ0ICSatwVUbvJPJQQ32x0iEdLP5UOeD03wH6UlV"},
    {"id": "caseyneistat", "name": "Casey Neistat", "emoji": "🎬", "rarity": "epic", "handle": "CaseyNeistat",
     "aliases": [], "hint": "Boogie board, NYC, storytelling", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_n4AHNRd0upuWqg3NZq4iXWP5JSbnKHh_nbzhOmgGzUc3k"},
    {"id": "tomscott", "name": "Tom Scott", "emoji": "🎬", "rarity": "epic", "handle": "TomScottGo",
     "aliases": [], "hint": "Things you might not know, and a red shirt", "verified_handle": True, "image": "https://yt3.googleusercontent.com/WxHs0Jf1Jp_4ZU84wxnRL0owNHkzaLUEiD-GIfgCrVjZ0JhgriPTdPfGrkf-U7zwIs5zQl9ccg"},
    {"id": "vsauce", "name": "Vsauce", "emoji": "🎬", "rarity": "legendary", "handle": "Vsauce",
     "aliases": [], "hint": "Hey, Vsauce, Michael here", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_mpYedipdXUXCKkwjQEeFrepFlDHZ0LiczqWeKyG0YmJvA"},
    {"id": "veritasium", "name": "Veritasium", "emoji": "🎬", "rarity": "epic", "handle": "veritasium",
     "aliases": [], "hint": "Science with a twisty payoff", "verified_handle": True, "image": "https://yt3.googleusercontent.com/7vCbvtCqtjQ3YLgsJt7Y952MQV1sBvhllSCSxHP8_sVZdcPCBrITfhkN2RdyCuwPnsByq-1GoA"},
    {"id": "kurzgesagt", "name": "Kurzgesagt", "emoji": "🎬", "rarity": "epic", "handle": "kurzgesagt",
     "aliases": [], "hint": "Birds explaining the universe", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_n1Ribd7LwdP_qKtqWL3ZDfIgv9M1d6g78VwpHGXVR2Ir4"},
    {"id": "smartereveryday", "name": "SmarterEveryDay", "emoji": "🎬", "rarity": "rare", "handle": "smartereveryday",
     "aliases": [], "hint": "Slow-motion science, Southern drawl", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_l59Ewmp0DHZBRWbY9dVqjd2_mWwvrn8ad0bJfmdbMRYcA"},
    {"id": "numberphile", "name": "Numberphile", "emoji": "🎬", "rarity": "rare", "handle": "numberphile",
     "aliases": [], "hint": "Brown paper, big numbers", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_nmbQSAGKk1OZCBBf_sPJqLoFfYOVDWRDzALocBjGQtHeI"},
    {"id": "computerphile", "name": "Computerphile", "emoji": "🎬", "rarity": "rare", "handle": "Computerphile",
     "aliases": [], "hint": "CS concepts on a whiteboard", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ebHMyRfch3u2UTZN1WQJDp9J5U7o38T_WnGkd2QhAIQwBgvozdaOCOnfDMtngtoHWutJvLl4i0c"},
    {"id": "stevemould", "name": "Steve Mould", "emoji": "🎬", "rarity": "rare", "handle": "SteveMould",
     "aliases": [], "hint": "Physics toys and curiosity", "verified_handle": True, "image": "https://yt3.googleusercontent.com/iX-akiHlJYuPDq4YVBO83cfjWW0aQefdewmI326XVhZkzxnS3MrqNVi49J33jLBw5LR_ZVyKFA"},
    {"id": "mattparker", "name": "Matt Parker", "emoji": "🎬", "rarity": "rare", "handle": "standupmaths",
     "aliases": [], "hint": "Stand-up maths, Pi Day records", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_kH1XY27N-S65HtyJ97eLeiYGSqanZuuVP2NgTzBt081h4"},
    {"id": "kylehill", "name": "Kyle Hill", "emoji": "🎬", "rarity": "rare", "handle": "KyleHill",
     "aliases": [], "hint": "Half as interesting science", "verified_handle": True, "image": "https://yt3.googleusercontent.com/zxmNBADieDFpeXt8P99RWNrnpev6QxWl4tECz4f_pL_md_AH_GFdHb27269nH76jbzW3_xfGWQ"},
    {"id": "electroboom", "name": "ElectroBOOM", "emoji": "🎬", "rarity": "rare", "handle": "ElectroBOOM",
     "aliases": [], "hint": "Electricity, and pain", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_nnG7-mZVY0oCnbM1yY_pGC_uOA-AoWYlpvDI9kOW5JDFE"},
    {"id": "minutephysics", "name": "MinutePhysics", "emoji": "🎬", "rarity": "common", "handle": "minutephysics",
     "aliases": [], "hint": "Fast whiteboard physics", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_mNlRy8Ablr-4VtAT6eDe7ED-3tfNFZ0FwhEYdtc6B_oQ"},
    {"id": "linustechtips", "name": "Linus Tech Tips", "emoji": "🎬", "rarity": "legendary", "handle": "LinusTechTips",
     "aliases": [], "hint": "Drop test, and many cables", "verified_handle": True, "image": "https://yt3.googleusercontent.com/gnvYLhXy8FAlPXZ2RTrkrgj-5kyt0vdE2FUGVOiKGdEZIa-wN5A-7nwZBlWJLzUMmoh1NWAU"},
    {"id": "jayztwocents", "name": "JayzTwoCents", "emoji": "🎬", "rarity": "rare", "handle": "JayzTwoCents",
     "aliases": [], "hint": "PC building and water cooling", "verified_handle": True, "image": "https://yt3.googleusercontent.com/60ZHdHfspX1q6YI8_RW8Zz8fyR8Ne5aDHIwQ0TGN-vFkBWp5J1htI2VsLQQsnVoQbGhIxmJ3lQ"},
    {"id": "gamersnexus", "name": "Gamers Nexus", "emoji": "🎬", "rarity": "rare", "handle": "GamersNexus",
     "aliases": [], "hint": "Thermals and charts, very thorough", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_n50Rj8oqwUnusv4I6_DllKflZrSdSxmXhYvpHs0hOEj5o"},
    {"id": "paulshardware", "name": "Paul's Hardware", "emoji": "🎬", "rarity": "common", "handle": "paulshardware",
     "aliases": [], "hint": "Build guides and news", "verified_handle": True, "image": "https://yt3.googleusercontent.com/t_F9HmCxAa7sFI-5QOHd2S6Wloo75URzMU5DGr_v-vNGumC_RehLhPdyE-1XNhN5V_zXNJKxTZU"},
    {"id": "austinevans", "name": "Austin Evans", "emoji": "🎬", "rarity": "rare", "handle": "austinevans",
     "aliases": [], "hint": "Consumer tech, lots of phones", "verified_handle": True, "image": "https://yt3.googleusercontent.com/bJFry2IjWTvfFjpg3Cg4lY6n-7Qcp-sHUB3zCFZnQ0AzyBN56tW3LMqryA8EAAHH24VZCrWh7xI"},
    {"id": "dave2d", "name": "Dave2D", "emoji": "🎬", "rarity": "rare", "handle": "Dave2D",
     "aliases": [], "hint": "Laptop reviews, calm voice", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_lltZkOAE5XVIlI8U5QVXmdASgYyJiJps-LkO-uQnTwLMQ"},
    {"id": "ijustine", "name": "iJustine", "emoji": "🎬", "rarity": "common", "handle": "iJustine",
     "aliases": [], "hint": "Apple everything, high energy", "verified_handle": True, "image": "https://yt3.googleusercontent.com/TyFX--bFsY4XVipOdLiWA-NK8X0iwocs9ViPuoSMddCEgwSCrGCPQdRIe5KhEwwmRTvPv6vpnA"},
    {"id": "unboxtherapy", "name": "Unbox Therapy", "emoji": "🎬", "rarity": "rare", "handle": "unboxtherapy",
     "aliases": [], "hint": "Gadgets and the bend test", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_mrdFKrYUtuMEqVUWPmtKSzy0weSdlawiMI2VPqP9yq1ks"},
    {"id": "jerryrigeverything", "name": "JerryRigEverything", "emoji": "🎬", "rarity": "rare", "handle": "JerryRigEverything",
     "aliases": [], "hint": "Scratches, burns and bends phones", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ebXyJhsgpfIHg4PXw3eSFTeSx6Ud1us26Gwgshe9jPBvSu82SpQkFmc1GK7q2Go2KJePYQ5Icg"},
    {"id": "snazzylabs", "name": "Snazzy Labs", "emoji": "🎬", "rarity": "common", "handle": "SnazzyLabs",
     "aliases": [], "hint": "Macs, and hacking them", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_nRmi_DsSmwPte9KlMxnmAATQsx-oxFs0RcrYiZR3A"},
    {"id": "fireship", "name": "Fireship", "emoji": "🎬", "rarity": "epic", "handle": "Fireship",
     "aliases": [], "hint": "100 seconds of anything, very fast", "verified_handle": True, "image": "https://yt3.googleusercontent.com/3fPNbkf_xPyCleq77ZhcxyeorY97NtMHVNUbaAON_RBDH9ydL4hJkjxC8x_4mpuopkB8oI7Ct6Y"},
    {"id": "theprimeagen", "name": "ThePrimeagen", "emoji": "🎬", "rarity": "rare", "handle": "ThePrimeagen",
     "aliases": [], "hint": "Vim, Rust and strong opinions", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_laY82JAzs_2edBDxrxLgLWshhMK04SpAqOfoEzexOBZg"},
    {"id": "michaelreeves", "name": "Michael Reeves", "emoji": "🎬", "rarity": "epic", "handle": "MichaelReeves",
     "aliases": [], "hint": "Robots that should not exist", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_nA1CW3Etd_zH2e9n5Fa2SgqXm173tL0rHCXaDY0wqRYwI"},
    {"id": "williamosman", "name": "William Osman", "emoji": "🎬", "rarity": "rare", "handle": "WilliamOsman",
     "aliases": [], "hint": "Questionable engineering, lasers", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_kLoSU3ge6hrBUXHxVeKMiGe4bdGS1wACFV0oFgWxDMKvj-"},
    {"id": "allenpan", "name": "Allen Pan", "emoji": "🎬", "rarity": "rare", "handle": "AllenPan",
     "aliases": [], "hint": "Sufficiently advanced, dinosaurs", "verified_handle": True, "image": "https://yt3.googleusercontent.com/aCeu02Md-3sk7Hc0wEkZybdmyDnosD4iLADnQ2izJ4-vOonyrBIQ1nUE2nz3iCDNfI3t_2hBYw"},
    {"id": "colinfurze", "name": "Colin Furze", "emoji": "🎬", "rarity": "epic", "handle": "colinfurze",
     "aliases": [], "hint": "Shed builds, flamethrowers, no safety", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_nx0_jjIdix_fYOdMrts1Qk3GsxLzurlxZecRi93qEw-js"},
    {"id": "thehacksmith", "name": "the Hacksmith", "emoji": "🎬", "rarity": "rare", "handle": "thehacksmith",
     "aliases": [], "hint": "Real-life superhero gadgets", "verified_handle": True, "image": "https://yt3.googleusercontent.com/XR_KbXvA6WHYHJQToJoKGGAG0Rj2BakhmWUx8xej3vObf-y1635Y-H4S8Hqlz44WQhMMCyNw1r4"},
    {"id": "stuffmadehere", "name": "Stuff Made Here", "emoji": "🎬", "rarity": "epic", "handle": "StuffMadeHere",
     "aliases": [], "hint": "Engineering that solves nothing", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_mzfzJ9E1WEzyt1YlPXemHOwGBBnVCKzXva_mzmS5qqMg"},
    {"id": "petersripol", "name": "Peter Sripol", "emoji": "🎬", "rarity": "rare", "handle": "PeterSripol",
     "aliases": [], "hint": "Homebuilt aircraft, near-disasters", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_lqvwFWs6oyR1P-70dGYS5asmr1X3hd2ZzUUcAqHHPuKbg"},
    {"id": "simonegiertz", "name": "Simone Giertz", "emoji": "🎬", "rarity": "rare", "handle": "SimoneGiertz",
     "aliases": [], "hint": "Queen of useless robots", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_llfi-8d2Zve1U9FXZPXZsKNB9_65U5gHwKRwAoHLOUDg"},
    {"id": "laurakampf", "name": "Laura Kampf", "emoji": "🎬", "rarity": "common", "handle": "LauraKampf",
     "aliases": [], "hint": "Woodworking and street finds", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_mptbQK6HlhnubRbIRaaRyg22Nx1fD-8OlJZzqFzP8Dig"},
    {"id": "ididathing", "name": "I did a thing", "emoji": "🎬", "rarity": "rare", "handle": "Ididathing",
     "aliases": [], "hint": "Absurd builds, Australian accent", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_mj5xe_kr7JYc4PDpmc3FaYasPAg5ups859rpzqeXnkuXg"},
    {"id": "howridiculous", "name": "How Ridiculous", "emoji": "🎬", "rarity": "common", "handle": "HowRidiculous",
     "aliases": [], "hint": "Dropping things from very high", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_kxmWfLMY_bKthwriveVb4LhWN9OLOYirTLQxPXqzqBmtg"},
    {"id": "flitetest", "name": "Flite Test", "emoji": "🎬", "rarity": "common", "handle": "FliteTest",
     "aliases": [], "hint": "Foam board planes everywhere", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_mEeMA5TaGXJZuUx-15_BqoEVJz87N4zIVTS-OUKMqGROo"},
    {"id": "nerdforge", "name": "Nerdforge", "emoji": "🎬", "rarity": "rare", "handle": "Nerdforge",
     "aliases": [], "hint": "Crafts, dioramas and armour", "verified_handle": True, "image": "https://yt3.googleusercontent.com/nvaYpZA8ePSNfJJ8QFLtpq42WSZcWUhaj8LyPFPS6X_-rQQbZjIIbxz9IKoBNjecjEu-37dqAQ"},
    {"id": "aphmau", "name": "Aphmau", "emoji": "🎬", "rarity": "common", "handle": "Aphmau",
     "aliases": [], "hint": "Minecraft roleplay, cats", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_kGFsd6S-kWwQvx_DobbU5MCwPc6Rvec6-fDVnjqiEW8mI"},
    {"id": "ssundee", "name": "SSundee", "emoji": "🎬", "rarity": "common", "handle": "SSundee",
     "aliases": [], "hint": "Modded Minecraft with friends", "verified_handle": True, "image": "https://yt3.googleusercontent.com/ytc/AIdro_m8dGmeU2bqMcUcJqK6j_CNescTudYadR4uWPsL9U62qlQ"},
]
YT_BY_ID = {y["id"]: y for y in YOUTUBERS}

SETTINGS: dict = {
    "autorole": {},
    "yt_channel": {},
    # !dailyping per guild: {gid: {time, tz, enabled, channel}}
    "dailyping": {},
    # last calendar date (YYYY-MM-DD) the daily board was posted, per guild
    "last_board_date": {},
}   # guild id -> role id / channel id
COLLECTIONS: dict[str, dict[str, int]] = {}          # user id -> {youtuber id: ts}
MSG_COUNTS: dict[str, int] = {}                      # guild id -> messages seen
YT_CURRENT: dict = {"id": "", "channel_id": 0, "spawned_at": 0.0}


def _yt_image(yt: dict) -> str:
    """Avatar for a creator.

    Order: manual override (!ytavatar) -> verified YouTube CDN avatar ->
    generated fallback. Every creator whose channel was verified carries its
    real avatar URL, so cards never depend on a rate-limited proxy.
    """
    override = SETTINGS.get("yt_avatar", {}).get(yt["id"])
    if override:
        return override
    if yt.get("image"):
        return yt["image"]
    return f"https://api.dicebear.com/9.x/bottts/png?size=512&seed={yt['id']}"


def _yt_emoji(yt: dict) -> str:
    """Emoji shown for a creator — a custom emoji if one was set with !ytemoji."""
    return SETTINGS.get("yt_emoji", {}).get(yt["id"]) or yt.get("emoji", "🎬")


def _current_yt() -> Optional[dict]:
    return YT_BY_ID.get(YT_CURRENT.get("id", ""))


def _yt_channel(guild: discord.Guild) -> Optional[discord.TextChannel]:
    cid = SETTINGS["yt_channel"].get(str(guild.id))
    if cid:
        ch = guild.get_channel(cid)
        if isinstance(ch, discord.TextChannel):
            return ch
    for needle in ("bot-commands", "bot", "youtube", "general"):
        for c in guild.text_channels:
            if needle in c.name.lower() and c.permissions_for(guild.me).send_messages:
                return c
    return guild.system_channel


def _rarity_counts(owned_ids) -> dict[str, int]:
    counts = {r: 0 for r in RARITY_ORDER}
    for yid in owned_ids:
        y = YT_BY_ID.get(yid)
        if y and y["rarity"] in counts:
            counts[y["rarity"]] += 1
    return counts


def _rarity_line(counts: dict[str, int]) -> str:
    return " · ".join(f"{r[0].upper()}{counts.get(r, 0)}" for r in RARITY_ORDER)


def _yt_embed(yt: dict, first_letter: bool = True) -> discord.Embed:
    parts = [
        f"{_yt_emoji(yt)} **Hint:** {yt['hint']}",
        f"**Rarity:** {yt['rarity']}",
    ]
    if yt.get("subs"):
        parts.append(f"**Subscribers:** {yt['subs']:,}")
    if first_letter:
        parts.append(f"**First letter:** `{yt['name'][0].upper()}`")
    parts.append("")
    parts.append(f"Guess with `{PREFIX}guess <name>` to collect them.")

    embed = discord.Embed(
        title="🎯 Who's this YouTuber?",
        description="\n".join(parts),
        colour=COLOUR_FUN,
    )
    embed.set_image(url=_yt_image(yt))
    embed.set_footer(text=f"{PREFIX}collection to see what you own · {PREFIX}ytlb for the leaderboard")
    return embed


async def _spawn_yt(guild: discord.Guild, channel: Optional[discord.TextChannel] = None) -> bool:
    """Post a new YouTuber and make them the one to guess."""
    ch = channel or _yt_channel(guild)
    if ch is None:
        return False

    pool = [y for y in YOUTUBERS if y["id"] != YT_CURRENT.get("id")] or YOUTUBERS
    yt = random.choice(pool)
    try:
        await ch.send(embed=_yt_embed(yt))
    except Exception as exc:
        print(f"Could not post YouTuber in {getattr(ch, 'name', '?')}: {exc}")
        return False

    YT_CURRENT["id"] = yt["id"]
    YT_CURRENT["channel_id"] = getattr(ch, "id", 0)
    YT_CURRENT["spawned_at"] = time.time()
    save_data()
    return True


async def _post_promo(guild: discord.Guild) -> None:
    ch = _yt_channel(guild)
    if ch is None:
        return
    try:
        await ch.send(PROMO_TEXT)
    except Exception as exc:
        print(f"Could not post promo in {getattr(ch, 'name', '?')}: {exc}")


@bot.command(name="yt")
async def yt_current(ctx: commands.Context) -> None:
    """Show the YouTuber up for grabs right now."""
    yt = _current_yt()
    if yt is None:
        await ctx.send(embed=info(
            f"Nothing to guess yet — a new YouTuber drops every "
            f"**{YT_EVERY_MESSAGES} messages**.", "🎯 Nothing yet"
        ))
        return
    embed = _yt_embed(yt)
    embed.title = "🎯 Current YouTuber"
    await ctx.send(embed=embed)


@bot.command(name="guess")
async def yt_guess(ctx: commands.Context, *, text: str = "") -> None:
    """Guess the current YouTuber's name to collect them."""
    yt = _current_yt()
    if yt is None:
        await ctx.send(embed=err(
            f"No YouTuber is active. One appears every {YT_EVERY_MESSAGES} messages."
        ))
        return
    if not text.strip():
        await ctx.send(embed=err(f"Usage: `{PREFIX}guess MrBeast` — check `{PREFIX}yt` for the hint."))
        return

    answers = {_core(yt["name"])} | {_core(a) for a in yt.get("aliases", [])}
    given = _core(text)
    if not given:
        await ctx.send(embed=err("That's not a name I can read."))
        return

    if given not in answers:
        await ctx.send(embed=err(
            f"Not **{_yt_emoji(yt)} the current YouTuber**.\n"
            f"-# Hint: {yt['hint']} · first letter `{yt['name'][0].upper()}`"
        ))
        return

    had = _owned_count(ctx.author.id, yt["id"])
    _give_yt(ctx.author.id, yt["id"], 1)
    save_data()

    mine = COLLECTIONS.get(str(ctx.author.id), {})
    counts = _rarity_counts(mine.keys())
    if had:
        embed = fun(
            f"🔁 **{yt['name']}** again — you now have **×{had + 1}**.\n\n"
            f"That's a duplicate: trade it with `{PREFIX}yttrade @user {yt['name']} for <theirs>`.",
            "✅ Duplicate collected",
        )
    else:
        embed = ok(
            f"🎉 **{yt['name']}** collected!\n\n"
            f"**Rarity:** {yt['rarity']}\n"
            f"**Your collection:** {len(mine)}/{len(YOUTUBERS)}\n"
            f"**Breakdown:** {_rarity_line(counts)}",
            "✅ Correct!",
        )
    embed.set_thumbnail(url=_yt_image(yt))
    await ctx.send(embed=embed)


@bot.command(name="collection", aliases=["col"])
async def yt_collection(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """Show your collected YouTubers."""
    target = member or ctx.author
    mine = COLLECTIONS.get(str(target.id), {})
    if not mine:
        await ctx.send(embed=info(
            f"{target.mention} hasn't collected any yet.\n"
            f"Use `{PREFIX}yt` to see the current one, then `{PREFIX}guess <name>`.",
            "🎒 Collection",
        ))
        return

    order = {r: i for i, r in enumerate(RARITY_ORDER)}
    owned = [YT_BY_ID[i] for i in mine if i in YT_BY_ID]
    owned.sort(key=lambda y: (order.get(y["rarity"], 9), y["name"]))
    def _cnt(yid: str) -> int:
        v = mine.get(yid, 1)
        return int(v) if isinstance(v, int) else 1
    lines = [
        f"{_yt_emoji(y)} **{y['name']}** · {y['rarity']}"
        + (f" · **×{_cnt(y['id'])}**" if _cnt(y["id"]) > 1 else "")
        for y in owned
    ]
    counts = _rarity_counts(mine.keys())

    embed = fun("\n".join(lines)[:3900], f"🎒 {target.display_name}'s collection")
    embed.add_field(name="By rarity", value=_rarity_line(counts), inline=True)
    embed.set_footer(text=f"{len(owned)}/{len(YOUTUBERS)} collected")
    missing = [y["name"] for y in YOUTUBERS if y["id"] not in mine]
    if missing:
        embed.add_field(name="Still missing", value=", ".join(missing[:25])[:1024], inline=False)
    await ctx.send(embed=embed)


@bot.command(name="ytlb", aliases=["topcollect", "ytleaderboard"])
async def yt_leaderboard(ctx: commands.Context) -> None:
    """Leaderboard of who has collected the most YouTubers."""
    rows = []
    server_totals = {r: 0 for r in RARITY_ORDER}
    for uid, owned in COLLECTIONS.items():
        if not owned:
            continue
        counts = _rarity_counts(owned.keys())
        for r in RARITY_ORDER:
            server_totals[r] += counts[r]
        copies = sum(int(c) if isinstance(c, int) else 1 for c in owned.values())
        rows.append((uid, len(owned), counts, copies))

    if not rows:
        await ctx.send(embed=info(
            f"Nobody has collected anything yet.\n"
            f"A YouTuber appears every {YT_EVERY_MESSAGES} messages — "
            f"see `{PREFIX}yt`, then `{PREFIX}guess <name>`.",
            "🏆 Collection leaderboard",
        ))
        return

    rows.sort(key=lambda r: (-r[1], -r[2]["legendary"], -r[2]["epic"], -r[2]["rare"]))
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    lines = []
    for i, (uid, total, counts, copies) in enumerate(rows[:10], 1):
        tag = medals.get(i, f"`{i}.`")
        extra = f" · {copies} copies" if copies > total else ""
        lines.append(f"{tag} <@{uid}> — **{total}** · `{_rarity_line(counts)}`{extra}")

    embed = fun("\n".join(lines)[:3900], "🏆 Collection leaderboard")
    embed.add_field(
        name="Rarity breakdown (server-wide)",
        value="\n".join(
            f"{r.capitalize()}: **{server_totals[r]}**" for r in RARITY_ORDER
        ),
        inline=False,
    )
    unique = len({y for owned in COLLECTIONS.values() for y in owned})
    embed.set_footer(
        text=f"{len(rows)} collector(s) · {unique}/{len(YOUTUBERS)} YouTubers claimed · "
             f"drops every {YT_EVERY_MESSAGES} messages · L E R C = legendary/epic/rare/common"
    )
    await ctx.send(embed=embed)


# ---------------------------------------------------------------------------
# Duplicate trading
# ---------------------------------------------------------------------------
YT_TRADE_TTL = 600          # offers expire after 10 minutes
YT_TRADES: dict[str, dict] = {}


def _owned_count(user_id: int, yid: str) -> int:
    val = COLLECTIONS.get(str(user_id), {}).get(yid, 0)
    return int(val) if isinstance(val, int) else 1


def _give_yt(user_id: int, yid: str, n: int = 1) -> None:
    col = COLLECTIONS.setdefault(str(user_id), {})
    cur = col.get(yid, 0)
    col[yid] = (int(cur) if isinstance(cur, int) else 1) + n


def _take_yt(user_id: int, yid: str, n: int = 1) -> bool:
    col = COLLECTIONS.get(str(user_id), {})
    cur = col.get(yid, 0)
    cur = int(cur) if isinstance(cur, int) else 1
    if cur < n:
        return False
    left = cur - n
    if left <= 0:
        col.pop(yid, None)
    else:
        col[yid] = left
    if not col:
        COLLECTIONS.pop(str(user_id), None)
    return True


def _resolve_yt(text: str) -> Optional[dict]:
    """Find a YouTuber by name, id or alias."""
    q = _core(text)
    if not q:
        return None
    for y in YOUTUBERS:
        if q == _core(y["name"]) or q == _core(y["id"]):
            return y
    for y in YOUTUBERS:
        if q in {_core(a) for a in y.get("aliases", [])}:
            return y
    return None


def _live_trades() -> list[tuple[str, dict]]:
    now = time.time()
    for tid in [t for t, d in YT_TRADES.items() if now > d.get("expires", 0)]:
        YT_TRADES.pop(tid, None)
    return list(YT_TRADES.items())


def _trade_for(user_id: int) -> Optional[tuple[str, dict]]:
    for tid, d in _live_trades():
        if user_id in (d["from"], d["to"]):
            return tid, d
    return None


def _trade_embed(trade: dict, title: str = "🔄 YouTuber trade offer") -> discord.Embed:
    give = YT_BY_ID.get(trade["give"])
    want = YT_BY_ID.get(trade["want"])
    g_name = give["name"] if give else trade["give"]
    w_name = want["name"] if want else trade["want"]
    embed = discord.Embed(
        title=title,
        description=(
            f"<@{trade['from']}> gives **{g_name}**\n"
            f"<@{trade['to']}> gives **{w_name}**\n\n"
            f"<@{trade['to']}> — accept with `{PREFIX}yttradeaccept`\n"
            f"Either side can cancel with `{PREFIX}yttradecancel`."
        ),
        colour=COLOUR_FUN,
    )
    if want:
        embed.set_thumbnail(url=_yt_image(want))
    embed.set_footer(text=f"Expires in 10 minutes · duplicates only")
    return embed


@bot.command(name="yttrade")
async def yt_trade(ctx: commands.Context, member: discord.Member, *, offer: str = "") -> None:
    """Trade a duplicate. Usage: !yttrade @user MrBeast for Tom Scott"""
    if member.bot or member.id == ctx.author.id:
        await ctx.send(embed=err("Pick another member."))
        return

    parts = re.split(r"\s+for\s+", offer.strip(), maxsplit=1, flags=re.I)
    if len(parts) != 2:
        await ctx.send(embed=err(
            f"Usage: `{PREFIX}yttrade @user <you give> for <you get>`\n"
            f"Example: `{PREFIX}yttrade @bob MrBeast for Tom Scott`"
        ))
        return

    give = _resolve_yt(parts[0])
    want = _resolve_yt(parts[1])
    if give is None or want is None:
        bad = parts[0] if give is None else parts[1]
        await ctx.send(embed=err(f"I don't know a YouTuber called `{bad.strip()}`."))
        return
    if give["id"] == want["id"]:
        await ctx.send(embed=err("That's the same YouTuber."))
        return

    if _owned_count(ctx.author.id, give["id"]) < 1:
        await ctx.send(embed=err(f"You don't own **{give['name']}**."))
        return
    if _owned_count(member.id, want["id"]) < 1:
        await ctx.send(embed=err(f"{member.mention} doesn't own **{want['name']}**."))
        return

    if _trade_for(ctx.author.id):
        await ctx.send(embed=err(f"You already have a trade open. Use `{PREFIX}yttradecancel`."))
        return
    if _trade_for(member.id):
        await ctx.send(embed=err(f"{member.mention} already has a trade open."))
        return

    give_count = _owned_count(ctx.author.id, give["id"])
    if give_count < 2:
        await ctx.send(embed=info(
            f"Heads up: **{give['name']}** is your only copy, so you'll lose it "
            f"from your collection if this goes through.",
            "⚠️ Not a duplicate",
        ))

    tid = secrets.token_hex(3)
    YT_TRADES[tid] = {
        "from": ctx.author.id,
        "to": member.id,
        "give": give["id"],
        "want": want["id"],
        "created": time.time(),
        "expires": time.time() + YT_TRADE_TTL,
    }
    save_data()
    await ctx.send(content=member.mention, embed=_trade_embed(YT_TRADES[tid]))


@bot.command(name="yttradeaccept")
async def yt_trade_accept(ctx: commands.Context) -> None:
    """Accept a trade offer addressed to you."""
    found = _trade_for(ctx.author.id)
    if found is None:
        await ctx.send(embed=err("You have no open trade."))
        return
    tid, trade = found
    if trade["to"] != ctx.author.id:
        await ctx.send(embed=err("That offer isn't addressed to you — only the receiver can accept."))
        return

    give = YT_BY_ID.get(trade["give"])
    want = YT_BY_ID.get(trade["want"])
    if give is None or want is None:
        YT_TRADES.pop(tid, None)
        save_data()
        await ctx.send(embed=err("That trade referenced an unknown YouTuber, so it's cancelled."))
        return

    if _owned_count(trade["to"], want["id"]) < 1:
        YT_TRADES.pop(tid, None)
        save_data()
        await ctx.send(embed=err(f"You no longer own **{want['name']}**."))
        return
    if _owned_count(trade["from"], give["id"]) < 1:
        YT_TRADES.pop(tid, None)
        save_data()
        await ctx.send(embed=err(f"<@{trade['from']}> no longer owns **{give['name']}**."))
        return

    _take_yt(trade["from"], give["id"])
    _give_yt(trade["to"], give["id"])
    _take_yt(trade["to"], want["id"])
    _give_yt(trade["from"], want["id"])

    YT_TRADES.pop(tid, None)
    save_data()

    embed = ok(
        f"<@{trade['from']}> gave **{give['name']}**\n"
        f"{ctx.author.mention} gave **{want['name']}**",
        "✅ Trade complete",
    )
    if give:
        embed.set_thumbnail(url=_yt_image(give))
    await ctx.send(embed=embed)


@bot.command(name="yttradecancel")
async def yt_trade_cancel(ctx: commands.Context) -> None:
    """Cancel or decline your open trade."""
    found = _trade_for(ctx.author.id)
    if found is None:
        await ctx.send(embed=err("You have no open trade."))
        return
    tid, trade = found
    YT_TRADES.pop(tid, None)
    save_data()
    role = "cancelled" if trade["from"] == ctx.author.id else "declined"
    other = trade["to"] if trade["from"] == ctx.author.id else trade["from"]
    await ctx.send(embed=info(
        f"{ctx.author.mention} {role} the trade. <@{other}> is free again.", "❌ Closed"
    ))


@bot.command(name="dupes", aliases=["mytrades"])
async def yt_dupes(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """List the YouTubers you own more than one of."""
    target = member or ctx.author
    col = COLLECTIONS.get(str(target.id), {})
    dupes = [(y, int(c) if isinstance(c, int) else 1) for y, c in col.items()
             if (int(c) if isinstance(c, int) else 1) > 1 and y in YT_BY_ID]
    if not dupes:
        await ctx.send(embed=info(
            f"{target.mention} has no duplicates yet.\n"
            f"Get one by guessing a YouTuber you already own again.", "🔁 No duplicates"
        ))
        return
    dupes.sort(key=lambda x: -x[1])
    lines = [f"{_yt_emoji(YT_BY_ID[y])} **{YT_BY_ID[y]['name']}** ×{c} · {YT_BY_ID[y]['rarity']}"
             for y, c in dupes]
    embed = fun("\n".join(lines)[:3900], f"🔁 {target.display_name}'s duplicates")
    embed.set_footer(text=f"{PREFIX}yttrade @user <yours> for <theirs>")
    await ctx.send(embed=embed)


@bot.command(name="ytinfo")
async def yt_info(ctx: commands.Context, *, creator: str = "") -> None:
    """Everything about one creator. Usage: !ytinfo MrBeast"""
    yt = _resolve_yt(creator) if creator.strip() else _current_yt()
    if yt is None:
        await ctx.send(embed=err(
            f"Usage: `{PREFIX}ytinfo MrBeast` — or `{PREFIX}yt` for the current one."
        ))
        return

    owners, copies = 0, 0
    for col in COLLECTIONS.values():
        if yt["id"] in col:
            owners += 1
            c = col[yt["id"]]
            copies += int(c) if isinstance(c, int) else 1

    mine = _owned_count(ctx.author.id, yt["id"])
    is_current = YT_CURRENT.get("id") == yt["id"]

    embed = discord.Embed(
        title=f"{_yt_emoji(yt)} {yt['name']}",
        description=f"-# {yt['hint']}",
        colour=COLOUR_FUN,
    )
    embed.set_thumbnail(url=_yt_image(yt))
    embed.add_field(name="Rarity", value=yt["rarity"], inline=True)
    embed.add_field(name="Subscribers", value=f"{yt['subs']:,}" if yt.get("subs") else "—", inline=True)
    embed.add_field(name="Up for grabs", value="yes" if is_current else "no", inline=True)
    embed.add_field(name="You own", value=f"**×{mine}**" if mine else "not yet", inline=True)
    embed.add_field(name="Collectors", value=str(owners), inline=True)
    embed.add_field(name="Copies in circulation", value=str(copies), inline=True)
    await ctx.send(embed=embed)


@bot.command(name="ytmissing")
async def yt_missing(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """List the creators you still need, grouped by rarity."""
    target = member or ctx.author
    mine = COLLECTIONS.get(str(target.id), {})
    if not mine:
        await ctx.send(embed=info(
            f"{target.mention} hasn't collected anything yet. Start with `{PREFIX}yt`.",
            "🎯 Missing",
        ))
        return

    embed = fun("", f"🎯 What {target.display_name} is missing")
    for rarity in RARITY_ORDER:
        missing = [y["name"] for y in YOUTUBERS
                   if y["rarity"] == rarity and y["id"] not in mine]
        if missing:
            embed.add_field(
                name=f"{rarity.capitalize()} ({len(missing)})",
                value=", ".join(missing)[:1024],
                inline=False,
            )
    have = len([i for i in mine if i in YT_BY_ID])
    embed.set_footer(text=f"{have}/{len(YOUTUBERS)} collected")
    await ctx.send(embed=embed)


@bot.command(name="ytgive")
async def yt_give(ctx: commands.Context, member: discord.Member, *, creator: str = "") -> None:
    """Give a duplicate to someone. Usage: !ytgive @user MrBeast"""
    if member.bot or member.id == ctx.author.id:
        await ctx.send(embed=err("Pick another member."))
        return
    yt = _resolve_yt(creator)
    if yt is None:
        await ctx.send(embed=err(f"No creator called `{creator}`. Check `{PREFIX}dupes`."))
        return

    have = _owned_count(ctx.author.id, yt["id"])
    if have < 1:
        await ctx.send(embed=err(f"You don't own **{yt['name']}**."))
        return

    _take_yt(ctx.author.id, yt["id"], 1)
    _give_yt(member.id, yt["id"], 1)
    save_data()

    note = ""
    if have == 1:
        note = f"\n-# That was your only copy, so it left your collection."
    embed = ok(
        f"{_yt_emoji(yt)} Gave **{yt['name']}** to {member.mention}.{note}",
        "🎁 Gifted",
    )
    embed.set_thumbnail(url=_yt_image(yt))
    await ctx.send(embed=embed)


@bot.command(name="ytstats")
async def yt_stats(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """Your collection stats and rank."""
    target = member or ctx.author
    mine = COLLECTIONS.get(str(target.id), {})
    counts = _rarity_counts(mine.keys())
    distinct = len([i for i in mine if i in YT_BY_ID])
    copies = sum(int(c) if isinstance(c, int) else 1 for c in mine.values())
    dupes = sum(1 for c in mine.values() if (int(c) if isinstance(c, int) else 1) > 1)

    ranked = sorted(
        COLLECTIONS.items(),
        key=lambda kv: len([i for i in kv[1] if i in YT_BY_ID]),
        reverse=True,
    )
    rank = next((i for i, (uid, _) in enumerate(ranked, 1) if uid == str(target.id)), None)

    pct = distinct / len(YOUTUBERS) * 100
    embed = fun(
        f"**Collected:** {distinct}/{len(YOUTUBERS)} ({pct:.1f}%)\n"
        f"**Total copies:** {copies}\n"
        f"**Unique with duplicates:** {dupes}\n"
        f"**Rank:** {f'#{rank} of {len(ranked)}' if rank else '—'}",
        f"📊 {target.display_name}'s stats",
    )
    embed.add_field(
        name="By rarity",
        value="\n".join(
            f"{r.capitalize()}: **{counts[r]}**/{sum(1 for y in YOUTUBERS if y['rarity']==r)}"
            for r in RARITY_ORDER
        ),
        inline=False,
    )
    embed.set_footer(text=f"{PREFIX}ytmissing for what's left · {PREFIX}dupes to trade")
    await ctx.send(embed=embed)


@bot.command(name="ytavatar")
@commands.has_permissions(manage_guild=True)
async def yt_avatar(ctx: commands.Context, creator: str, *, source: str = "") -> None:
    """Set a creator's avatar. Usage: !ytavatar Kryvora https://... or !ytavatar Kryvora Kryvora
    Use `clear` to go back to automatic lookup."""
    yt = _resolve_yt(creator)
    if yt is None:
        await ctx.send(embed=err(f"No creator called `{creator}`. Try `{PREFIX}yt` or part of the name."))
        return

    SETTINGS.setdefault("yt_avatar", {})
    if not source or source.strip().lower() == "clear":
        SETTINGS["yt_avatar"].pop(yt["id"], None)
        save_data()
        await ctx.send(embed=ok(f"{yt['name']} is back to automatic lookup.", "🖼 Avatar cleared"))
        return

    src_text = source.strip()
    if src_text.startswith("http://") or src_text.startswith("https://"):
        SETTINGS["yt_avatar"][yt["id"]] = src_text
    else:
        # treat it as a YouTube handle / channel name
        fallback = f"https://api.dicebear.com/9.x/bottts/png?size=512&seed={yt['id']}"
        SETTINGS["yt_avatar"][yt["id"]] = (
            f"https://unavatar.io/youtube/{urlquote(src_text.lstrip('@'))}"
            f"?fallback={urlquote(fallback, safe='')}"
        )
    save_data()

    embed = ok(f"Avatar for **{yt['name']}** updated.", "🖼 Avatar set")
    embed.set_thumbnail(url=_yt_image(yt))
    await ctx.send(embed=embed)


@bot.command(name="ytemoji")
@commands.has_permissions(manage_guild=True)
async def yt_emoji(ctx: commands.Context, creator: str, *, emoji: str = "") -> None:
    """Set a creator's emoji — works with custom server emoji.
    Usage: !ytemoji Kryvora <:kryvora:1234567890>   (clear with `clear`)"""
    yt = _resolve_yt(creator)
    if yt is None:
        await ctx.send(embed=err(f"No creator called `{creator}`."))
        return

    SETTINGS.setdefault("yt_emoji", {})
    if not emoji or emoji.strip().lower() == "clear":
        SETTINGS["yt_emoji"].pop(yt["id"], None)
        save_data()
        await ctx.send(embed=ok(f"{yt['name']} is back to {yt.get('emoji', '🎬')}.", "🎬 Emoji cleared"))
        return

    SETTINGS["yt_emoji"][yt["id"]] = emoji.strip()
    save_data()
    await ctx.send(embed=ok(
        f"Emoji for **{yt['name']}** set to {emoji.strip()}", "🎬 Emoji set"
    ))


@bot.command(name="ytset")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def yt_set(ctx: commands.Context, channel: discord.TextChannel) -> None:
    """Choose where YouTuber drops and support messages appear."""
    SETTINGS["yt_channel"][str(ctx.guild.id)] = channel.id
    save_data()
    await ctx.send(embed=ok(
        f"Drops and support messages will post in {channel.mention}.", "✅ Saved"
    ))


@bot.command(name="ytspawn")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def yt_spawn(ctx: commands.Context) -> None:
    """Force one YouTuber drop right here (staff only)."""
    if await _spawn_yt(ctx.guild, ctx.channel):
        await ctx.send(embed=ok("Dropped one here.", "🎯"), delete_after=5)
    else:
        await ctx.send(embed=err("Couldn't post the drop here."))


@bot.command(name="autorole")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def autorole(ctx: commands.Context, role: Optional[discord.Role] = None) -> None:
    """Set the role given to new members. Usage: !autorole @Member"""
    key = str(ctx.guild.id)
    if role is None:
        current = SETTINGS["autorole"].get(key)
        have = ctx.guild.get_role(current) if current else None
        await ctx.send(embed=info(
            f"New members currently get: {have.mention if have else '**no role**'}\n"
            f"Change it with `{PREFIX}autorole @Role`.",
            "👋 Auto-role",
        ))
        return

    if role.is_default():
        SETTINGS["autorole"].pop(key, None)
        save_data()
        await ctx.send(embed=ok("Auto-role disabled.", "✅ Cleared"))
        return

    if role >= ctx.guild.me.top_role:
        await ctx.send(embed=err("That role sits above mine — I couldn't assign it."))
        return
    if not role.is_assignable():
        await ctx.send(embed=err("That role is managed by an integration, so I can't hand it out."))
        return

    SETTINGS["autorole"][key] = role.id
    save_data()
    await ctx.send(embed=ok(f"New members will now receive {role.mention}.", "✅ Auto-role set"))


# ===========================================================================
# 8. PERSISTENCE  (warnings + giveaways survive restarts)
# ===========================================================================

MAX_ENDED_GIVEAWAYS = 50
MAX_WARNINGS_PER_USER = 50

_dirty = False
_last_save = 0.0
_restored = False
_save_errors = 0

# --- restart-proof state for the daily board, champions and arrivals ---------
# weekly/monthly: {gid: {"period": "2026-W50", "user_id": 123}}
CHAMPIONS: dict[str, dict] = {"weekly": {}, "monthly": {}}
# {gid: {role_id: "ANSI announcement text"}}
ARRIVAL_ROLES: dict[str, dict[str, str]] = {}
# {gid: {user_id: "YYYY-MM-DD"}} — last day each member was announced
ARRIVAL_LAST: dict[str, dict[str, str]] = {}
# Diamond shop purchases: {gid: {uid: {"roles": ["VIP"], "flair": true}}}
SHOP_OWNED: dict[str, dict[str, dict]] = {}


def mark_dirty() -> None:
    """Queue a save; the background flusher writes it within a few seconds."""
    global _dirty
    _dirty = True


def _serialize() -> dict:
    active = [g for g in GIVEAWAYS.values() if not g.ended]
    ended = sorted((g for g in GIVEAWAYS.values() if g.ended),
                   key=lambda g: g.ends_at, reverse=True)[:MAX_ENDED_GIVEAWAYS]
    keep = active + ended

    # Drop the oldest finished giveaways from memory as well
    for gid in [g.message_id for g in GIVEAWAYS.values() if g not in keep]:
        GIVEAWAYS.pop(gid, None)

    return {
        "version": 1,
        "saved_at": time.time(),
        "warnings": {
            str(uid): [[who, reason] for who, reason in entries[-MAX_WARNINGS_PER_USER:]]
            for uid, entries in WARNINGS.items() if entries
        },
        "giveaways": {
            str(gw.message_id): {
                "message_id": gw.message_id,
                "channel_id": gw.channel_id,
                "prize": gw.prize,
                "winner_count": gw.winner_count,
                "ends_at": gw.ends_at,
                "host_id": gw.host_id,
                "entrants": sorted(gw.entrants),
                "ended": gw.ended,
                "winners": gw.winners,
            }
            for gw in keep
        },
        "economy": {uid: data for uid, data in ECONOMY.items() if data.get("bal") or data.get("daily")},
        "inventory": {uid: items for uid, items in INVENTORY.items() if items},
        "buffs": _live_buffs(),
        "stock": STOCK,
        "settings": SETTINGS,
        "collections": {uid: c for uid, c in COLLECTIONS.items() if c},
        "yt_trades": {tid: t for tid, t in YT_TRADES.items() if time.time() < t.get("expires", 0)},
        "yt_current": YT_CURRENT,
        "msg_counts": MSG_COUNTS,
        "auction": AUCTION,
        "greetings": {k: t for k, t in GREETED.items() if time.time() - t < 7 * 86400},
        "spinwheel": SPINWHEEL,
        "lucky": LUCKY,
        "champion_weekly": CHAMPIONS["weekly"],
        "champion_monthly": CHAMPIONS["monthly"],
        "arrival_roles": ARRIVAL_ROLES,
        "arrival_last": ARRIVAL_LAST,
        "shop_owned": SHOP_OWNED,
        "trades": {tid: t for tid, t in TRADES.items() if time.time() < t.get("expires", 0)},
        "tickets": {
            str(t.channel_id): {
                "channel_id": t.channel_id,
                "guild_id": t.guild_id,
                "owner_id": t.owner_id,
                "opened_at": t.opened_at,
                "claimed_by": t.claimed_by,
                "status": t.status,
                "closed_at": t.closed_at,
                "closed_by": t.closed_by,
            }
            for t in TICKETS.values()
        },
    }


def save_data(reason: str = "") -> bool:
    """Write the JSON file atomically (temp file + replace = no corruption)."""
    global _dirty, _last_save, _save_errors
    try:
        payload = _serialize()
        tmp = DATA_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
        os.replace(tmp, DATA_FILE)
        _dirty = False
        _last_save = time.time()
        _save_errors = 0
        return True
    except Exception as exc:
        _save_errors += 1
        print(f"⚠️ Could not save {DATA_FILE}: {exc}")
        return False


async def _flush_loop() -> None:
    """Background writer so button spam doesn't hammer the disk."""
    while not bot.is_closed():
        await asyncio.sleep(AUTOSAVE_SECONDS)
        if _dirty:
            save_data()


async def restore_state() -> None:
    """Load saved warnings/giveaways and restart any giveaway timers."""
    global _restored
    if _restored:
        return
    _restored = True

    if not os.path.exists(DATA_FILE):
        print(f"No {DATA_FILE} yet — starting with a clean slate.")
        return

    try:
        with open(DATA_FILE, encoding="utf-8") as fh:
            raw = json.load(fh)
    except Exception as exc:
        print(f"⚠️ {DATA_FILE} is unreadable ({exc}) — starting fresh, old file left alone.")
        return

    restored_warnings = 0
    for uid, entries in (raw.get("warnings") or {}).items():
        try:
            cleaned = [(str(w), str(r)) for w, r in entries]
            if cleaned:
                WARNINGS[int(uid)] = cleaned
                restored_warnings += 1
        except Exception:
            continue

    restored_gw = 0
    for _mid, g in (raw.get("giveaways") or {}).items():
        try:
            gw = Giveaway(
                message_id=int(g["message_id"]),
                channel_id=int(g["channel_id"]),
                prize=str(g.get("prize", "giveaway"))[:200],
                winner_count=max(1, int(g.get("winner_count", 1))),
                ends_at=float(g.get("ends_at", time.time())),
                host_id=int(g.get("host_id", 0)),
                entrants={int(x) for x in (g.get("entrants") or [])},
                ended=bool(g.get("ended")),
                winners=[int(x) for x in (g.get("winners") or [])],
            )
        except Exception:
            continue
        GIVEAWAYS[gw.message_id] = gw
        restored_gw += 1

    restored_eco = 0
    for uid, data in (raw.get("economy") or {}).items():
        try:
            ECONOMY[str(uid)] = {
                "bal": int(data.get("bal", ECO_START)),
                "daily": float(data.get("daily", 0.0)),
                "weekly": float(data.get("weekly", 0.0)),
                "work": float(data.get("work", 0.0)),
                "rob": float(data.get("rob", 0.0)),
                "earned": int(data.get("earned", 0)),
                "gambles": int(data.get("gambles", 0)),
                "gamble_wins": int(data.get("gamble_wins", 0)),
                "robs": int(data.get("robs", 0)),
                "rob_wins": int(data.get("rob_wins", 0)),
            }
            restored_eco += 1
        except Exception:
            continue

    restored_items = 0
    for uid, items in (raw.get("inventory") or {}).items():
        try:
            clean = {str(iid): int(n) for iid, n in items.items() if int(n) > 0 and iid in SHOP}
            if clean:
                INVENTORY[str(uid)] = clean
                restored_items += sum(clean.values())
        except Exception:
            continue

    for uid, b in (raw.get("buffs") or {}).items():
        try:
            live = {str(iid): float(exp) for iid, exp in b.items()
                    if iid in SHOP and float(exp) > time.time()}
            if live:
                BUFFS[str(uid)] = live
        except Exception:
            continue

    for key, ts in (raw.get("greetings") or {}).items():
        try:
            stamp = float(ts)
        except (TypeError, ValueError):
            continue
        if time.time() - stamp < 7 * 86400:
            GREETED[str(key)] = stamp

    for key in ("yt_avatar", "yt_emoji"):
        SETTINGS.setdefault(key, {})
        for yid, val in ((raw.get("settings") or {}).get(key) or {}).items():
            if yid in YT_BY_ID and isinstance(val, str):
                SETTINGS[key][yid] = val

    for key, dest in (("autorole", SETTINGS["autorole"]), ("yt_channel", SETTINGS["yt_channel"])):
        for gid, val in ((raw.get("settings") or {}).get(key) or {}).items():
            try:
                dest[str(gid)] = int(val)
            except (TypeError, ValueError):
                continue

    # --- daily ping settings + last-posted dates (defensive: bad rows skipped) ---
    SETTINGS.setdefault("dailyping", {})
    saved_ping = (raw.get("settings") or {}).get("dailyping")
    if isinstance(saved_ping, dict):
        for gid, cfg in saved_ping.items():
            if not isinstance(cfg, dict):
                continue
            try:
                gid_key = str(int(gid))
            except (TypeError, ValueError):
                continue
            value = str(cfg.get("time", "12:00") or "12:00")
            if not re.fullmatch(r"(?:[01]?\d|2[0-3]):[0-5]\d", value):
                value = "12:00"
            hh, mm = (int(p) for p in value.split(":"))
            value = f"{hh:02d}:{mm:02d}"
            tz_name = str(cfg.get("tz") or "Asia/Dubai")
            if not _valid_timezone(tz_name):
                tz_name = "Asia/Dubai"
            try:
                channel_id = int(cfg.get("channel", 0) or 0)
            except (TypeError, ValueError):
                channel_id = 0
            SETTINGS["dailyping"][gid_key] = {
                "time": value,
                "tz": tz_name,
                "enabled": bool(cfg.get("enabled", True)),
                "channel": channel_id,
            }

    SETTINGS.setdefault("last_board_date", {})
    saved_board = (raw.get("settings") or {}).get("last_board_date")
    if isinstance(saved_board, dict):
        for gid, day in saved_board.items():
            if not isinstance(day, str):
                continue
            try:
                datetime.strptime(day, "%Y-%m-%d")
            except ValueError:
                continue
            SETTINGS["last_board_date"][str(gid)] = day

    # --- champions: {gid: {period, user_id}} ---
    for kind, key_name in (("weekly", "champion_weekly"), ("monthly", "champion_monthly")):
        saved_champs = raw.get(key_name)
        if not isinstance(saved_champs, dict):
            continue
        CHAMPIONS[kind] = {}
        for gid, row in saved_champs.items():
            if not isinstance(row, dict):
                continue
            period = row.get("period")
            if not isinstance(period, str) or not period:
                continue
            try:
                CHAMPIONS[kind][str(gid)] = {
                    "period": period[:20],
                    "user_id": int(row.get("user_id", 0) or 0),
                }
            except (TypeError, ValueError):
                continue

    # --- arrival role -> text map and per-user last-announced date ---
    saved_map = raw.get("arrival_roles")
    if isinstance(saved_map, dict):
        ARRIVAL_ROLES.clear()
        for gid, rows in saved_map.items():
            if not isinstance(rows, dict):
                continue
            clean = {}
            for rid, text in rows.items():
                if isinstance(text, str) and text.strip():
                    try:
                        clean[str(int(rid))] = text.strip()[:200]
                    except (TypeError, ValueError):
                        continue
            if clean:
                ARRIVAL_ROLES[str(gid)] = clean

    saved_last = raw.get("arrival_last")
    if isinstance(saved_last, dict):
        ARRIVAL_LAST.clear()
        for gid, rows in saved_last.items():
            if not isinstance(rows, dict):
                continue
            clean = {}
            for uid, day in rows.items():
                if not isinstance(day, str):
                    continue
                try:
                    datetime.strptime(day, "%Y-%m-%d")
                except ValueError:
                    continue
                clean[str(uid)] = day
            if clean:
                ARRIVAL_LAST[str(gid)] = clean

    # --- diamond shop purchases (owned roles / flair) ---
    saved_shop = raw.get("shop_owned")
    if isinstance(saved_shop, dict):
        SHOP_OWNED.clear()
        for gid, users in saved_shop.items():
            if not isinstance(users, dict):
                continue
            clean_users = {}
            for uid, row in users.items():
                if not isinstance(row, dict):
                    continue
                roles = row.get("roles") or []
                if not isinstance(roles, list):
                    roles = []
                clean = {
                    "roles": [str(r)[:50] for r in roles if isinstance(r, str) and r][:20],
                    "flair": bool(row.get("flair", False)),
                }
                if clean["roles"] or clean["flair"]:
                    clean_users[str(uid)] = clean
            if clean_users:
                SHOP_OWNED[str(gid)] = clean_users

    for uid, cols in (raw.get("collections") or {}).items():
        try:
            clean = {}
            for y, v in cols.items():
                if y not in YT_BY_ID:
                    continue
                v = int(v)
                # older saves stored a unix timestamp; that means "owns one"
                clean[str(y)] = 1 if v > 10_000_000 else max(1, v)
            if clean:
                COLLECTIONS[str(uid)] = clean
        except Exception:
            continue

    for tid, t in (raw.get("yt_trades") or {}).items():
        try:
            if time.time() > float(t.get("expires", 0)):
                continue
            if t["give"] not in YT_BY_ID or t["want"] not in YT_BY_ID:
                continue
            YT_TRADES[str(tid)] = {
                "from": int(t["from"]), "to": int(t["to"]),
                "give": t["give"], "want": t["want"],
                "created": float(t.get("created", 0)), "expires": float(t["expires"]),
            }
        except Exception:
            continue

    saved_yt = raw.get("yt_current") or {}
    if saved_yt.get("id") in YT_BY_ID:
        YT_CURRENT["id"] = saved_yt["id"]
        YT_CURRENT["channel_id"] = int(saved_yt.get("channel_id", 0))
        YT_CURRENT["spawned_at"] = float(saved_yt.get("spawned_at", 0.0))

    for gid, n in (raw.get("msg_counts") or {}).items():
        try:
            MSG_COUNTS[str(gid)] = int(n)
        except (TypeError, ValueError):
            continue

    saved_stock = raw.get("stock") or {}
    if saved_stock.get("period") and int(saved_stock["period"]) == _restock_period():
        STOCK["period"] = int(saved_stock["period"])
        STOCK["nonce"] = int(saved_stock.get("nonce", 0))
        STOCK["stock"] = {
            str(k): int(v) for k, v in (saved_stock.get("stock") or {}).items()
            if k in SHOP and int(v) >= 0
        }

    saved_auction = raw.get("auction") or {}
    if saved_auction.get("period"):
        AUCTION.update({
            "period": int(saved_auction.get("period", 0)),
            "item": str(saved_auction.get("item", "")),
            "bid": int(saved_auction.get("bid", 0)),
            "bidder": int(saved_auction.get("bidder", 0)),
            "ends_at": float(saved_auction.get("ends_at", 0.0)),
        })
        if AUCTION["item"] not in SHOP:
            AUCTION["item"] = ""

    for tid, t in (raw.get("trades") or {}).items():
        try:
            if time.time() > float(t.get("expires", 0)):
                continue
            TRADES[str(tid)] = {
                "a": int(t["a"]), "b": int(t["b"]),
                "items_a": {str(k): int(v) for k, v in (t.get("items_a") or {}).items()},
                "items_b": {str(k): int(v) for k, v in (t.get("items_b") or {}).items()},
                "coins_a": int(t.get("coins_a", 0)),
                "coins_b": int(t.get("coins_b", 0)),
                "conf_a": bool(t.get("conf_a")), "conf_b": bool(t.get("conf_b")),
                "expires": float(t.get("expires", 0)),
                "channel": int(t.get("channel", 0)),
            }
        except Exception:
            continue

    restored_tickets = 0
    for _cid, t in (raw.get("tickets") or {}).items():
        try:
            ticket = Ticket(
                channel_id=int(t["channel_id"]),
                guild_id=int(t["guild_id"]),
                owner_id=int(t.get("owner_id", 0)),
                opened_at=float(t.get("opened_at", time.time())),
                claimed_by=int(t.get("claimed_by", 0)),
                status=str(t.get("status", "open")),
                closed_at=float(t.get("closed_at", 0.0)),
                closed_by=int(t.get("closed_by", 0)),
            )
        except Exception:
            continue
        TICKETS[ticket.channel_id] = ticket
        restored_tickets += 1

    restored_wheels = 0
    for gid, saved in (raw.get("spinwheel") or {}).items():
        try:
            entry = {"rewards": {}, "tokens": {}, "spins": {}}
            for key, rows in (saved.get("rewards") or {}).items():
                if key not in SPIN_BY_KEY or not isinstance(rows, list):
                    continue
                clean = []
                for row in rows:
                    if isinstance(row, dict) and str(row.get("name") or "").strip():
                        clean.append({
                            "name": str(row["name"])[:100],
                            "url": str(row.get("url") or "")[:500],
                            "by": int(row.get("by") or 0),
                            "at": float(row.get("at") or 0.0),
                        })
                if clean:
                    entry["rewards"][key] = clean
            entry["tokens"] = {str(u): int(n) for u, n in (saved.get("tokens") or {}).items() if int(n) > 0}
            entry["spins"] = {str(u): int(n) for u, n in (saved.get("spins") or {}).items() if int(n) > 0}
            entry["audit"] = [
                {"at": float(a.get("at", 0)), "by": int(a.get("by", 0)), "to": int(a.get("to", 0)),
                 "delta": int(a.get("delta", 0)), "balance": int(a.get("balance", 0))}
                for a in (saved.get("audit") or []) if isinstance(a, dict)
            ][-200:]
            SPINWHEEL[str(gid)] = entry
            restored_wheels += 1
        except Exception:
            continue

    # Lucky-wheel state: skip malformed rows, coerce every number, and never
    # trust a stored `level` below what the XP implies (a level is only ever
    # paid when it is crossed live, so restore must not pay anything).
    restored_lucky = 0
    lucky_raw = raw.get("lucky")
    if not isinstance(lucky_raw, dict):
        lucky_raw = {}
    for gid, saved in lucky_raw.items():
        try:
            gid_key = str(int(gid))
        except (TypeError, ValueError):
            continue
        if not isinstance(saved, dict):
            continue
        entry = {"users": {}, "spins": 0, "coin_payout": 0, "diamond_payout": 0,
                 "token_payout": 0, "coins_spent": 0,
                 "coin_level_payout": 0, "diamond_level_payout": 0}
        for field in ("spins", "coin_payout", "diamond_payout", "token_payout", "coins_spent"):
            try:
                entry[field] = max(0, int(saved.get(field, 0) or 0))
            except (TypeError, ValueError):
                entry[field] = 0
        users = saved.get("users") or {}
        if isinstance(users, dict):
            for uid, row in users.items():
                if not isinstance(row, dict):
                    continue
                try:
                    uid_key = str(int(uid))
                    xp = max(0, int(row.get("xp", 0) or 0))
                    diamonds = max(0, int(row.get("diamonds", 0) or 0))
                    spins = max(0, int(row.get("lucky_spins", 0) or 0))
                    level = max(1, int(row.get("level", 1) or 1))
                except (TypeError, ValueError):
                    continue
                # A level already paid for is kept; if it is behind the XP, the
                # fix is silent (no retroactive payout, no double pay).
                level = max(level, _pass_level(xp))
                cleaned = {"diamonds": diamonds, "xp": xp, "level": level,
                           "lucky_spins": spins}
                entry["users"][uid_key] = cleaned
        for field in ("coin_level_payout", "diamond_level_payout"):
            try:
                entry[field] = max(0, int(saved.get(field, 0) or 0))
            except (TypeError, ValueError):
                entry[field] = 0
        LUCKY[gid_key] = entry
        restored_lucky += 1

    active = [g for g in GIVEAWAYS.values() if not g.ended]
    print(
        f"Restored {restored_warnings} warning record(s), {restored_gw} giveaway(s) "
        f"({len(active)} still running), {restored_tickets} ticket(s), "
        f"{restored_eco} wallet(s), {restored_items} item(s) and "
        f"{restored_lucky} lucky guild(s) from {DATA_FILE}."
    )

    for gw in active:
        # Give the gateway a moment before fetching old messages
        asyncio.create_task(_resume_giveaway(gw))


async def _resume_giveaway(gw: Giveaway) -> None:
    await asyncio.sleep(3)
    await _gw_timer(gw)


@bot.command(name="botstats", aliases=["bs"])
async def botstats(ctx: commands.Context) -> None:
    """Live health snapshot: latency, guilds, uptime, wheel sizes."""
    latency = int((bot.latency or 0) * 1000)
    wheel_guilds = len(SPINWHEEL)
    rewards = sum(len(rows) for w in SPINWHEEL.values() for rows in (w.get("rewards") or {}).values())
    tokens = sum(sum(int(n) for n in (w.get("tokens") or {}).values()) for w in SPINWHEEL.values())
    spins = sum(sum(int(n) for n in (w.get("spins") or {}).values()) for w in SPINWHEEL.values())
    embed = info(
        f"**Latency:** {latency} ms\n"
        f"**Guilds:** {len(bot.guilds)} · **Members cached:** {sum(len(g.members) for g in bot.guilds)}\n"
        f"**Uptime:** {fmt_duration(time.time() - BEACON_STARTED)}\n"
        f"**Slash commands:** {len(bot.tree.get_commands())}/100\n\n"
        f"**Wheel** — {rewards} reward(s) across {wheel_guilds} guild(s)\n"
        f"**Tokens out:** {tokens:,} · **Spins:** {spins:,}",
        "📊 Bot stats",
    )
    embed.set_footer(text=f"beacon: {ALIVE_FILE} · autosave every {AUTOSAVE_SECONDS:g}s")
    await ctx.send(embed=embed)


@bot.command(name="datainfo", aliases=["dbinfo"])
@commands.guild_only()
@commands.has_permissions(administrator=True)
async def datainfo(ctx: commands.Context) -> None:
    """Show what's saved and where (admin only)."""
    active = sum(1 for g in GIVEAWAYS.values() if not g.ended)
    ended = len(GIVEAWAYS) - active
    entries = sum(len(g.entrants) for g in GIVEAWAYS.values())
    warns = sum(len(v) for v in WARNINGS.values())

    exists = os.path.exists(DATA_FILE)
    size = f"{os.path.getsize(DATA_FILE) / 1024:.1f} KB" if exists else "not created yet"
    saved = (
        f"{int(time.time() - _last_save)}s ago" if _last_save
        else ("on disk, unchanged this session" if exists else "—")
    )
    embed = info(
        f"**File:** `{os.path.abspath(DATA_FILE)}`\n"
        f"**Size:** {size}\n"
        f"**Last save:** {saved}\n"
        f"**Pending changes:** {'yes' if _dirty else 'no'}\n\n"
        f"**Warning records:** {len(WARNINGS)} ({warns} warnings)\n"
        f"**Giveaways:** {active} running, {ended} finished\n"
        f"**Total entries held:** {entries}\n"
        f"**Wallets:** {len(ECONOMY)} · **items owned:** {sum(sum(i.values()) for i in INVENTORY.values())}\n"
        f"**Tickets:** {open_ticket_count()} open, "
        f"{sum(1 for t in TICKETS.values() if t.status == 'closed')} in history\n"
        f"**Transcripts:** `{os.path.abspath(TRANSCRIPT_DIR)}`",
        "💾 Data storage",
    )
    if _save_errors:
        embed.add_field(name="⚠️ Save errors", value=str(_save_errors), inline=False)
    await ctx.send(embed=embed)


# ===========================================================================
# 9. PERMISSION DIAGNOSTICS
# ===========================================================================

REQUIRED_PERMS: dict[str, str] = {
    "view_channel": "reading any channel",
    "send_messages": "every command",
    "embed_links": "all embeds (without it they show as plain text)",
    "read_message_history": "!purge, !snipe, giveaways",
    "add_reactions": "!poll, !notify confirmation",
    "manage_messages": "!purge, !lock, !unlock",
    "manage_channels": "the entire ticket system, !slowmode, !nuke",
    "ban_members": "!ban, !unban, !softban",
    "kick_members": "!kick",
    "moderate_members": "!timeout, !untimeout",
    "manage_roles": "!addrole, !removerole",
    "manage_nicknames": "!nick",
}


@bot.hybrid_command(name="permcheck", aliases=["setup", "perms"])
@commands.guild_only()
async def permcheck(ctx: commands.Context) -> None:
    """Check whether the bot has the permissions it needs on this server."""
    me = ctx.guild.me
    if me is None:
        await ctx.send(embed=err("I can't resolve my own member object here."))
        return

    perms = me.guild_permissions
    if perms.administrator:
        await ctx.send(embed=ok(
            "I have **Administrator** — every feature is unlocked.\n\n"
            "Just make sure my role is dragged **above** the roles I need to moderate "
            "(Server Settings → Roles), otherwise bans/kicks on higher members still fail.",
            "✅ Permissions look good",
        ))
        return

    missing = [(p, why) for p, why in REQUIRED_PERMS.items() if not getattr(perms, p, False)]
    if not missing:
        await ctx.send(embed=ok("All required permissions are present.", "✅ Permissions look good"))
        return

    lines = [f"`{p}` → {why}" for p, why in missing]
    embed = err("\n".join(lines)[:3900], f"❌ Missing {len(missing)} permission(s)")
    embed.set_footer(text="Fix: Server Settings → Roles → Synergy, or re-invite with Administrator")
    await ctx.send(embed=embed)

    # Role hierarchy warning
    above = [r.name for r in ctx.guild.roles
             if r.position > me.top_role.position and not r.is_default()]
    if above:
        await ctx.send(embed=info(
            "My role **" + me.top_role.name + "** sits below: " + ", ".join(above[:10]) +
            "\n\nModeration on those members will fail until you move my role higher "
            "(Server Settings → Roles → drag **" + me.top_role.name + "** up).",
            "⚠️ Role position",
        ))


# ===========================================================================
# 10. EVENTS
# ===========================================================================

_WHEEL_PANEL_REGISTERED = False


@bot.event
async def on_ready() -> None:
    global _WHEEL_PANEL_REGISTERED
    # Re-attach the persistent buttons so they keep working after a restart
    for view in (GiveawayView(), TicketPanelView(), TicketCloseView()):
        try:
            bot.add_view(view)
        except Exception as exc:
            print(f"Could not register view: {exc}")
    # The wheel panel outlives the process: register it exactly once per process.
    if not _WHEEL_PANEL_REGISTERED:
        try:
            bot.add_view(WheelPanelView())
            _WHEEL_PANEL_REGISTERED = True
            print("Wheel panel view registered (buttons survive restarts).")
        except Exception as exc:
            print(f"Could not register wheel panel view: {exc}")
    print("=" * 60)
    print(f"Logged in as {bot.user} (id: {getattr(bot.user, 'id', '?')})")
    print(f"Prefix: {PREFIX}   Commands loaded: {len(bot.commands)}")
    print(f"Watching handle: {WATCH_HANDLE}")
    print(f"Data file: {os.path.abspath(DATA_FILE)}")
    cached = sum(len(g.members) for g in bot.guilds)
    print(f"Members intent: {'on' if bot.intents.members else 'off'} — {cached} member(s) cached")
    print("=" * 60)

    if not alive_beacon.is_running():
        alive_beacon.start()

    # Load saved warnings/giveaways and resume any timers
    await restore_state()

    # Daily board + champion roles start only after state is restored, so the
    # first tick can never post before last_board_date is known.
    if not daily_pulse.is_running():
        daily_pulse.start()

    # Settle any auction that finished while the bot was offline
    try:
        notice = _auction_sync()
        if notice:
            print(f"Auction settled: {notice}")
    except Exception as exc:
        print(f"Auction sync failed: {exc}")

    # Re-sync tickets against what actually exists in Discord
    try:
        await reconcile_tickets()
    except Exception as exc:
        print(f"Ticket reconciliation failed: {exc}")
    if not any(isinstance(t, asyncio.Task) and t.get_name() == "autosave" for t in asyncio.all_tasks()):
        task = asyncio.create_task(_flush_loop())
        task.set_name("autosave")

    try:
        synced = await bot.tree.sync()
        print(f"Synced {len(synced)} slash commands (may take up to an hour to appear).")
    except Exception as exc:
        print(f"Slash command sync skipped: {exc}")


@bot.event
async def on_member_join(member: discord.Member) -> None:
    """Auto-role the new member, then DM the OWNER OF THIS SERVER by name."""
    guild = member.guild

    # --- auto-role ---
    role_id = SETTINGS["autorole"].get(str(guild.id))
    if role_id:
        role = guild.get_role(role_id)
        me = guild.me
        if role is not None and me is not None and me.top_role > role:
            try:
                await member.add_roles(role, reason="Auto-role on join")
                print(f"Auto-role: gave {role.name} to {member}")
            except Exception as exc:
                print(f"Auto-role failed for {member}: {exc}")

    # --- DM the server owner (deliberately NOT the bot's own owner) ---
    owner = guild.owner
    if owner is None:
        try:
            owner = await bot.fetch_user(guild.owner_id)
        except Exception:
            owner = None
    if owner is None:
        return

    owner_name = getattr(owner, "display_name", None) or getattr(owner, "name", "server owner")
    embed = discord.Embed(
        title="👋 New member joined",
        description=(
            f"**{member}** (`{member.id}`) just joined **{guild.name}**.\n\n"
            f"You're the owner of this server, **{owner_name}** — "
            f"this is your heads-up, {owner_name}.\n\n"
            f"**Members now:** {guild.member_count}\n"
            f"**Account created:** {discord.utils.format_dt(member.created_at, 'R')}\n"
            f"**Joined:** {discord.utils.format_dt(member.joined_at, 'R') if member.joined_at else 'just now'}"
        ),
        colour=COLOUR_INFO,
    )
    if member.display_avatar:
        embed.set_thumbnail(url=member.display_avatar.url)
    embed.set_footer(text=f"Owner of {guild.name}: {owner_name}")

    try:
        await owner.send(embed=embed)
        print(f"Join DM sent to server owner {owner} ({owner_name}) about {member}")
    except discord.Forbidden:
        print(f"Could not DM server owner {owner} — their DMs are closed")
        await log_action(guild, f"Join DM to owner failed (DMs closed). New member: {member}")
    except Exception as exc:
        print(f"Join DM failed: {exc}")


@bot.event
async def on_message(message: discord.Message) -> None:
    if message.author.bot:
        return

    # --- message-driven drops and support messages ---
    if message.guild is not None:
        key = str(message.guild.id)
        n = MSG_COUNTS.get(key, 0) + 1
        MSG_COUNTS[key] = n
        mark_dirty()
        if n % YT_EVERY_MESSAGES == 0:
            asyncio.create_task(_spawn_yt(message.guild))
        if n % PROMO_EVERY_MESSAGES == 0:
            asyncio.create_task(_post_promo(message.guild))

    # AFK auto-clear
    if message.author.id in AFK and not message.content.startswith(PREFIX):
        reason = AFK.pop(message.author.id)
        try:
            await message.channel.send(
                f"👋 Welcome back {message.author.mention} — you were AFK: {reason}",
                delete_after=8,
            )
        except Exception:
            pass

    # First message of the day from an announced role → one red ANSI line.
    if message.guild is not None:
        await _arrival_announce(message)

    await bot.process_commands(message)


# ---------------------------------------------------------------------------
# Greeting auto-reply
#
# A short "hi"/"hello" from a member gets a welcome back plus a staff ping, at
# most once every 6 hours per person so it can never become spam.
# ---------------------------------------------------------------------------
AUTO_REPLIES: list[dict] = [
    {
        "key": "greet",
        "triggers": {"hi", "hii", "hello", "helo", "hey", "heyy", "yo", "sup", "hola",
                     "salam", "salaam", "heya", "greetings", "good morning", "gm",
                     "good evening"},
        "reply": "\U0001F44B Welcome {user}!{staff}",
        "cooldown": 6 * 3600,
        "staff": True,
        "max_words": 6,
    },
    {
        "key": "thanks",
        "triggers": {"thanks", "thank you", "ty", "thx", "appreciate it", "cheers"},
        "reply": "Anytime, {user}! \U0001F64C",
        "cooldown": 30 * 60,
        "max_words": 6,
    },
    {
        "key": "bye",
        "triggers": {"bye", "goodbye", "cya", "see ya", "see you", "gn", "good night"},
        "reply": "See you soon, {user}! \U0001F44B",
        "cooldown": 30 * 60,
        "max_words": 6,
    },
    {
        "key": "howareyou",
        "triggers": {"how are you", "hows it going", "how's it going", "how are u",
                     "you good", "how you doing"},
        "reply": "Running smooth and online \u2014 thanks for asking, {user}!",
        "cooldown": 60 * 60,
        "max_words": 8,
    },
    {
        "key": "laugh",
        "triggers": {"lol", "lmao", "rofl", "haha", "hahaha"},
        "reply": "\U0001F602",
        "cooldown": 15 * 60,
        "max_words": 2,
    },
    {
        "key": "rules",
        "triggers": {"rules", "server rules", "read rules"},
        "reply": "Check the rules channel, {user} \u2014 and {staff} can answer anything unclear.",
        "cooldown": 60 * 60,
        "staff": True,
        "max_words": 6,
    },
    {
        "key": "apply",
        "triggers": {"how do i apply", "apply", "become a creator", "content creator"},
        "reply": "Use `/apply <your channel>` to become a content creator, {user} \u2014 "
                 "accepted creators get 1 spin token.",
        "cooldown": 60 * 60,
        "max_words": 8,
    },
    {
        "key": "wheel",
        "triggers": {"spin wheel", "how do i spin", "spinwheel", "how to spin"},
        "reply": "`/passwheel` shows your tokens and odds, `/passwheel spin` uses one token, "
                 "{user}.",
        "cooldown": 60 * 60,
        "max_words": 8,
    },
    {
        "key": "tokens",
        "triggers": {"how do i get tokens", "spin token", "spin tokens", "need tokens"},
        "reply": "Spin tokens come from staff \u2014 ask {staff} for one, {user}.",
        "cooldown": 60 * 60,
        "staff": True,
        "max_words": 8,
    },
    {
        "key": "whoareyou",
        "triggers": {"who are you", "what are you", "who made you", "who owns you"},
        "reply": "I'm Synergy \u2014 moderation, giveaways and the prize wheel. Ask {staff} for anything human.",
        "cooldown": 60 * 60,
        "staff": True,
        "max_words": 6,
    },
    {
        "key": "gg",
        "triggers": {"gg", "good game", "wp", "well played"},
        "reply": "GG {user}! \U0001F3AE",
        "cooldown": 10 * 60,
        "max_words": 3,
    },
    {
        "key": "brb",
        "triggers": {"brb", "be right back", "afk"},
        "reply": "No rush, {user} \u2014 see you in a bit.",
        "cooldown": 10 * 60,
        "max_words": 5,
    },
    {
        "key": "nice",
        "triggers": {"nice", "pog", "poggers", "lets go", "let's go"},
        "reply": "\U0001F525",
        "cooldown": 10 * 60,
        "max_words": 3,
    },
    {
        "key": "helpme",
        "triggers": {"help", "need help", "anyone here", "can someone help"},
        "reply": "{staff} \u2014 {user} needs a hand.",
        "cooldown": 30 * 60,
        "staff": True,
        "max_words": 6,
    },
]

GREETED: dict[str, float] = {}   # "<user>:<rule>" -> last reply timestamp


def _auto_reply_for(content: str) -> tuple[Optional[dict], int]:
    """First matching rule (by longest trigger) and the word count of the message."""
    words = re.findall(r"[a-z']+", content.lower())
    if not words:
        return None, 0
    joined = " ".join(words)
    best: Optional[dict] = None
    best_len = 0
    for rule in AUTO_REPLIES:
        if len(words) > rule["max_words"]:
            continue
        for trigger in rule["triggers"]:
            t = trigger.lower()
            if len(t.split()) == 1:
                hit = t in words
            else:
                hit = t in joined
            if hit and len(t) > best_len:
                best, best_len = rule, len(t)
    return best, len(words)


@bot.listen("on_message")
async def auto_reply(message: discord.Message) -> None:
    if message.author.bot or message.guild is None:
        return
    content = (message.content or "").strip()
    if not content or content.startswith(PREFIX):
        return

    rule, _ = _auto_reply_for(content)
    if rule is None:
        return

    role = message.guild.get_role(SUPPORT_ROLE_ID) if SUPPORT_ROLE_ID else None
    if role is not None and any(
        getattr(r, "id", None) == role.id for r in getattr(message.author, "roles", [])
    ):
        return  # never ping staff at staff

    text = rule["reply"].format(
        user=message.author.mention,
        staff=f" {role.mention}" if rule.get("staff") and role is not None else "",
    )
    text = re.sub(r" {2,}", " ", text).strip()
    try:
        await message.reply(
            text,
            mention_author=False,
            allowed_mentions=discord.AllowedMentions(roles=True, users=False, everyone=False),
        )
    except Exception as exc:  # noqa: BLE001
        print(f"Auto-reply failed: {exc}")


@bot.command(name="echoslash")
async def echoslash(ctx: commands.Context, *, text: str = "hello") -> None:
    """Simple echo, handy for testing the prefix works."""
    await ctx.reply(text, mention_author=False)


@bot.event
async def on_command_error(ctx: commands.Context, error: Exception) -> None:
    if isinstance(error, commands.CommandNotFound):
        return
    if isinstance(error, commands.MissingRequiredArgument):
        await ctx.send(embed=err(f"Missing `{error.param.name}`.\nTry `{PREFIX}help {ctx.command.name}`."))
        return
    if isinstance(error, commands.BadArgument):
        await ctx.send(embed=err(f"{error}\nTry `{PREFIX}help {ctx.command.name}`."))
        return
    if isinstance(error, commands.MissingPermissions):
        await ctx.send(embed=err("You don't have permission to do that."))
        return
    if isinstance(error, commands.BotMissingPermissions):
        missing = ", ".join(error.missing_permissions)
        await ctx.send(embed=err(f"I'm missing permissions: `{missing}`."))
        return
    if isinstance(error, commands.CommandOnCooldown):
        await ctx.send(embed=err(f"Cooldown — try again in {error.retry_after:.1f}s."))
        return
    if isinstance(error, commands.NoPrivateMessage):
        await ctx.send(embed=err("That only works inside a server."))
        return
    if isinstance(error, commands.MemberNotFound):
        await ctx.send(
            embed=err(f"I can't find **{error.argument}**. Mention them, or paste their user ID.")
        )
        return
    if isinstance(error, commands.RoleNotFound):
        await ctx.send(embed=err(f"No role called **{error.argument}** here — check the spelling."))
        return
    if isinstance(error, commands.ChannelNotFound):
        await ctx.send(embed=err(f"No channel called **{error.argument}** here."))
        return
    if isinstance(error, commands.CheckFailure):
        await ctx.send(embed=err("You can't use that here."))
        return
    if isinstance(error, commands.CommandInvokeError) and error.original is not None:
        error = error.original
        if isinstance(error, discord.Forbidden):
            await ctx.send(
                embed=err("Discord refused that — I'm missing a permission or my role sits too low.")
            )
            return
        if isinstance(error, discord.NotFound):
            await ctx.send(embed=err("That message, member or channel no longer exists."))
            return
        if isinstance(error, discord.HTTPException):
            await ctx.send(embed=err("Discord API hiccup — try again in a moment."))
            return
    # Unexpected: log with a short id so a report can be matched to this line.
    ref = secrets.token_hex(3)
    print(f"[{ref}] Unhandled error in {ctx.command}: {error!r}")
    try:
        await ctx.send(
            embed=err(
                f"Something went wrong on my side (ref `{ref}`). "
                "It's been logged — try again, or tell an admin the reference."
            )
        )
    except Exception:
        pass


# ===========================================================================
# 7f. SPIN THE WHEEL  (tokens, six rarities, admin-supplied rewards only)
# ===========================================================================
#
# One token = one spin, and the token is burned before the wheel moves.
# A rarity with no rewards simply drops out of the pool, so nothing is ever
# won that an admin did not add. Legendary is locked until the player has
# spun LEGENDARY_MIN_SPINS times. The result is only ever shown to the
# spinner (ephemeral interaction reply, or a DM for the prefix version).

SPINWHEEL: dict[str, dict] = {}   # guild_id -> {"rewards": {}, "tokens": {}, "spins": {}}

LEGENDARY_MIN_SPINS = 20

# Only these accounts may hand out spin tokens — not admins, not the server owner.
SPIN_TOKEN_ADMINS: set[int] = {
    1482430255972221050,   # themasteroogway_
    1521772916914786384,   # matrexxx._.
}

# Owner-only exception: everyone else on the list must grant tokens to someone new.
SPIN_SELF_GRANT_ALLOWED: set[int] = {
    1482430255972221050,   # themasteroogway_
}

SPIN_RARITIES: list[dict] = [
    {"key": "common",    "label": "Common",     "emoji": "⚪", "weight": 50, "color": 0x95A5A6, "min_spins": 0},
    {"key": "rare",      "label": "Rare",       "emoji": "🔵", "weight": 25, "color": 0x3498DB, "min_spins": 0},
    {"key": "superrare", "label": "Super Rare", "emoji": "🟣", "weight": 12, "color": 0x9B59B6, "min_spins": 0},
    {"key": "epic",      "label": "Epic",       "emoji": "🟠", "weight": 7,  "color": 0xE67E22, "min_spins": 0},
    {"key": "mythic",    "label": "Mythic",     "emoji": "🔴", "weight": 4,  "color": 0xE91E63, "min_spins": 0},
    {"key": "legendary", "label": "Legendary",  "emoji": "🟡", "weight": 2,  "color": 0xFFD700,
     "min_spins": LEGENDARY_MIN_SPINS},
]
SPIN_BY_KEY: dict[str, dict] = {r["key"]: r for r in SPIN_RARITIES}
SPIN_ALIASES: dict[str, str] = {
    "common": "common", "c": "common", "com": "common",
    "rare": "rare", "r": "rare",
    "superrare": "superrare", "super rare": "superrare", "super-rare": "superrare",
    "sr": "superrare", "super": "superrare",
    "epic": "epic", "e": "epic",
    "mythic": "mythic", "m": "mythic", "mythical": "mythic",
    "legendary": "legendary", "l": "legendary", "legend": "legendary", "leg": "legendary",
}
_SPIN_POINTERS = ["⬆️", "↗️", "➡️", "↘️", "⬇️", "↙️", "⬅️", "↖️"]


def _wheel(guild_id: int) -> dict:
    key = str(guild_id)
    w = SPINWHEEL.get(key)
    if w is None:
        w = {"rewards": {}, "tokens": {}, "spins": {}}
        SPINWHEEL[key] = w
    w.setdefault("rewards", {})
    w.setdefault("tokens", {})
    w.setdefault("spins", {})
    return w


def _wheel_tokens(w: dict, user_id: int) -> int:
    return int(w["tokens"].get(str(user_id), 0))


def _wheel_audit(w: dict, actor_id: int, target_id: int, delta: int, balance: int) -> None:
    """Every token change made by a human is recorded, so a grant can be proven later."""
    log = w.setdefault("audit", [])
    log.append({
        "at": round(time.time(), 3),
        "by": int(actor_id),
        "to": int(target_id),
        "delta": int(delta),
        "balance": int(balance),
    })
    if len(log) > 200:
        del log[:-200]


def _grant_spin_token(user_id: int, guild_id: int, actor_id: int, amount: int = 1) -> int:
    """Add tokens outside the command surface (e.g. accepting a content creator).

    Every caller lands in the same audit trail as /passwheel tokens, so a grant is
    always attributable even when it was triggered by another command.
    """
    w = _wheel(guild_id)
    current = _wheel_tokens(w, user_id)
    new = max(0, current + amount)
    if new:
        w["tokens"][str(user_id)] = new
    else:
        w["tokens"].pop(str(user_id), None)
    _wheel_audit(w, actor_id, user_id, amount, new)
    mark_dirty()
    return new


def _wheel_spins(w: dict, user_id: int) -> int:
    return int(w["spins"].get(str(user_id), 0))


def _wheel_pool(w: dict, spins: int) -> list[tuple[dict, list[dict]]]:
    """Rarities that are both unlocked for this player and stocked with rewards."""
    pool: list[tuple[dict, list[dict]]] = []
    for rarity in SPIN_RARITIES:
        rows = w["rewards"].get(rarity["key"]) or []
        if not rows:
            continue
        if spins < rarity["min_spins"]:
            continue
        pool.append((rarity, rows))
    return pool


def _wheel_pick(pool: list[tuple[dict, list[dict]]]) -> tuple[dict, dict, int]:
    """Weighted rarity first (higher rarity = smaller weight), then one reward in it.

    Returns the slot index too: a win consumes that exact entry, so duplicate names
    or links can never remove the wrong one.
    """
    total = sum(r["weight"] for r, _ in pool)
    roll = random.uniform(0, total)
    upto = 0.0
    chosen = pool[-1]
    for rarity, rows in pool:
        upto += rarity["weight"]
        if roll <= upto:
            chosen = (rarity, rows)
            break
    rarity, rows = chosen
    index = random.randrange(len(rows))
    return rarity, rows[index], index


def _no_pool_reason(w: dict, spins: int) -> str:
    """Say why nothing can be drawn — an emptied wheel and a locked one are different."""
    stocked = [r for r in SPIN_RARITIES if w["rewards"].get(r["key"])]
    if not stocked:
        return (
            "The wheel is empty — no rewards have been added yet. "
            f"An admin can add one with `{PREFIX}spinwheel add`."
        )
    locked = [r for r in stocked if spins < r["min_spins"]]
    if locked:
        need = ", ".join(f"{r['label']} at {r['min_spins']} spins" for r in locked)
        return (
            f"Nothing is available to you yet — the remaining rewards unlock at: {need}. "
            f"You're on **{spins}** spin(s); your token wasn't used."
        )
    return (
        "Nothing available right now — every reward for your level has been claimed. "
        "Your token wasn't used; an admin can restock with "
        f"`{PREFIX}spinwheel add`."
    )


def _wheel_odds(pool: list[tuple[dict, list[dict]]]) -> str:
    total = sum(r["weight"] for r, _ in pool) or 1
    parts = []
    for rarity, rows in pool:
        pct = rarity["weight"] / total * 100
        parts.append(f"{rarity['emoji']} **{rarity['label']}** {pct:.1f}% · {len(rows)} reward(s)")
    return "\n".join(parts) or "—"


def _wheel_frame(label: str, index: int) -> discord.Embed:
    pointer = _SPIN_POINTERS[index % len(_SPIN_POINTERS)]
    return info(
        f"```\n        {pointer}\n   ┌───────────────┐\n   │   🎡  {label:<9}│\n   └───────────────┘\n```",
        "🎡 Spinning…",
    )


async def _wheel_reply(ctx: commands.Context, embed: discord.Embed, *, ephemeral: bool = True) -> None:
    """Ephemeral for slash, DM for prefix — a reward is never shown in public."""
    if ctx.interaction is not None:
        if ctx.interaction.response.is_done():
            await ctx.interaction.followup.send(embed=embed, ephemeral=ephemeral)
        else:
            await ctx.interaction.response.send_message(embed=embed, ephemeral=ephemeral)
        return
    if not ephemeral:
        await ctx.send(embed=embed)
        return
    try:
        await ctx.author.send(embed=embed)
        await ctx.send(embed=info("Sent to your DMs — spins are private."), delete_after=8)
    except discord.Forbidden:
        await ctx.send(
            embed=err("I can't DM you. Turn on **Direct Messages** from server members, then try again."),
            delete_after=10,
        )


# ---------------------------------------------------------------------------
# Persistent interactive panel
#
# Design choice (documented here on purpose): the panel message is SHARED and
# carries no per-user state, so it keeps working after any number of 45-minute
# restarts. The owner id is recorded in the embed footer for accountability,
# but every presser acts on THEIR OWN data: pressing Spin spends the presser's
# own token and draws for them. This avoids storing per-user state inside a
# process that dies constantly, and means one panel serves the whole server.
# A panel whose message was deleted simply stops existing; every handler also
# tolerates a missing interaction.message and never crashes the bot.
# ---------------------------------------------------------------------------


def _wheel_result_embed(result: dict) -> discord.Embed:
    """The private final card shown after a panel-button spin."""
    rarity = result["rarity"]
    reward = result["reward"]
    link = reward.get("url") or ""
    claim = f"[🔗 Open your reward]({link})" if link else "*No link attached — contact an admin to claim it.*"
    embed = discord.Embed(
        title=f"{rarity['emoji']} {rarity['label']}!",
        description=(
            f"## {reward['name']}\n\n{claim}\n\n"
            "🔒 Only you can see this — the reward has left the wheel."
        ),
        color=rarity["color"],
    )
    embed.add_field(name="Spin", value=f"#{int(result['new_spins'])}")
    embed.add_field(name="Tokens left", value=str(int(result["tokens_left"])))
    remaining = max(0, LEGENDARY_MIN_SPINS - int(result["new_spins"]))
    embed.set_footer(
        text=(
            f"Legendary unlocks in {remaining} more spin(s)"
            if remaining
            else "Legendary is unlocked"
        )
    )
    return embed


def _wheel_panel_embed(guild_id: int, owner_id: int) -> discord.Embed:
    w = _wheel(guild_id)
    stocked = sum(len(w["rewards"].get(r["key"]) or []) for r in SPIN_RARITIES)
    embed = info(
        "Press a button below — every presser sees and spins with **their own** "
        "tokens, so one panel works for the whole server.\n\n"
        f"🎟 **Spin** — spend one token\n"
        "📊 **Stats** — your spins, tokens, 💎 diamonds and legendary progress\n"
        "🎁 **Rewards** — what is on the wheel right now\n"
        "🎯 **Odds** — your current draw chances\n\n"
        f"Rewards stocked: **{stocked}** · Legendary unlocks at "
        f"**{LEGENDARY_MIN_SPINS}** spins.",
        "🎡 The Wheel — interactive panel",
    )
    embed.set_footer(text=f"owner:{int(owner_id)} · panel survives restarts")
    return embed


class WheelPanelView(discord.ui.View):
    """Persistent wheel panel (timeout=None, stable custom_ids).

    Registered once at startup with ``bot.add_view``. Holds no per-user data:
    every click re-reads module state and acts on ``interaction.user`` only.
    See the design note above for why the panel is intentionally shared.
    """

    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(label="Spin", emoji="🎟", style=discord.ButtonStyle.success,
                       custom_id="wheel:spin")
    async def spin(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        try:
            if interaction.guild is None or interaction.user is None:
                await interaction.response.send_message(
                    "This panel only works inside a server.", ephemeral=True
                )
                return
            result, reason = _wheel_spin_state(interaction.guild.id, interaction.user.id)
            if result is None:
                await interaction.response.send_message(
                    embed=err(reason or "Nothing was spun — your token wasn't used."), ephemeral=True
                )
                return
            embed = _wheel_result_embed(result)
            await interaction.response.send_message(embed=embed, ephemeral=True)
            # Best-effort DM copy, exactly like the command version.
            try:
                await interaction.user.send(embed=embed)
            except Exception:
                pass
        except discord.NotFound:
            # Message/panel deleted mid-click: nothing to do, never crash.
            return
        except Exception as exc:  # noqa: BLE001
            print(f"Wheel panel spin failed: {exc!r}")
            try:
                if not interaction.response.is_done():
                    await interaction.response.send_message(
                        "The wheel hiccuped — your token was not used. Try again.", ephemeral=True
                    )
            except Exception:
                pass

    @discord.ui.button(label="Stats", emoji="📊", style=discord.ButtonStyle.primary,
                       custom_id="wheel:stats")
    async def stats(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        try:
            if interaction.guild is None:
                return await interaction.response.send_message(
                    "This panel only works inside a server.", ephemeral=True
                )
            w = _wheel(interaction.guild.id)
            uid = interaction.user.id
            spins = _wheel_spins(w, uid)
            tokens = _wheel_tokens(w, uid)
            remaining = max(0, LEGENDARY_MIN_SPINS - spins)
            lucky = _lucky(interaction.guild.id)["users"].get(str(uid)) or {"level": 1, "diamonds": 0}
            embed = info(
                f"**Spins:** {spins}\n**Tokens:** {tokens}\n"
                f"**Lucky pass:** Lv **{int(lucky.get('level', 1))}** · "
                f"💎 **{int(lucky.get('diamonds', 0))}** · {_coins(_eco(uid)['bal'])}\n"
                f"**Legendary:** " + ("unlocked ✅" if remaining == 0 else f"{remaining} more spin(s) 🔒"),
                f"📊 {interaction.user.display_name}",
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
        except Exception as exc:  # noqa: BLE001
            print(f"Wheel panel stats failed: {exc!r}")

    @discord.ui.button(label="Rewards", emoji="🎁", style=discord.ButtonStyle.secondary,
                       custom_id="wheel:rewards")
    async def rewards(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        try:
            if interaction.guild is None:
                return await interaction.response.send_message(
                    "This panel only works inside a server.", ephemeral=True
                )
            w = _wheel(interaction.guild.id)
            lines: list[str] = []
            for rarity in SPIN_RARITIES:
                rows = w["rewards"].get(rarity["key"]) or []
                if not rows:
                    continue
                lines.append(f"**{rarity['emoji']} {rarity['label']}**")
                lines.extend(f"`{i}.` {row['name']}" for i, row in enumerate(rows, 1))
                lines.append("")
            if not lines:
                await interaction.response.send_message(
                    embed=info(f"The wheel is empty. Admins: `{PREFIX}spinwheel add`.", "🎁 Rewards"),
                    ephemeral=True,
                )
                return
            embed = info("\n".join(lines)[:3900], "🎁 Wheel rewards")
            embed.set_footer(text="Links are only ever shown to the winner")
            await interaction.response.send_message(embed=embed, ephemeral=True)
        except Exception as exc:  # noqa: BLE001
            print(f"Wheel panel rewards failed: {exc!r}")

    @discord.ui.button(label="Odds", emoji="🎯", style=discord.ButtonStyle.secondary,
                       custom_id="wheel:odds")
    async def odds(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        try:
            if interaction.guild is None:
                return await interaction.response.send_message(
                    "This panel only works inside a server.", ephemeral=True
                )
            w = _wheel(interaction.guild.id)
            uid = interaction.user.id
            spins = _wheel_spins(w, uid)
            pool = _wheel_pool(w, spins)
            locked = [r for r in SPIN_RARITIES if spins < r["min_spins"] and w["rewards"].get(r["key"])]
            note = ""
            if locked:
                note = "\n\n🔒 " + ", ".join(
                    f"**{r['label']}** at {r['min_spins']} spins" for r in locked
                )
            embed = info(f"{_wheel_odds(pool)}{note}", f"🎯 {interaction.user.display_name}'s odds")
            await interaction.response.send_message(embed=embed, ephemeral=True)
        except Exception as exc:  # noqa: BLE001
            print(f"Wheel panel odds failed: {exc!r}")


@bot.hybrid_group(
    name="passwheel",
    aliases=["spinwheel"],
    description="Spin the wheel for a reward (needs a spin token)",
    invoke_without_command=True,
)
@commands.guild_only()
async def spinwheel(ctx: commands.Context) -> None:
    """Your tokens, spins and the current wheel odds."""
    w = _wheel(ctx.guild.id)
    uid = ctx.author.id
    tokens = _wheel_tokens(w, uid)
    spins = _wheel_spins(w, uid)
    pool = _wheel_pool(w, spins)
    locked = [r for r in SPIN_RARITIES if spins < r["min_spins"]]
    note = ""
    if locked:
        note = (
            f"\n\n🔒 **{locked[0]['label']}** unlocks after **{locked[0]['min_spins']} spins** "
            f"— you're at **{spins}**, {max(0, locked[0]['min_spins'] - spins)} to go."
        )
    # Read-only view of the lucky record: viewing the panel never creates a row.
    lucky = _lucky(ctx.guild.id)["users"].get(str(uid)) or {"level": 1, "diamonds": 0}
    embed = info(
        f"**Spin tokens:** {tokens}\n**Total spins:** {spins}\n"
        f"**Lucky pass:** Lv **{int(lucky.get('level', 1))}** · "
        f"💎 **{int(lucky.get('diamonds', 0))}** · {_coins(_eco(uid)['bal'])}\n\n"
        f"**Current odds**\n{_wheel_odds(pool)}{note}\n\n"
        f"`{PREFIX}spinwheel spin` · `{PREFIX}spinwheel lucky` · "
        f"`{PREFIX}spinwheel pass` · `{PREFIX}spinwheel list`",
        "🎡 The Wheel",
    )
    await _wheel_reply(ctx, embed)



def _wheel_spin_state(guild_id: int, user_id: int) -> tuple[Optional[dict], Optional[str]]:
    """Burn one token and draw a reward, mutating the shared wheel state.

    Shared by the slash/prefix `spin` command and the persistent panel button,
    so both paths enforce exactly the same rules: the token is spent before the
    wheel moves, the drawn prize is consumed from its slot, and an emptied
    rarity drops out of the pool. Returns `(result, error_message)`.
    """
    w = _wheel(guild_id)
    tokens = _wheel_tokens(w, user_id)
    spins = _wheel_spins(w, user_id)

    if tokens <= 0:
        return None, (
            f"You have **no spin tokens**. Ask an admin for one with `{PREFIX}spinwheel tokens`."
        )

    pool = _wheel_pool(w, spins)
    if not pool:
        return None, _no_pool_reason(w, spins)

    reel = [r["label"] for r, _ in pool]

    # Token is spent before the wheel moves, so a crash can never give a free spin.
    w["tokens"][str(user_id)] = tokens - 1
    if w["tokens"][str(user_id)] <= 0:
        w["tokens"].pop(str(user_id), None)
    w["spins"][str(user_id)] = spins + 1

    rarity, reward, slot = _wheel_pick(pool)

    # The prize leaves the pool: only this one entry, even if its rarity still has
    # other rewards. An emptied rarity drops out of the odds automatically.
    claimed_rows = w["rewards"].get(rarity["key"]) or []
    if 0 <= slot < len(claimed_rows) and claimed_rows[slot] is reward:
        claimed_rows.pop(slot)
    if not claimed_rows:
        w["rewards"].pop(rarity["key"], None)
    mark_dirty()

    return {
        "rarity": rarity,
        "reward": reward,
        "reel": reel,
        "new_spins": spins + 1,
        "tokens_before": tokens,
        "spins_before": spins,
        "tokens_left": max(0, tokens - 1),
    }, None


@spinwheel.command(name="spin", description="Spend one token and spin the wheel")
@commands.guild_only()
async def spin_spin(ctx: commands.Context) -> None:
    """Burn one token, spin, and show the reward to nobody else."""
    result, reason = _wheel_spin_state(ctx.guild.id, ctx.author.id)
    if result is None:
        await _wheel_reply(ctx, err(reason or "Nothing was spun — your token wasn't used."))
        return

    w = _wheel(ctx.guild.id)
    uid = ctx.author.id
    tokens = int(result["tokens_before"])
    spins = int(result["spins_before"])
    rarity = result["rarity"]
    reward = result["reward"]
    new_spins = int(result["new_spins"])
    reel = result["reel"]

    frames = [_wheel_frame(reel[i % len(reel)], i) for i in range(8)]
    frames.append(_wheel_frame(rarity["label"], 8))

    if ctx.interaction is not None:
        await ctx.interaction.response.send_message(embed=frames[0], ephemeral=True)
        message = await ctx.interaction.original_response()
    else:
        try:
            message = await ctx.author.send(embed=frames[0])
        except discord.Forbidden:
            # Nothing was delivered, so refund the spin instead of eating the token.
            refunded = True
            try:
                w["tokens"][str(uid)] = tokens
                w["spins"][str(uid)] = spins
                if not spins:
                    w["spins"].pop(str(uid), None)
                mark_dirty()
            except Exception as exc:  # noqa: BLE001
                refunded = False
                print(f"Token refund failed: {exc}")

            if refunded:
                note = (
                    "I can't DM you, and the wheel result must stay private — "
                    "your token was **refunded**. Enable DMs from server members and retry."
                )
            else:
                # Neither delivery nor refund worked: say so plainly, never silently.
                note = (
                    f"Your spin could not be delivered or refunded. Staff, please add a "
                    f"token back to this member by hand. (Reward was **{reward['name']}**, "
                    f"{rarity['label']}.)"
                )
            await ctx.send(embed=err(note), delete_after=20 if refunded else None)
            return

    delay = 0.18
    for frame in frames[1:]:
        await asyncio.sleep(delay)
        delay = min(delay * 1.22, 0.75)
        try:
            await message.edit(embed=frame)
        except discord.HTTPException:
            break

    link = reward.get("url") or ""
    claim = (
        f"[🔗 Open your reward]({link})"
        if link
        else "*No link attached — contact an admin to claim it.*"
    )

    # Deliver the reward privately by DM first; the channel reply only ever gets a
    # receipt, so the link never depends on the ephemeral message being readable.
    dm_sent = False
    dm_embed = discord.Embed(
        title=f"{rarity['emoji']} You won: {rarity['label']}",
        description=f"## {reward['name']}\n\n{claim}",
        color=rarity["color"],
    )
    dm_embed.set_footer(text=f"Spin #{new_spins} · {max(0, tokens - 1)} token(s) left")
    # The raw URL also goes in the message body: embeds can be collapsed or stripped,
    # a plain URL on its own line is always visible and copyable.
    dm_text = f"**{reward['name']}**"
    if link:
        dm_text += f"\n{link}"
    try:
        await ctx.author.send(content=dm_text, embed=dm_embed)
        dm_sent = True
    except discord.Forbidden:
        dm_sent = False
    except Exception as exc:  # noqa: BLE001
        print(f"Reward DM failed: {exc}")
        dm_sent = False

    if dm_sent:
        description = (
            f"## {reward['name']}\n\n{claim}\n\n"
            "📬 Sent to your DMs too, so the link won't disappear."
        )
    else:
        description = (
            f"## {reward['name']}\n\n{claim}\n\n"
            "⚠️ I couldn't DM you (your DMs are closed) — this is your only copy."
        )

    result = discord.Embed(
        title=f"{rarity['emoji']} {rarity['label']}!",
        description=description,
        color=rarity["color"],
    )
    result.add_field(name="Spin", value=f"#{new_spins}")
    result.add_field(name="Tokens left", value=str(max(0, tokens - 1)))
    if result.description:
        result.description += "\n\n🎯 Claimed — this reward is no longer on the wheel."
    remaining = max(0, LEGENDARY_MIN_SPINS - new_spins)
    result.set_footer(
        text=(
            f"Legendary unlocks in {remaining} more spin(s)"
            if remaining
            else "Legendary is unlocked"
        )
    )
    try:
        await message.edit(embed=result)
    except discord.HTTPException:
        pass


@spinwheel.command(name="add", description="Add a reward link to the wheel (admin)")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def spin_add(ctx: commands.Context, rarity: str, name: str, url: Optional[str] = None) -> None:
    """!spinwheel add <common|rare|superrare|epic|mythic|legendary> <name> [link]"""
    key = SPIN_ALIASES.get(rarity.strip().lower())
    if key is None:
        await _wheel_reply(
            ctx,
            err("Unknown rarity. Use one of: " + ", ".join(r["label"] for r in SPIN_RARITIES)),
        )
        return
    name = name.strip()
    if not name:
        await _wheel_reply(ctx, err("Give the reward a name."))
        return
    w = _wheel(ctx.guild.id)
    rows = w["rewards"].setdefault(key, [])
    rows.append({
        "name": name[:100],
        "url": (url or "").strip()[:500],
        "by": ctx.author.id,
        "at": time.time(),
    })
    mark_dirty()
    meta = SPIN_BY_KEY[key]
    await _wheel_reply(
        ctx,
        ok(
            f"Added **{name}** to {meta['emoji']} **{meta['label']}** "
            f"(reward #{len(rows)}).\nOdds: {_wheel_odds(_wheel_pool(w, 0))}",
            "🎡 Reward added",
        ),
    )


@spinwheel.command(name="remove", description="Remove a reward by number (admin)")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def spin_remove(ctx: commands.Context, rarity: str, number: int) -> None:
    """!spinwheel remove <rarity> <number from !spinwheel list>"""
    key = SPIN_ALIASES.get(rarity.strip().lower())
    if key is None:
        await _wheel_reply(ctx, err("Unknown rarity."))
        return
    w = _wheel(ctx.guild.id)
    rows = w["rewards"].get(key) or []
    if not 1 <= number <= len(rows):
        await _wheel_reply(
            ctx,
            err(f"{SPIN_BY_KEY[key]['label']} has {len(rows)} reward(s) — pick 1-{len(rows)}."),
        )
        return
    gone = rows.pop(number - 1)
    if not rows:
        w["rewards"].pop(key, None)
    mark_dirty()
    await _wheel_reply(ctx, ok(f"Removed **{gone['name']}** from {SPIN_BY_KEY[key]['label']}.", "🎡 Reward removed"))


@spinwheel.command(name="tokens", description="Give or take spin tokens (restricted)")
@commands.guild_only()
async def spin_tokens(ctx: commands.Context, member: discord.Member, amount: int) -> None:
    """!spinwheel tokens @member 3   (negative amounts take tokens away)"""
    if ctx.author.id not in SPIN_TOKEN_ADMINS:
        await _wheel_reply(
            ctx,
            err("Only **@themasteroogway_** and **@matrexxx._.** can hand out spin tokens."),
        )
        return
    if member.id == ctx.author.id and ctx.author.id not in SPIN_SELF_GRANT_ALLOWED:
        # Self-granting is blocked for the managers, but the owner may top himself up.
        await _wheel_reply(
            ctx,
            err("You can't give yourself spin tokens — ask the other manager to grant them."),
        )
        return
    if amount == 0:
        await _wheel_reply(ctx, err("Amount can't be zero."))
        return
    w = _wheel(ctx.guild.id)
    current = _wheel_tokens(w, member.id)
    new = max(0, current + amount)
    if new:
        w["tokens"][str(member.id)] = new
    else:
        w["tokens"].pop(str(member.id), None)
    _wheel_audit(w, ctx.author.id, member.id, amount, new)
    mark_dirty()
    verb = "gave" if amount > 0 else "took"
    await _wheel_reply(
        ctx,
        ok(f"{verb.capitalize()} **{abs(amount)}** token(s) {'to' if amount > 0 else 'from'} "
           f"{member.mention}.\nThey now hold **{new}** (was {current}).", "🎟 Tokens"),
    )


# Open to everyone on purpose: no permission check, no role gate.
@spinwheel.command(name="list", description="See every reward on the wheel")
@commands.guild_only()
async def spin_list(ctx: commands.Context) -> None:
    """Every reward on the wheel, grouped by rarity. Links are never shown here."""
    w = _wheel(ctx.guild.id)
    lines: list[str] = []
    for rarity in SPIN_RARITIES:
        rows = w["rewards"].get(rarity["key"]) or []
        if not rows:
            continue
        lines.append(f"**{rarity['emoji']} {rarity['label']}**")
        for i, row in enumerate(rows, 1):
            # Name only: a link is only ever revealed to the person who wins it.
            lines.append(f"`{i}.` {row['name']}")
        lines.append("")
    if not lines:
        await _wheel_reply(ctx, info(f"No rewards yet. Admins: `{PREFIX}spinwheel add`.", "🎡 Empty wheel"))
        return
    embed = info("\n".join(lines)[:3900], "🎡 Wheel rewards")
    embed.add_field(
        name="Odds (your current pool)",
        value=_wheel_odds(_wheel_pool(w, _wheel_spins(w, ctx.author.id))),
        inline=False,
    )
    embed.set_footer(
        text=(
            f"Legendary needs {LEGENDARY_MIN_SPINS}+ spins · 1 token per spin · "
            "links appear only to the winner"
        )
    )
    await _wheel_reply(ctx, embed)


@spinwheel.command(name="stats", description="Your spins, tokens and legendary progress")
@commands.guild_only()
async def spin_stats(ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
    """Spin count, token balance and how far the legendary unlock is."""
    target = member or ctx.author
    w = _wheel(ctx.guild.id)
    spins = _wheel_spins(w, target.id)
    tokens = _wheel_tokens(w, target.id)
    remaining = max(0, LEGENDARY_MIN_SPINS - spins)
    embed = info(
        f"**Spins:** {spins}\n**Tokens:** {tokens}\n**Legendary:** "
        + ("unlocked ✅" if remaining == 0 else f"{remaining} more spin(s) 🔒"),
        f"🎡 {target.display_name}",
    )
    await _wheel_reply(ctx, embed)


@spinwheel.command(name="panel", description="Post the persistent interactive wheel panel (admin)")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def spin_panel(ctx: commands.Context) -> None:
    """Post a panel whose buttons keep working across every bot restart.

    The panel is shared: each presser spins with their own tokens and sees
    their own stats. The owner id is stored in the embed footer for the record.
    """
    embed = _wheel_panel_embed(ctx.guild.id, ctx.author.id)
    await ctx.send(embed=embed, view=WheelPanelView())


# ===========================================================================
# 7g. LUCKY WHEEL + PASS  (coins from the economy, diamonds from LUCKY)
# ===========================================================================
#
# A second wheel that costs coins instead of tokens and pays coins, diamonds,
# pass XP or a token. Every spin also grants base XP; XP raises the pass level,
# and each newly crossed level pays once (100 coins + 2 diamonds, plus a token
# every 5th level). `level` is stored so a restart can never pay the same level
# twice -- only levels crossed after the stored value are rewarded.

LUCKY: dict[str, dict] = {}   # guild_id -> {"users": {}, "spins": 0, "coin_payout": 0, ...}

LUCKY_COST = 100              # coins per lucky spin
LUCKY_BASE_XP = 10            # every spin grants this much pass XP
PASS_XP_PER_LEVEL = 250       # level = 1 + xp // 250
PASS_LEVEL_COINS = 100        # paid per newly crossed level
PASS_LEVEL_DIAMONDS = 2
PASS_TOKEN_EVERY = 5          # every 5th level also pays one spin token

# Exactly one of these is awarded per spin. Weights sum to 100.
LUCKY_OUTCOMES: list[dict] = [
    {"key": "coins_small",  "label": "150 coins",     "emoji": "🪙", "kind": "coins",    "amount": 150, "weight": 35},
    {"key": "coins_big",    "label": "400 coins",     "emoji": "💰", "kind": "coins",    "amount": 400, "weight": 20},
    {"key": "dia_small",    "label": "5 diamonds",    "emoji": "💎", "kind": "diamonds", "amount": 5,   "weight": 20},
    {"key": "dia_big",      "label": "15 diamonds",   "emoji": "💠", "kind": "diamonds", "amount": 15,  "weight": 8},
    {"key": "xp",           "label": "25 pass XP",    "emoji": "✨", "kind": "xp",       "amount": 25,  "weight": 12},
    {"key": "token",        "label": "1 spin token",  "emoji": "🎟", "kind": "token",    "amount": 1,   "weight": 5},
]
LUCKY_LABEL = "Synergy · wheel"


def _lucky(guild_id: int) -> dict:
    key = str(guild_id)
    state = LUCKY.get(key)
    if state is None:
        state = {"users": {}, "spins": 0, "coin_payout": 0, "diamond_payout": 0,
                 "token_payout": 0, "coins_spent": 0,
                 "coin_level_payout": 0, "diamond_level_payout": 0}
        LUCKY[key] = state
        mark_dirty()
    state.setdefault("users", {})
    for field, default in (("spins", 0), ("coin_payout", 0), ("diamond_payout", 0),
                           ("token_payout", 0), ("coins_spent", 0),
                           ("coin_level_payout", 0), ("diamond_level_payout", 0)):
        state.setdefault(field, default)
    return state


def _lucky_user(guild_id: int, user_id: int) -> dict:
    """Per-user lucky record. `level` is what has already been paid for."""
    users = _lucky(guild_id)["users"]
    key = str(user_id)
    rec = users.get(key)
    if rec is None:
        rec = {"diamonds": 0, "xp": 0, "level": 1, "lucky_spins": 0}
        users[key] = rec
        # A fresh row must reach disk even if nothing else changes this tick.
        mark_dirty()
    rec.setdefault("diamonds", 0)
    rec.setdefault("xp", 0)
    rec.setdefault("level", 1 + int(rec["xp"]) // PASS_XP_PER_LEVEL)
    rec.setdefault("lucky_spins", 0)
    return rec


def _pass_level(xp: int) -> int:
    return 1 + max(0, int(xp)) // PASS_XP_PER_LEVEL


def _pass_milestone(level: int) -> int:
    """Next level that pays a token -- 5, 10, 15 ... (strictly above `level`)."""
    return (max(1, int(level)) // PASS_TOKEN_EVERY + 1) * PASS_TOKEN_EVERY


def _lucky_pick() -> dict:
    total = sum(o["weight"] for o in LUCKY_OUTCOMES)
    roll = random.uniform(0, total)
    upto = 0.0
    for outcome in LUCKY_OUTCOMES:
        upto += outcome["weight"]
        if roll <= upto:
            return outcome
    return LUCKY_OUTCOMES[-1]


def _pass_add_xp(guild_id: int, user_id: int, amount: int) -> dict:
    """Add XP and pay only for levels not paid before. Returns a summary dict."""
    rec = _lucky_user(guild_id, user_id)
    before = int(rec["level"])
    rec["xp"] = int(rec["xp"]) + max(0, int(amount))
    after = _pass_level(rec["xp"])
    summary = {"before": before, "after": before, "levels": 0,
               "coins": 0, "diamonds": 0, "tokens": 0}
    if after > before:
        for lvl in range(before + 1, after + 1):
            summary["coins"] += PASS_LEVEL_COINS
            summary["diamonds"] += PASS_LEVEL_DIAMONDS
            if lvl % PASS_TOKEN_EVERY == 0:
                summary["tokens"] += 1
        rec["level"] = after
        rec["diamonds"] = int(rec["diamonds"]) + summary["diamonds"]
        if summary["coins"]:
            _eco(user_id)["bal"] = int(_eco(user_id).get("bal", 0)) + summary["coins"]
        for _ in range(summary["tokens"]):
            _grant_spin_token(user_id, guild_id, actor_id=0, amount=1)
        state = _lucky(guild_id)
        state["coin_level_payout"] = int(state.get("coin_level_payout", 0)) + summary["coins"]
        state["diamond_level_payout"] = int(state.get("diamond_level_payout", 0)) + summary["diamonds"]
        state["token_payout"] = int(state["token_payout"]) + summary["tokens"]
        summary["after"] = after
        summary["levels"] = after - before
    return summary


async def _lucky_reply(ctx: commands.Context, embed: discord.Embed) -> None:
    """Ephemeral for slash; a normal channel reply for the prefix version."""
    if ctx.interaction is not None:
        if ctx.interaction.response.is_done():
            await ctx.interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await ctx.interaction.response.send_message(embed=embed, ephemeral=True)
        return
    await ctx.send(embed=embed)


@spinwheel.command(name="lucky", description="Spin for coins and diamonds (costs 100 coins)")
@commands.guild_only()
async def spin_lucky(ctx: commands.Context) -> None:
    """Pay 100 coins, draw one outcome, and always gain base pass XP."""
    gid = ctx.guild.id
    uid = ctx.author.id
    wallet = _eco(uid)
    balance = int(wallet.get("bal", 0))
    if balance < LUCKY_COST:
        await _lucky_reply(
            ctx,
            err(
                f"A lucky spin costs {_coins(LUCKY_COST)} and you have {_coins(balance)}. "
                f"You need **{LUCKY_COST - balance:,}** more — nothing was charged.\n"
                f"Earn coins with `{PREFIX}eco daily` or `{PREFIX}eco work`.",
                "🎡 Not enough coins",
            ),
        )
        return

    # Charge first, exactly once; the entry fee is never taken twice.
    wallet["bal"] = balance - LUCKY_COST
    state = _lucky(gid)
    state["spins"] = int(state["spins"]) + 1
    state["coins_spent"] = int(state["coins_spent"]) + LUCKY_COST
    rec = _lucky_user(gid, uid)
    rec["lucky_spins"] = int(rec["lucky_spins"]) + 1

    outcome = _lucky_pick()
    coins = 0
    diamonds = 0
    xp = LUCKY_BASE_XP
    if outcome["kind"] == "coins":
        coins = int(outcome["amount"])
        wallet["bal"] = int(wallet["bal"]) + coins
        state["coin_payout"] = int(state["coin_payout"]) + coins
    elif outcome["kind"] == "diamonds":
        diamonds = int(outcome["amount"])
        rec["diamonds"] = int(rec["diamonds"]) + diamonds
        state["diamond_payout"] = int(state["diamond_payout"]) + diamonds
    elif outcome["kind"] == "xp":
        xp += int(outcome["amount"])
    elif outcome["kind"] == "token":
        _grant_spin_token(uid, gid, actor_id=0, amount=int(outcome["amount"]))
        state["token_payout"] = int(state["token_payout"]) + int(outcome["amount"])

    levelup = _pass_add_xp(gid, uid, xp)
    mark_dirty()

    lines = [f"## {outcome['emoji']} {outcome['label']}", ""]
    if coins:
        lines.append(f"Paid out {_coins(coins)}.")
    elif diamonds:
        lines.append(f"Paid out 💎 **{diamonds}** diamond(s).")
    elif outcome["kind"] == "token":
        lines.append("Paid out 🎟 **1** spin token (see `!spinwheel stats`).")
    else:
        lines.append(f"Paid out ✨ **{outcome['amount']}** pass XP.")
    if levelup["levels"]:
        bonus = f"🆙 **Level {levelup['after']}!** +{levelup['coins']} coins, +{levelup['diamonds']} diamonds"
        if levelup["tokens"]:
            bonus += f", +{levelup['tokens']} spin token(s)"
        lines.append(bonus)
    lines.append(f"Cost {LUCKY_COST} coins · +{xp} XP")

    embed = info("\n".join(lines), "🎡 Lucky wheel")
    embed.add_field(name="Coins", value=_coins(int(wallet["bal"])), inline=True)
    embed.add_field(name="Diamonds", value=f"💎 **{int(rec['diamonds']):,}**", inline=True)
    embed.add_field(
        name="Pass",
        value=f"Lv **{int(rec['level'])}** · {int(rec['xp']) % PASS_XP_PER_LEVEL}/{PASS_XP_PER_LEVEL} XP",
        inline=True,
    )
    embed.set_footer(text=f"{LUCKY_LABEL} · lucky spin #{int(state['spins'])}")
    await _lucky_reply(ctx, embed)


@spinwheel.command(name="pass", description="Your lucky pass level, XP and next milestone")
@commands.guild_only()
async def spin_pass(ctx: commands.Context) -> None:
    """Progression card: level, XP, spins, diamonds and the next token milestone."""
    gid = ctx.guild.id
    uid = ctx.author.id
    rec = _lucky_user(gid, uid)
    xp = int(rec["xp"])
    level = int(rec["level"])
    into = xp % PASS_XP_PER_LEVEL
    milestone = _pass_milestone(level)
    to_go = (milestone - level) * PASS_XP_PER_LEVEL - into
    lines = [
        f"**Level:** {level}",
        f"**XP:** {into}/{PASS_XP_PER_LEVEL} into this level · {xp:,} total",
        f"**Next level:** {PASS_XP_PER_LEVEL - into} XP → +{PASS_LEVEL_COINS} coins, "
        f"+{PASS_LEVEL_DIAMONDS} diamonds",
        f"**Lucky spins:** {int(rec['lucky_spins'])}",
        f"**💎 Diamonds:** {int(rec['diamonds']):,}",
        f"**Coins:** {_coins(int(_eco(uid).get('bal', 0)))}",
        "",
        f"**Next milestone — Level {milestone}:** 🎟 1 spin token "
        f"(+{PASS_LEVEL_COINS} coins, +{PASS_LEVEL_DIAMONDS} diamonds) in {max(0, to_go):,} XP",
    ]
    embed = info("\n".join(lines), "🎟 Lucky pass")
    embed.set_footer(text=f"{LUCKY_LABEL} · 1 level per {PASS_XP_PER_LEVEL} XP · token every {PASS_TOKEN_EVERY} levels")
    await _lucky_reply(ctx, embed)


# ===========================================================================
# 7h. DAILY BOARD · CHAMPIONS · ARRIVALS · DIAMOND SHOP
#
# Everything here is written with the 45-minute restart in mind: every piece of
# state lives in a module dict that _serialize()/restore_state() round-trip.
# ===========================================================================

DAILY_DEFAULT_TIME = "12:00"
DAILY_DEFAULT_TZ = "Asia/Dubai"
CHAMPION_CHECK_SECONDS = 600.0
CHAMPION_WEEKLY_NAME = "WEEKLY CHAMPION"
CHAMPION_MONTHLY_NAME = "MONTHLY CHAMPION"
WEEKLY_COLOUR = 0x00E5FF
MONTHLY_COLOUR = 0xFFD700

_last_champion_check = 0.0


# --------------------------------------------------------------- time helpers

def _valid_timezone(name: str) -> bool:
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(name)
        return True
    except Exception:
        # zoneinfo/database can be absent (e.g. Windows) — the default is fixed.
        return name in (DAILY_DEFAULT_TZ, "UTC")


def _zone(name: str):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        if name == DAILY_DEFAULT_TZ:
            return timezone(timedelta(hours=4))  # Dubai has no DST
        return timezone.utc


def _guild_ping_cfg(guild_id: int) -> dict:
    """Per-guild ping config, defaulting to ON at 12:00 Asia/Dubai.

    An explicit `!dailyping off` persists `enabled: False`, so a missing row is
    the only case that falls back to the default schedule.
    """
    defaults = {"time": DAILY_DEFAULT_TIME, "tz": DAILY_DEFAULT_TZ,
                "enabled": True, "channel": 0}
    cfg = (SETTINGS.get("dailyping") or {}).get(str(guild_id))
    if not isinstance(cfg, dict):
        return defaults
    defaults.update(cfg)
    return defaults


def _guild_tz_name(guild_id: int) -> str:
    name = str(_guild_ping_cfg(guild_id).get("tz") or DAILY_DEFAULT_TZ)
    return name if _valid_timezone(name) else DAILY_DEFAULT_TZ


def _local_now(guild_id: int, now: Optional[float] = None) -> datetime:
    return datetime.fromtimestamp(
        time.time() if now is None else float(now), tz=_zone(_guild_tz_name(guild_id))
    )


# ------------------------------------------------------------------ score/board

def _score(user_id: int, guild_id: int) -> int:
    """Canonical score = token-wheel spins × 10 + lucky pass level × 100 + coins ÷ 10.

    Only state that already exists is counted. Absent rows mean zero — we never
    call _eco()/_lucky_user() here, because both would create a fresh default
    wallet/level and hand every stranger a non-zero score.
    """
    try:
        gid = str(guild_id)
        w = SPINWHEEL.get(gid) or {}
        spins = int((w.get("spins") or {}).get(str(user_id), 0) or 0)
        lucky = ((LUCKY.get(gid) or {}).get("users") or {}).get(str(user_id)) or {}
        level = int(lucky.get("level", 0) or 0) if lucky else 0
        coins = int((ECONOMY.get(str(user_id)) or {}).get("bal", 0) or 0)
        return max(0, spins) * 10 + max(0, level) * 100 + max(0, coins) // 10
    except Exception:
        return 0


def _score_candidates(guild_id: int) -> set[int]:
    """Only users with real recorded activity can appear on the board."""
    gid = str(guild_id)
    ids: set[int] = set()
    w = SPINWHEEL.get(gid) or {}
    for uid in (w.get("spins") or {}):
        try:
            ids.add(int(uid))
        except (TypeError, ValueError):
            continue
    for uid in ((LUCKY.get(gid) or {}).get("users") or {}):
        try:
            ids.add(int(uid))
        except (TypeError, ValueError):
            continue
    for uid in ECONOMY:
        try:
            ids.add(int(uid))
        except (TypeError, ValueError):
            continue
    return ids


def _leaderboard(guild_id: int, limit: int = 10) -> list[tuple[int, int]]:
    rows = [(uid, _score(uid, guild_id)) for uid in _score_candidates(guild_id)]
    rows = [row for row in rows if row[1] > 0]
    rows.sort(key=lambda row: (-row[1], row[0]))
    return rows[:max(1, int(limit))]


MAIN_CHAT_HINTS = ("general", "main chat", "main-chat", "mainchat", "main", "chat", "lounge")


def _is_main_chat(channel) -> bool:
    """True when the channel name looks like the server's main chat.

    Channel names carry decoration like ``「💬」general`` or ``#general``, so the
    name is reduced to lowercase words before matching.
    """
    raw = str(getattr(channel, "name", "") or "").lower()
    words = re.sub(r"[^a-z0-9 ]+", " ", raw).split()
    joined = " ".join(words)
    if not joined:
        return False
    return any(hint in joined or hint == w for w in words for hint in MAIN_CHAT_HINTS)


def _board_channel(guild: discord.Guild, cfg: dict):
    """Explicit channel → main chat (general) → system → first usable.

    The daily board belongs in the main chat, not whichever channel happens to be
    first in the list. An explicit ``!dailyping 12:00 #channel`` always wins.
    """
    candidates = []
    try:
        if int(cfg.get("channel") or 0):
            candidates.append(guild.get_channel(int(cfg["channel"])))
    except (TypeError, ValueError):
        pass
    for channel in candidates:
        if channel is not None and hasattr(channel, "send"):
            return channel

    text_channels = list(getattr(guild, "text_channels", []) or [])
    me = getattr(guild, "me", None)

    def _usable(channel) -> bool:
        if channel is None or not hasattr(channel, "send"):
            return False
        try:
            return me is None or channel.permissions_for(me).send_messages
        except Exception:
            return True

    for channel in text_channels:
        if _is_main_chat(channel) and _usable(channel):
            return channel

    try:
        yt = (SETTINGS.get("yt_channel") or {}).get(str(guild.id))
        if yt:
            candidates.append(guild.get_channel(int(yt)))
    except (TypeError, ValueError):
        pass
    candidates.append(getattr(guild, "system_channel", None))
    for channel in candidates:
        if channel is not None and hasattr(channel, "send"):
            return channel
    for channel in text_channels:
        if _usable(channel):
            return channel
    return None


async def _daily_board_post(guild: discord.Guild, now: Optional[float] = None) -> bool:
    """Post today's board at most once, with catch-up if the bot was down."""
    cfg = _guild_ping_cfg(guild.id)
    if not cfg or not bool(cfg.get("enabled", False)):
        return False
    try:
        hh, mm = (int(p) for p in str(cfg.get("time", DAILY_DEFAULT_TIME)).split(":"))
    except (TypeError, ValueError):
        hh, mm = 12, 0
    local = _local_now(guild.id, now)
    if local.hour * 60 + local.minute < hh * 60 + mm:
        return False
    day_key = local.date().isoformat()
    if (SETTINGS.get("last_board_date") or {}).get(str(guild.id)) == day_key:
        return False

    channel = _board_channel(guild, cfg)
    if channel is None:
        print(f"Daily board: no postable channel in guild {guild.id} — skipping this check.")
        return False

    rows = _leaderboard(guild.id, 10)
    if rows:
        body = "\n".join(
            f"**{i}.** <@{uid}> — **{score:,}** pts" for i, (uid, score) in enumerate(rows, 1)
        )
    else:
        body = "No scores yet — be the first on the board!"
    content = (
        f"@everyone 🏆 **Daily Leaderboard** — {day_key}\n{body}\n\nKeep grinding! 🔥"
    )

    # Mark + persist BEFORE the send: a crash after the send can never double-post.
    SETTINGS.setdefault("last_board_date", {})[str(guild.id)] = day_key
    save_data()
    try:
        await channel.send(
            content,
            allowed_mentions=discord.AllowedMentions(everyone=True, users=True, roles=False),
        )
    except Exception as exc:  # noqa: BLE001
        print(f"Daily board post failed in guild {guild.id}: {exc!r}")
        return False
    return True


# ------------------------------------------------------------------- champions

def _period_keys(guild_id: int, now: Optional[float] = None) -> tuple[str, str]:
    local = _local_now(guild_id, now)
    iso = local.isocalendar()
    return (
        f"{iso.year}-W{int(iso.week):02d}",
        f"{local.year}-{local.month:02d}",
    )


async def _ensure_champion_roles(guild: discord.Guild) -> dict[str, Optional[discord.Role]]:
    found: dict[str, Optional[discord.Role]] = {}
    specs = (
        ("weekly", CHAMPION_WEEKLY_NAME, WEEKLY_COLOUR),
        ("monthly", CHAMPION_MONTHLY_NAME, MONTHLY_COLOUR),
    )
    for kind, name, colour in specs:
        role = next(
            (r for r in getattr(guild, "roles", []) if (r.name or "").upper() == name),
            None,
        )
        if role is None:
            try:
                role = await guild.create_role(
                    name=name, colour=discord.Colour(colour),
                    hoist=False, mentionable=False,
                    reason="Synergy: champion role auto-created",
                )
            except discord.Forbidden:
                print(f"⚠️ Cannot create '{name}' in guild {guild.id}: missing Manage Roles")
                role = None
            except Exception as exc:  # noqa: BLE001
                print(f"⚠️ Could not create '{name}' in guild {guild.id}: {exc!r}")
                role = None
        found[kind] = role
    return found


async def _resolve_member(guild: discord.Guild, user_id: int):
    if not user_id:
        return None
    member = guild.get_member(user_id) if hasattr(guild, "get_member") else None
    if member is not None:
        return member
    try:
        return await guild.fetch_member(user_id)
    except Exception:
        return None


def _has_role(member, role) -> bool:
    return any(getattr(r, "id", None) == getattr(role, "id", None) for r in getattr(member, "roles", []))


async def _assign_champion(
    guild: discord.Guild, kind: str, period: str, role, leader_id: int
) -> bool:
    """Idempotent within a period: never re-grants, never double-removes."""
    gid = str(guild.id)
    stored = CHAMPIONS[kind].get(gid) or {}
    stored_period = str(stored.get("period") or "")
    stored_user = int(stored.get("user_id") or 0)
    leader_id = int(leader_id or 0)

    # Same period, same holder → nothing to do at all.
    if stored_period == period and stored_user == leader_id:
        return False
    if role is None:
        return False  # no permission — retried on the next check, never persisted

    old_member = await _resolve_member(guild, stored_user) if stored_user else None
    if old_member is not None and stored_user != leader_id and _has_role(old_member, role):
        try:
            await old_member.remove_roles(role, reason=f"Synergy: {kind} champion ended")
        except Exception as exc:  # noqa: BLE001
            print(f"⚠️ Could not remove {kind} champion role from {stored_user}: {exc!r}")

    if not leader_id:
        CHAMPIONS[kind][gid] = {"period": period, "user_id": 0}
        mark_dirty()
        return True

    member = await _resolve_member(guild, leader_id)
    if member is None:
        return False
    if not _has_role(member, role):
        try:
            await member.add_roles(role, reason=f"Synergy: {kind} champion {period}")
        except Exception as exc:  # noqa: BLE001
            print(f"⚠️ Could not grant {kind} champion role to {leader_id}: {exc!r}")
            return False
    CHAMPIONS[kind][gid] = {"period": period, "user_id": leader_id}
    mark_dirty()
    return True


async def _champion_tick(
    now: Optional[float] = None,
    guilds: Optional[list] = None,
    force: bool = False,
) -> None:
    global _last_champion_check
    stamp = time.time() if now is None else float(now)
    if not force and stamp - _last_champion_check < CHAMPION_CHECK_SECONDS:
        return
    _last_champion_check = stamp
    for guild in list(bot.guilds if guilds is None else guilds):
        try:
            weekly_key, monthly_key = _period_keys(guild.id, now)
            roles = await _ensure_champion_roles(guild)
            rows = _leaderboard(guild.id, 1)
            leader_id = rows[0][0] if rows else 0
            await _assign_champion(guild, "weekly", weekly_key, roles.get("weekly"), leader_id)
            await _assign_champion(guild, "monthly", monthly_key, roles.get("monthly"), leader_id)
        except Exception as exc:  # noqa: BLE001
            print(f"⚠️ Champion check failed in guild {getattr(guild, 'id', '?')}: {exc!r}")


# -------------------------------------------------------------------- arrivals

def _red_ansi(text: str) -> str:
    return "```ansi\n\u001b[1;31m" + text + "\n```"


def _arrival_text_for(guild: discord.Guild, member) -> Optional[str]:
    """Highest-priority announced role wins; custom map text overrides defaults."""
    custom = ARRIVAL_ROLES.get(str(guild.id)) or {}
    best_priority = -1
    best_text: Optional[str] = None
    for role in getattr(member, "roles", []) or []:
        name = (getattr(role, "name", "") or "").upper()
        rid = str(getattr(role, "id", ""))
        mapped = custom.get(rid)
        if name == CHAMPION_MONTHLY_NAME:
            priority, default = 100, "[THE MONTHLY CHAMPION HAS ARRIVED]"
        elif name == CHAMPION_WEEKLY_NAME:
            priority, default = 90, "[THE WEEKLY CHAMPION HAS ARRIVED]"
        elif SUPPORT_ROLE_ID and getattr(role, "id", 0) == SUPPORT_ROLE_ID:
            priority, default = 80, "[THE OWNER HAS ARRIVED]"
        elif mapped:
            priority, default = 50, mapped
        else:
            continue
        text = mapped or default
        if priority > best_priority:
            best_priority, best_text = priority, text
    if best_text is None and getattr(member, "id", 0) == getattr(guild, "owner_id", -1):
        best_text = custom.get("owner") or "[THE OWNER HAS ARRIVED]"
    return best_text


async def _arrival_announce(message: discord.Message) -> None:
    try:
        if message.author.bot or message.guild is None:
            return
        guild = message.guild
        member = message.author
        text = _arrival_text_for(guild, member)
        if not text:
            return
        uid = str(member.id)
        gid = str(guild.id)
        day_key = _local_now(guild.id).date().isoformat()
        if (ARRIVAL_LAST.get(gid) or {}).get(uid) == day_key:
            return
        # Mark before sending: two rapid messages can never produce two lines.
        ARRIVAL_LAST.setdefault(gid, {})[uid] = day_key
        mark_dirty()
        await message.channel.send(_red_ansi(text))
    except Exception as exc:  # noqa: BLE001
        print(f"Arrival announcement failed: {exc!r}")


# ----------------------------------------------------------------- background

@tasks.loop(seconds=60)
async def daily_pulse() -> None:
    try:
        await _daily_tick()
    except Exception as exc:  # noqa: BLE001
        print(f"Daily pulse failed: {exc!r}")


async def _daily_tick(now: Optional[float] = None, guilds: Optional[list] = None) -> None:
    for guild in list(bot.guilds if guilds is None else guilds):
        try:
            await _daily_board_post(guild, now)
        except Exception as exc:  # noqa: BLE001
            print(f"⚠️ Daily board check failed in guild {getattr(guild, 'id', '?')}: {exc!r}")
    try:
        await _champion_tick(now, guilds)
    except Exception as exc:  # noqa: BLE001
        print(f"⚠️ Champion tick failed: {exc!r}")


# ------------------------------------------------------- prefix-only admin cmds

@bot.command(name="dailyping")
@commands.guild_only()
@commands.has_permissions(administrator=True)
async def dailyping_cmd(
    ctx: commands.Context,
    value: Optional[str] = None,
    channel: Optional[discord.TextChannel] = None,
) -> None:
    """Show or set the daily @everyone leaderboard ping.

    Usage: !dailyping 12:00 [#channel] · !dailyping off · !dailyping on
    """
    gid = str(ctx.guild.id)
    cfg = SETTINGS.setdefault("dailyping", {}).setdefault(gid, {})
    cfg.setdefault("time", DAILY_DEFAULT_TIME)
    cfg.setdefault("tz", DAILY_DEFAULT_TZ)
    cfg.setdefault("enabled", True)
    cfg.setdefault("channel", 0)

    if value is None:
        last = (SETTINGS.get("last_board_date") or {}).get(gid, "never")
        where = ctx.guild.get_channel(int(cfg.get("channel") or 0))
        await ctx.send(embed=info(
            f"**Status:** {'on' if cfg.get('enabled') else 'off'}\n"
            f"**Time:** `{cfg.get('time', DAILY_DEFAULT_TIME)}` ({cfg.get('tz', DAILY_DEFAULT_TZ)})\n"
            f"**Channel:** {where.mention if where else 'auto (configured / system / first usable)'}\n"
            f"**Last posted:** {last}\n\n"
            f"Set with `{PREFIX}dailyping 12:00` or `{PREFIX}dailyping 12:00 #channel`; "
            f"turn it off with `{PREFIX}dailyping off`.",
            "📣 Daily leaderboard ping",
        ))
        return

    word = value.strip().lower()
    if word in ("off", "disable", "stop", "false"):
        cfg["enabled"] = False
        save_data()
        await ctx.send(embed=ok("Daily leaderboard ping is **off**.", "📣 Saved"))
        return
    if word in ("on", "enable", "start", "true"):
        cfg["enabled"] = True
        save_data()
        await ctx.send(embed=ok(
            f"Daily ping is **on** at `{cfg['time']}` ({cfg['tz']}).", "📣 Saved"
        ))
        return

    if not re.fullmatch(r"(?:[01]?\d|2[0-3]):[0-5]\d", value.strip()):
        await ctx.send(embed=err(
            f"`{value}` isn't a time. Use **HH:MM** in 24-hour form, e.g. `{PREFIX}dailyping 12:00` "
            f"or `{PREFIX}dailyping 09:30`.",
            "❌ Bad time",
        ))
        return
    hh, mm = (int(p) for p in value.strip().split(":"))
    cfg["time"] = f"{hh:02d}:{mm:02d}"
    cfg["enabled"] = True
    if channel is not None:
        cfg["channel"] = channel.id
    save_data()
    where = ctx.guild.get_channel(int(cfg.get("channel") or 0))
    await ctx.send(embed=ok(
        f"Daily leaderboard ping set to `{cfg['time']}` ({cfg['tz']}) "
        f"→ {where.mention if where else 'auto channel'}.",
        "📣 Saved",
    ))


@bot.group(name="arrival", invoke_without_command=True, case_insensitive=True)
@commands.guild_only()
@commands.has_permissions(administrator=True)
async def arrival_group(
    ctx: commands.Context,
    role: Optional[discord.Role] = None,
    *,
    text: str = "",
) -> None:
    """Map an announced role to its red arrival line.

    Usage: !arrival @Role | TEXT   ·   !arrival list
    """
    if role is None:
        await ctx.send(embed=info(
            f"Usage: `{PREFIX}arrival @Role | TEXT` — set the red line posted when "
            f"that role speaks first each day.\nSee the current map with `{PREFIX}arrival list`.\n"
            "Built-in roles (MONTHLY/WEEKLY CHAMPION, support role, server owner) work "
            "without any setup.",
            "📣 Arrival announcements",
        ))
        return
    cleaned = text.strip()
    if cleaned.startswith("|"):
        cleaned = cleaned[1:].strip()
    if not cleaned:
        await ctx.send(embed=err(f"Give the text too: `{PREFIX}arrival @{role.name} | TEXT`."))
        return
    gid = str(ctx.guild.id)
    ARRIVAL_ROLES.setdefault(gid, {})[str(role.id)] = cleaned[:200]
    mark_dirty()
    save_data()
    await ctx.send(embed=ok(
        f"{role.mention} now announces with:\n{_red_ansi(cleaned[:200])}",
        "📣 Arrival text saved",
    ))


@arrival_group.command(name="list")
@commands.guild_only()
@commands.has_permissions(administrator=True)
async def arrival_list(ctx: commands.Context) -> None:
    """Show the default and custom arrival announcements."""
    gid = str(ctx.guild.id)
    custom = ARRIVAL_ROLES.get(gid) or {}
    lines = [
        f"**{CHAMPION_MONTHLY_NAME}** → `[THE MONTHLY CHAMPION HAS ARRIVED]` (built in)",
        f"**{CHAMPION_WEEKLY_NAME}** → `[THE WEEKLY CHAMPION HAS ARRIVED]` (built in)",
        "**Support role / server owner** → `[THE OWNER HAS ARRIVED]` (built in)",
    ]
    if custom:
        lines.append("")
        lines.append("**Custom**")
        for rid, text in custom.items():
            role = ctx.guild.get_role(int(rid)) if str(rid).isdigit() else None
            where = role.mention if role else f"`deleted role {rid}`"
            lines.append(f"{where} → `{text}`")
    else:
        lines.append("\nNo custom roles yet. Add one with `!arrival @Role | TEXT`.")
    await ctx.send(embed=info("\n".join(lines)[:3900], "📣 Arrival announcements"))


# ------------------------------------------------------------------ diamond shop

DIAMOND_SHOP: list[dict] = [
    {"key": "token", "label": "1 spin token", "cost": 25, "kind": "token", "amount": 1},
    {"key": "token5", "label": "5 spin tokens", "cost": 100, "kind": "token", "amount": 5},
    {"key": "role:VIP", "label": "VIP role", "cost": 150, "kind": "role",
     "role_name": "VIP", "colour": 0x00E5FF},
    {"key": "role:Diamond", "label": "Diamond role", "cost": 400, "kind": "role",
     "role_name": "Diamond", "colour": 0x9B59B6},
    {"key": "flair", "label": "✨ nickname flair", "cost": 60, "kind": "flair"},
]
DIAMOND_SHOP_BY_KEY: dict[str, dict] = {item["key"].lower(): item for item in DIAMOND_SHOP}
SHOP_ALIASES = {
    "vip": "role:vip", "diamond": "role:diamond", "role:vip": "role:vip",
    "role:diamond": "role:diamond", "tokens": "token", "token5": "token5",
}


def _shop_owned(guild_id: int, user_id: int) -> dict:
    gid, uid = str(guild_id), str(user_id)
    return SHOP_OWNED.setdefault(gid, {}).setdefault(uid, {"roles": [], "flair": False})


def _shop_item(raw: str) -> Optional[dict]:
    key = (raw or "").strip().lower()
    key = SHOP_ALIASES.get(key, key)
    return DIAMOND_SHOP_BY_KEY.get(key)


def _shop_catalogue_text() -> str:
    return "\n".join(
        f"`{item['key']}` — **{item['cost']}** 💎 · {item['label']}" for item in DIAMOND_SHOP
    )


@spinwheel.command(name="shop", description="Spend diamonds on tokens, roles and flair")
@commands.guild_only()
async def spin_shop(ctx: commands.Context) -> None:
    """The fixed diamond catalogue. Prices never change at runtime."""
    rec = _lucky_user(ctx.guild.id, ctx.author.id)
    embed = info(
        f"**Your balance:** 💎 **{int(rec['diamonds']):,}** diamonds\n\n"
        f"{_shop_catalogue_text()}\n\n"
        f"Buy with `{PREFIX}passwheel buy <item>`.",
        "💎 Diamond shop",
    )
    embed.set_footer(text="Diamonds come from lucky-wheel spins and pass level-ups")
    await _lucky_reply(ctx, embed)


@spinwheel.command(name="buy", description="Buy a diamond-shop item")
@commands.guild_only()
async def spin_buy(ctx: commands.Context, item_key: str) -> None:
    """Buy tokens, a permanent role, or the nickname flair with diamonds."""
    item = _shop_item(item_key)
    if item is None:
        await _lucky_reply(ctx, err(
            f"No shop item called `{item_key}`.\n\n{_shop_catalogue_text()}", "💎 Unknown item"
        ))
        return

    gid, uid = ctx.guild.id, ctx.author.id
    rec = _lucky_user(gid, uid)
    owned = _shop_owned(gid, uid)
    balance = int(rec["diamonds"])
    cost = int(item["cost"])
    guild = ctx.guild
    me = guild.me

    # --- refusals that must never charge ---------------------------------
    if item["kind"] == "role" and item["key"] in (owned.get("roles") or []):
        await _lucky_reply(ctx, err(
            f"You already own the **{item['role_name']}** role — nothing was charged.",
            "💎 Already owned",
        ))
        return

    if item["kind"] == "role":
        if me is None or not getattr(me.guild_permissions, "manage_roles", False):
            await _lucky_reply(ctx, err(
                "I need **Manage Roles** to hand out that role — nothing was charged.",
                "❌ Missing permission",
            ))
            return
        existing = next(
            (r for r in guild.roles if (r.name or "").lower() == item["role_name"].lower()), None
        )
        if existing is not None and existing >= me.top_role:
            await _lucky_reply(ctx, err(
                f"**{item['role_name']}** sits above my role, so I can't assign it — nothing was charged.",
                "❌ Role too high",
            ))
            return
        if existing is not None and any(r.id == existing.id for r in getattr(ctx.author, "roles", [])):
            owned.setdefault("roles", []).append(item["key"])
            mark_dirty()
            await _lucky_reply(ctx, err(
                f"You already have the **{item['role_name']}** role — nothing was charged.",
                "💎 Already owned",
            ))
            return

    if item["kind"] == "flair":
        if me is None or not getattr(me.guild_permissions, "manage_nicknames", False):
            await _lucky_reply(ctx, err(
                "I need **Manage Nicknames** to add the flair — nothing was charged.",
                "❌ Missing permission",
            ))
            return
        if owned.get("flair"):
            await _lucky_reply(ctx, err(
                "Your nickname already has the ✨ flair — nothing was charged.", "💎 Already owned"
            ))
            return

    if balance < cost:
        await _lucky_reply(ctx, err(
            f"That costs 💎 **{cost}** and you have 💎 **{balance}** — nothing was charged. "
            f"You need **{cost - balance}** more.",
            "💎 Not enough diamonds",
        ))
        return

    # --- charge exactly once ---------------------------------------------
    rec["diamonds"] = balance - cost
    mark_dirty()

    def _refund(reason: str) -> None:
        rec["diamonds"] = int(rec["diamonds"]) + cost
        mark_dirty()
        print(f"Diamond shop refund ({cost}💎) for {uid}: {reason}")

    # --- deliver ----------------------------------------------------------
    if item["kind"] == "token":
        amount = int(item["amount"])
        _grant_spin_token(uid, gid, actor_id=0, amount=amount)
        await _lucky_reply(ctx, ok(
            f"Bought 🎟 **{amount}** spin token(s) for 💎 **{cost}**.\n"
            f"**Balance:** 💎 **{int(rec['diamonds']):,}**",
            "💎 Purchased",
        ))
        return

    if item["kind"] == "role":
        role = next(
            (r for r in guild.roles if (r.name or "").lower() == item["role_name"].lower()), None
        )
        if role is None:
            try:
                role = await guild.create_role(
                    name=item["role_name"], colour=discord.Colour(int(item["colour"])),
                    hoist=False, mentionable=False, reason=f"Diamond shop: {uid}",
                )
            except discord.Forbidden:
                _refund("missing Manage Roles while creating role")
                await _lucky_reply(ctx, err(
                    "Discord refused the role creation (missing **Manage Roles**) — "
                    f"💎 **{cost}** was refunded.",
                    "❌ Refunded",
                ))
                return
            except Exception as exc:  # noqa: BLE001
                _refund(f"role create failed: {exc!r}")
                await _lucky_reply(ctx, err(
                    f"Role creation failed — 💎 **{cost}** was refunded.", "❌ Refunded"
                ))
                return
        try:
            if not any(r.id == role.id for r in getattr(ctx.author, "roles", [])):
                await ctx.author.add_roles(role, reason=f"Diamond shop: {uid}")
        except Exception as exc:  # noqa: BLE001
            _refund(f"role assign failed: {exc!r}")
            await _lucky_reply(ctx, err(
                "Discord refused to assign that role (Manage Roles / role position) — "
                f"💎 **{cost}** was refunded.",
                "❌ Refunded",
            ))
            return
        owned.setdefault("roles", [])
        if item["key"] not in owned["roles"]:
            owned["roles"].append(item["key"])
        mark_dirty()
        await _lucky_reply(ctx, ok(
            f"You now have the {role.mention} role for 💎 **{cost}**.\n"
            f"**Balance:** 💎 **{int(rec['diamonds']):,}**",
            "💎 Purchased",
        ))
        return

    # flair
    member = ctx.author
    current = getattr(member, "nick", None) or getattr(member, "display_name", "") or member.name
    new_nick = current if current.startswith("✨") else f"✨{current}"
    new_nick = new_nick[:32]
    try:
        await member.edit(nick=new_nick, reason=f"Diamond shop flair: {uid}")
    except discord.Forbidden:
        _refund("missing Manage Nicknames while editing nickname")
        await _lucky_reply(ctx, err(
            "Discord refused the nickname change (missing **Manage Nicknames** or my role "
            f"is too low) — 💎 **{cost}** was refunded.",
            "❌ Refunded",
        ))
        return
    except Exception as exc:  # noqa: BLE001
        _refund(f"nickname edit failed: {exc!r}")
        await _lucky_reply(ctx, err(
            f"Nickname change failed — 💎 **{cost}** was refunded.", "❌ Refunded"
        ))
        return
    owned["flair"] = True
    mark_dirty()
    await _lucky_reply(ctx, ok(
        f"Your nickname is now **{new_nick}** for 💎 **{cost}**.\n"
        f"**Balance:** 💎 **{int(rec['diamonds']):,}**",
        "💎 Purchased",
    ))


# ---------------------------------------------------------------------------
# Top-level shortcuts
#
# Discord allows 100 top-level slash commands. These four thin wrappers reuse
# the exact group implementations — no logic is duplicated — and free their
# slots by demoting four rarely-slash-used commands to prefix-only above.
# ---------------------------------------------------------------------------

@bot.hybrid_command(name="spin", description="Spend one token and spin the wheel")
@commands.guild_only()
async def spin_top(ctx: commands.Context) -> None:
    """Shortcut for /passwheel spin (prefix: !spin)."""
    await spin_spin.callback(ctx)


@bot.hybrid_command(name="lucky", description="Spin for coins and diamonds (costs 100 coins)")
@commands.guild_only()
async def lucky_top(ctx: commands.Context) -> None:
    """Shortcut for /passwheel lucky (prefix: !lucky)."""
    await spin_lucky.callback(ctx)


@bot.hybrid_command(name="pass", description="Your lucky pass level, XP and next milestone")
@commands.guild_only()
async def pass_top(ctx: commands.Context) -> None:
    """Shortcut for /passwheel pass (prefix: !pass)."""
    await spin_pass.callback(ctx)


@bot.hybrid_command(name="dshop", description="Diamond shop: browse the catalogue or buy an item")
@commands.guild_only()
async def dshop_top(ctx: commands.Context, item: Optional[str] = None) -> None:
    """Shortcut for /passwheel shop and /passwheel buy (prefix: !dshop [item])."""
    if item:
        await spin_buy.callback(ctx, item)
    else:
        await spin_shop.callback(ctx)


# ===========================================================================
# HELP CATEGORIES  (also used by !help — keep names in sync with @bot.command)
# ===========================================================================

# Slash commands show the description to users, so strip the "Usage: !cmd ..."
# hint that only makes sense for the prefix version. The prefix help still
# shows it, because that reads from cmd.help rather than the app command.
for _cmd in bot.commands:
    _app = getattr(_cmd, "app_command", None)
    _desc = getattr(_app, "description", "") or ""
    if " Usage: !" in _desc:
        _app.description = _desc.split(" Usage: !")[0].strip()


CATEGORIES: dict[str, list[str]] = {
    "🔧 Core": ["help", "ping", "botinfo", "botstats", "uptime", "invite", "membercount", "permcheck", "datainfo", "echoslash"],
    "🛡 Moderation": [
        "ban", "unban", "kick", "softban", "timeout", "untimeout", "warn", "warnings",
        "clearwarnings", "purge", "slowmode", "lock", "unlock", "nuke",
        "addrole", "removerole", "nick", "say", "announce",
    ],
    "ℹ️ Info": ["userinfo", "serverinfo", "avatar", "servericon", "roles", "channelinfo", "snipe"],
    "🎡 Wheel": ["passwheel", "spin", "lucky", "pass", "dshop"],
    "🧰 Utility": [
        "afk", "remind", "poll", "math", "b64", "password", "randomnumber",
        "uuidgen", "lmgtfy", "timestamp",
    ],
    "🎉 Fun": [
        "8ball", "roll", "coinflip", "choose", "rps", "joke", "dadjoke", "quote",
        "fact", "compliment", "roast", "ship", "rate", "iq", "gayrate", "reverse",
        "mock", "emojify", "clap", "scream", "spoiler", "hug", "pat", "slap",
        "highfive", "slots", "trivia", "riddle", "fortune", "numberbetween",
        "bofh", "owo", "tableflip", "unflip", "lenny", "vibecheck",
    ],
    f"📩 {WATCH_HANDLE}": ["notify", "watched"],
    "🎁 Giveaways": ["gstart", "gend", "greroll", "gentries"],
    "🎫 Tickets": ["ticketpanel", "tlist", "tclaim", "tclose", "tadd", "tremove"],
    "🎲 Fun extras": [
        "fun pun", "fun pickup", "fun truth", "fun dare", "fun wyr", "fun neverhave",
        "fun haiku", "fun story", "fun bingo", "fun anagram", "fun caesar",
        "fun morse", "fun binary", "fun color", "fun countdown",
    ],
    "🪙 Economy": [
        "eco profile", "eco stats", "eco daily", "eco work", "eco balance",
        "eco gamble", "eco rob", "eco pay", "eco leaderboard", "eco weekly",
    ],
    "🎮 YouTuber game": ["yt", "guess", "collection", "dupes", "ytlb", "ytinfo",
                          "ytmissing", "ytstats", "ytgive", "yttrade",
                          "yttradeaccept", "yttradecancel", "ytspawn", "ytset",
                          "ytavatar", "ytemoji"],
    "👋 Welcome": ["autorole"],
    "📣 Announcements (prefix-only)": ["dailyping", "arrival"],
    "🛒 Market": [
        "wallet", "shop", "inv",
        "market shop", "market dailyshop", "market buy", "market sell",
        "market sellall", "market restock", "market auction", "market bid",
        "market inventory", "market use", "market gift", "market trade",
        "market tradeadd", "market tradecoins", "market tradeconfirm",
        "market tradecancel",
    ],
}


# --- Synergy applications: apply / apps / accept / decline -----------------
# Loaded last so it can extend CATEGORIES above. A failure here must never stop
# the bot from starting, so everything is wrapped.
try:
    from applications_ext import attach as _attach_applications

    _attach_applications(
        bot,
        prefix=PREFIX,
        owner_id=OWNER_ID,
        get_owner=get_owner,
        ok=ok,
        err=err,
        info=info,
        categories=CATEGORIES,
        grant_token=_grant_spin_token,
        staff_ids=SPIN_TOKEN_ADMINS,
    )
    print("✅ applications commands loaded (apply / apps / accept / decline)")
except Exception as _exc:  # noqa: BLE001
    print(f"⚠️ applications extension failed to load: {_exc}")


# ===========================================================================
# ENTRY POINT
# ===========================================================================

def main() -> None:
    if not TOKEN or TOKEN == "PASTE_YOUR_TOKEN_HERE":
        raise SystemExit(
            "\nNo token set.\n"
            "Either paste it into TOKEN at the top of bot.py, or run:\n"
            "  Windows:      set DISCORD_TOKEN=your_token\n"
            "  PowerShell:   $env:DISCORD_TOKEN=\"your_token\"\n"
            "  Linux/Mac:    export DISCORD_TOKEN=your_token\n"
        )

    def _on_term(signum, frame):
        # GitHub Actions / systemd send SIGTERM - flush before dying
        print(f"Signal {signum} received — saving data before exit...")
        save_data("shutdown")
        os._exit(0)

    for sig_name in ("SIGTERM", "SIGHUP"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_term)
            except Exception:
                pass

    try:
        bot.run(TOKEN, log_handler=None)
    finally:
        # Runs on Ctrl+C too
        save_data("shutdown")
        print(f"Saved to {os.path.abspath(DATA_FILE)}")


if __name__ == "__main__":
    main()
