import os
import io
import math
import time
import asyncio
from array import array

import discord
from aiohttp import web
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

import config
import database as db
from image_gen import jumble_word, create_scramble_banner


load_dotenv()

intents = discord.Intents.default()
intents.message_content = True
intents.members = True
bot = commands.Bot(command_prefix="+", intents=intents)

ENTRY_FEE = 10
IDLE_ACTIVITY = discord.CustomActivity(name="Dropping scramble cards!")
_database_initialized = False
_music_extension_loaded = False
_commands_synced = False
_giveaway_extension_loaded = False
_reminders_extension_loaded = False
_economy_extension_loaded = False
_web_server_started = False


async def start_health_server():
    app = web.Application()
    app.router.add_get("/", lambda request: web.Response(text="Manager Aoi is online!"))
    app.router.add_get("/health", lambda request: web.Response(text="OK"))

    runner = web.AppRunner(app)
    await runner.setup()

    port = int(os.getenv("PORT", "8080"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    print(f"[Web] Health server listening on 0.0.0.0:{port}")


async def restore_idle_status():
    await bot.change_presence(activity=IDLE_ACTIVITY)


async def set_diagnostic_activity(
    guild: discord.Guild,
    voice_channel: discord.abc.GuildChannel,
):
    location = f"{guild.name} / #{voice_channel.name}"
    title = "440Hz diagnostic tone"
    max_title = max(12, 120 - len(location) - 3)
    if len(title) > max_title:
        title = title[: max_title - 3] + "..."
    activity = discord.Activity(
        type=discord.ActivityType.listening,
        name=f"{title} | {location}",
    )
    await bot.change_presence(activity=activity)


class GuessModal(discord.ui.Modal, title="Submit Your Guess"):
    guess_input = discord.ui.TextInput(
        label="Type the unscrambled word:",
        placeholder="Enter correct spelling...",
        required=True,
        max_length=50,
    )

    def __init__(self, view):
        super().__init__()
        self.game_view = view

    async def on_submit(self, interaction: discord.Interaction):
        user_id = interaction.user.id
        user_guess = self.guess_input.value.strip().lower()

        if self.game_view.game_over:
            await interaction.response.send_message(
                "Someone already claimed this card or time expired!",
                ephemeral=True,
            )
            return

        if user_guess == self.game_view.target_word:
            self.game_view.game_over = True
            self.game_view.timeout_task.cancel()

            await interaction.response.send_message(
                "🎉 Correct! You won the card!",
                ephemeral=True,
            )

            for child in self.game_view.children:
                child.disabled = True

            embed = self.game_view.message.embeds[0]
            embed.color = discord.Color.green()
            embed.title = "🎉 Scramble Drop Claimed!"
            embed.description = (
                embed.description.split("**Ends:**")[0]
                + "**Ends:** 🛑 Claimed!"
            )
            await self.game_view.message.edit(embed=embed, view=self.game_view)
            await interaction.channel.send(
                f"🏆 **Winner!** {interaction.user.mention} correctly "
                f"unscrambled **{self.game_view.target_word.upper()}**!"
            )
        else:
            self.game_view.attempts[user_id] += 1
            remaining = 3 - self.game_view.attempts[user_id]
            if remaining > 0:
                await interaction.response.send_message(
                    f"❌ Incorrect! You have {remaining} attempt(s) remaining.",
                    ephemeral=True,
                )
            else:
                await interaction.response.send_message(
                    "❌ Incorrect! You used all 3 attempts.",
                    ephemeral=True,
                )


class DropView(discord.ui.View):
    def __init__(self, target_word: str, timeout: int = 20):
        super().__init__(timeout=None)
        self.target_word = target_word.lower()
        self.attempts = {}
        self.paid_users = set()
        self.game_over = False

        self.timeout = timeout
        self.loop = asyncio.get_running_loop()
        self.timeout_task = None

    def start_timer(self):
        self.timeout_task = self.loop.create_task(
            self.strict_timer(self.timeout)
        )

    async def strict_timer(self, delay: int):
        await asyncio.sleep(delay)
        if not self.game_over:
            self.game_over = True
            for child in self.children:
                child.disabled = True

            if hasattr(self, "message"):
                embed = self.message.embeds[0]
                embed.color = discord.Color.red()
                embed.title = "⌛ Time's Up!"
                embed.description = (
                    embed.description.split("**Ends:**")[0]
                    + "**Ends:** ⌛ Expired!"
                )
                await self.message.edit(
                    content=(
                        f"Nobody guessed it! The word was "
                        f"**{self.target_word.upper()}**."
                    ),
                    embed=embed,
                    view=self,
                )

    @discord.ui.button(
        label="Guess Word (10 Tokens)",
        style=discord.ButtonStyle.primary,
        emoji="🎲",
    )
    async def guess_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        user_id = interaction.user.id

        if self.game_over:
            await interaction.response.send_message(
                "This drop has concluded!",
                ephemeral=True,
            )
            return

        self.attempts.setdefault(user_id, 0)
        if self.attempts[user_id] >= 3:
            await interaction.response.send_message(
                "You have exhausted all 3 attempts!",
                ephemeral=True,
            )
            return

        if user_id not in self.paid_users:
            balance = await db.get_tokens(user_id)
            if balance is None:
                await interaction.response.send_message(
                    "You aren't registered yet! Run `/register` first to participate.",
                    ephemeral=True,
                )
                return

            if balance < ENTRY_FEE:
                await interaction.response.send_message(
                    f"You need at least **{ENTRY_FEE}** {config.TOKEN_EMOJI} to enter!",
                    ephemeral=True,
                )
                return

            await db.add_tokens(user_id, -ENTRY_FEE)
            self.paid_users.add(user_id)

        await interaction.response.send_modal(GuessModal(self))


@bot.tree.command(
    name="scrambledrop",
    description="[Staff] Host a card drop with an unscramble puzzle",
)
@config.is_event_staff()
@app_commands.describe(
    word="The answer word to scramble",
    card_image="Upload image of the card reward",
)
async def scramble_drop(
    interaction: discord.Interaction,
    word: str,
    card_image: discord.Attachment,
):
    await interaction.response.defer()

    scrambled = jumble_word(word)
    card_bytes = await card_image.read()
    banner_buffer = create_scramble_banner(card_bytes, scrambled)

    file = discord.File(banner_buffer, filename="drop.png")

    # Temporary timestamp; updated once the message is sent.
    end_time = int(time.time()) + 20

    embed = discord.Embed(
        title="⚡ Scramble Drop Event!",
        description=(
            f"**Host:** {interaction.user.mention}\n"
            f"**Entry Fee:** {ENTRY_FEE} {config.TOKEN_EMOJI}\n"
            f"**Rule:** You get **3 attempts** within 20 seconds.\n"
            f"**Ends:** <t:{end_time}:R>"
        ),
        color=0x101820,
    )
    embed.set_image(url="attachment://drop.png")

    view = DropView(target_word=word, timeout=20)

    message = await interaction.followup.send(
        file=file,
        embed=embed,
        view=view,
    )

    view.message = message
    view.start_timer()

    end_time = int(time.time()) + 20
    embed.description = (
        embed.description.split("**Ends:**")[0]
        + f"**Ends:** <t:{end_time}:R>"
    )

    await message.edit(embed=embed, view=view)


@scramble_drop.error
async def scramble_drop_error(
    interaction: discord.Interaction,
    error: app_commands.AppCommandError,
):
    if isinstance(error, app_commands.CheckFailure):
        await interaction.response.send_message(
            "❌ Only Admins, Community Leads, or Minigame Organizers can host Scramble Drops.",
            ephemeral=True,
        )
    else:
        raise error


@bot.tree.command(
    name="playtest",
    description="Test raw Discord voice audio",
)
async def playtest(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message(
            "Use this command inside a server.",
            ephemeral=True,
        )
        return

    if not interaction.user.voice or not interaction.user.voice.channel:
        await interaction.response.send_message(
            "Join a voice channel first!",
            ephemeral=True,
        )
        return

    await interaction.response.defer()

    guild = interaction.guild
    channel = interaction.user.voice.channel
    voice_client = guild.voice_client

    try:
        if voice_client is None:
            voice_client = await channel.connect(timeout=30)
        elif voice_client.channel != channel:
            await voice_client.move_to(channel)

        if voice_client.is_playing() or voice_client.is_paused():
            voice_client.stop()

        sample_rate = 48000
        duration = 5
        samples = array("h")

        for index in range(sample_rate * duration):
            sample = int(
                10000 * math.sin(2 * math.pi * 440 * index / sample_rate)
            )
            samples.append(sample)
            samples.append(sample)

        pcm_stream = io.BytesIO(samples.tobytes())
        loop = asyncio.get_running_loop()

        def after_playing(error):
            if error:
                print("[RAW AUDIO ERROR]", repr(error))
            else:
                print("[RAW AUDIO] Finished successfully!")
            asyncio.run_coroutine_threadsafe(restore_idle_status(), loop)

        voice_client.play(discord.PCMAudio(pcm_stream), after=after_playing)
        await set_diagnostic_activity(guild, channel)

        await interaction.edit_original_response(
            content=(
                "🔊 Playing a 440Hz diagnostic tone for 5 seconds!\n"
                f"**Server:** {guild.name}\n"
                f"**Voice channel:** #{channel.name}"
            )
        )

    except Exception as error:
        print("[VOICE TEST ERROR]", repr(error))
        await restore_idle_status()
        await interaction.edit_original_response(
            content=f"❌ {type(error).__name__}: {error}"
        )


@bot.event
async def on_ready():
    global _database_initialized
    global _music_extension_loaded
    global _giveaway_extension_loaded
    global _reminders_extension_loaded
    global _economy_extension_loaded
    global _commands_synced
    global _web_server_started

    if not _web_server_started:
        await start_health_server()
        _web_server_started = True

    if not _database_initialized:
        await db.init_db()
        _database_initialized = True

    if not _music_extension_loaded:
        await bot.load_extension("music")
        _music_extension_loaded = True

    if not _giveaway_extension_loaded:
        await bot.load_extension("giveaway")
        _giveaway_extension_loaded = True

    if not _reminders_extension_loaded:
        await bot.load_extension("reminders")
        _reminders_extension_loaded = True

    if not _economy_extension_loaded:
        await bot.load_extension("economy")
        _economy_extension_loaded = True

    if not _commands_synced:
        await bot.tree.sync()
        _commands_synced = True

    # Don't reset a currently playing track's activity on a gateway reconnect.
    if not any(
        getattr(cog, "music", None)
        and any(track is not None for track in cog.music.current.values())
        for cog in bot.cogs.values()
    ):
        await restore_idle_status()

    print(f"Logged in as {bot.user}")


if __name__ == "__main__":
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise RuntimeError("DISCORD_TOKEN is missing from your .env file.")
    bot.run(token)