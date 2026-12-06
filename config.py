import discord
from discord import app_commands
from discord.ext import commands

# --- ROLE IDs ---
ORDER_MEMBER_ROLE_ID = 1426522598703104012
STAFF_ROLE_IDS = [
    1571121644502777947,  # Community Lead Role ID
    1576231857274617877,  # Staff Role ID
]

# --- CHANNEL IDs ---
MUSIC_CHANNEL_ID = 1579123368542732409 #music-cmd Channel ID
LOG_CHANNEL_ID = 1579122917168390236 #token-logs Channel ID

# --- SERVER & BOOSTER SETTINGS ---
GUILD_ID = 1426518621848600588 # Server ID
BOOSTER_REWARD_AMOUNT = 20
BOOSTER_INTERVAL_DAYS = 30

# --- CUSTOM EMOJI ---
TOKEN_EMOJI = "<:order_token:1579126134183034971>"  #order_token Emoji ID


# --- HELPER ---
def is_allowed_music_channel(channel: discord.abc.GuildChannel | None) -> bool:
    """Returns True if the channel is the designated music channel or any VC text chat."""
    if channel is None:
        return False
    if isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
        return True
    if MUSIC_CHANNEL_ID == 0:
        return True  # Failsafe until set the ID
    return channel.id == MUSIC_CHANNEL_ID


# --- REUSABLE PERMISSION CHECKS ---
def is_event_staff():
    """Allows Server Admins or users with any role in STAFF_ROLE_IDS."""
    async def predicate(interaction: discord.Interaction) -> bool:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        if interaction.user.guild_permissions.administrator:
            return True
        user_role_ids = {role.id for role in interaction.user.roles}
        return bool(user_role_ids.intersection(STAFF_ROLE_IDS))
    return app_commands.check(predicate)


def in_music_channel():
    """Restricts slash music commands to #music-cmd or any VC chat."""
    async def predicate(interaction: discord.Interaction) -> bool:
        return is_allowed_music_channel(interaction.channel)
    return app_commands.check(predicate)


def in_music_channel_prefix():
    """Restricts prefix music commands (like +p) to #music-cmd or any VC chat."""
    async def predicate(ctx: commands.Context) -> bool:
        return is_allowed_music_channel(ctx.channel)
    return commands.check(predicate)