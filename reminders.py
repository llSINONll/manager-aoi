import time
from typing import Optional
import dateparser
import discord
from discord import app_commands
from discord.ext import commands, tasks
import database as db
import asyncio


class Reminders(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.check_reminders.start()

    def cog_unload(self):
        self.check_reminders.cancel()

    @tasks.loop(seconds=15)
    async def check_reminders(self):
        due = await db.get_due_reminders(time.time())
        for rem_id, user_id, channel_id, message in due:
            try:
                if channel_id:
                    channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
                    await channel.send(f"⏰ <@{user_id}> **Reminder:** {message}")
                else:
                    user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
                    await user.send(f"⏰ **Reminder:** {message}")
            except Exception as e:
                print(f"Failed to deliver reminder {rem_id}: {e}")
            finally:
                await db.delete_reminder(rem_id)

    @check_reminders.before_loop
    async def before_check_reminders(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="remind", description="Set a reminder via DM or in a specific channel")
    @app_commands.describe(
        when="e.g. 'in 10m', 'tomorrow at 9am', '2026-12-05 18:30'",
        message="What to remind you about",
        channel="Optional: pick a channel or thread (leave blank for a DM)"
    )
    async def remind(
        self,
        interaction: discord.Interaction,
        when: str,
        message: str,
        channel: Optional[discord.TextChannel | discord.Thread] = None
    ):
        # Acknowledge immediately so Discord doesn't time out after 3 seconds
        await interaction.response.defer(ephemeral=True)

        parsed = await asyncio.to_thread(
            dateparser.parse,
            when,
            settings={
                "TIMEZONE": "Asia/Kolkata",
                "RETURN_AS_TIMEZONE_AWARE": True,
                "PREFER_DATES_FROM": "future",
            }
        )

        if not parsed:
            return await interaction.followup.send(
                "Couldn't understand that time. Try `in 15 minutes`, `tomorrow 8pm`, or `Dec 5 14:30`.",
                ephemeral=True
            )

        remind_ts = parsed.timestamp()
        if remind_ts <= time.time():
            return await interaction.followup.send(
                "That time is already in the past!",
                ephemeral=True
            )

        channel_id = channel.id if channel else None
        await db.add_reminder(interaction.user.id, channel_id, message, remind_ts)

        destination = channel.mention if channel else "your DMs"
        unix_ts = int(remind_ts)
        await interaction.followup.send(
            f"⏰ Reminder set for <t:{unix_ts}:f> (<t:{unix_ts}:R>) in {destination}:\n> {message}",
            ephemeral=True
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(Reminders(bot))