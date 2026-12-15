from __future__ import annotations

import asyncio
import random
import re
import time

import discord
from discord import app_commands
from discord.ext import commands

import config
import database as db


EMBED_COLOR = 0x101820
GIVEAWAY_BUTTON_ID = "manager_aoi:giveaway_enter"
MAX_DURATION = 30 * 24 * 60 * 60


def parse_duration(value: str) -> int | None:
    """
    Supports:
    30m = 30 minutes
    2h  = 2 hours
    1d  = 1 day
    1w  = 1 week
    """
    match = re.fullmatch(r"\s*(\d+)\s*([mhdw])\s*", value.lower())
    if not match:
        return None

    amount = int(match.group(1))
    unit = match.group(2)

    multipliers = {
        "m": 60,
        "h": 60 * 60,
        "d": 24 * 60 * 60,
        "w": 7 * 24 * 60 * 60,
    }

    seconds = amount * multipliers[unit]
    if seconds <= 0 or seconds > MAX_DURATION:
        return None

    return seconds


class GiveawayView(discord.ui.View):
    def __init__(self, cog: "GiveawayCog", disabled: bool = False):
        super().__init__(timeout=None)
        self.cog = cog

        button = discord.ui.Button(
            label="Enter Giveaway",
            emoji="🎉",
            style=discord.ButtonStyle.success,
            custom_id=GIVEAWAY_BUTTON_ID,
            disabled=disabled,
        )
        button.callback = self.enter_callback
        self.add_item(button)

    async def enter_callback(self, interaction: discord.Interaction):
        await self.cog.enter_giveaway(interaction)


class GiveawayCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.giveaway_tasks: dict[int, asyncio.Task] = {}
        self.finish_locks: dict[int, asyncio.Lock] = {}
        self.random = random.SystemRandom()

    
    async def cog_load(self):
        self.bot.add_view(GiveawayView(self))

        pool = await db.get_pool()

        # Create the additional giveaway options table
        async with pool.acquire() as conn:
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS giveaway_options (
                    giveaway_id INTEGER PRIMARY KEY
                        REFERENCES giveaways(giveaway_id) ON DELETE CASCADE,
                    required_role_ids BIGINT[] NOT NULL DEFAULT ARRAY[]::BIGINT[],
                    host_message TEXT,
                    requirements TEXT
                )
            """)

            # Migrate existing single-role giveaways
            await conn.execute("""
                INSERT INTO giveaway_options (giveaway_id, required_role_ids)
                SELECT giveaway_id, ARRAY[required_role_id]::BIGINT[]
                FROM giveaways
                WHERE required_role_id IS NOT NULL
                ON CONFLICT (giveaway_id) DO UPDATE
                SET required_role_ids = EXCLUDED.required_role_ids
                WHERE COALESCE(cardinality(giveaway_options.required_role_ids), 0) = 0;
            """)

        giveaways = await pool.fetch("""
            SELECT giveaway_id, channel_id, message_id, end_time
            FROM giveaways
            WHERE ended = 0
        """)

        for row in giveaways:
            giveaway_id = row["giveaway_id"]
            channel_id = row["channel_id"]
            message_id = row["message_id"]
            end_time = row["end_time"]

            if message_id:
                channel = self.bot.get_channel(channel_id)
                if channel is None:
                    try:
                        channel = await self.bot.fetch_channel(channel_id)
                    except discord.HTTPException:
                        channel = None

                if channel is not None:
                    try:
                        message = await channel.fetch_message(message_id)
                        await message.edit(view=GiveawayView(self))
                    except discord.HTTPException:
                        pass

            self.schedule_giveaway(giveaway_id, end_time)


    async def cog_unload(self):
        for task in self.giveaway_tasks.values():
            task.cancel()
        self.giveaway_tasks.clear()

    # ==========================================
    # DATABASE HELPERS
    # ==========================================

    
    async def get_giveaway(self, giveaway_id: int):
        pool = await db.get_pool()
        row = await pool.fetchrow("""
            SELECT
                g.giveaway_id, g.guild_id, g.channel_id, g.message_id,
                g.host_id, g.prize, g.description, g.image_url,
                g.winners_count, g.end_time, g.ended,
                g.created_at, g.ended_at, g.required_role_id,
                CASE
                    WHEN COALESCE(cardinality(go.required_role_ids), 0) > 0
                        THEN go.required_role_ids
                    WHEN g.required_role_id IS NOT NULL
                        THEN ARRAY[g.required_role_id]::BIGINT[]
                    ELSE ARRAY[]::BIGINT[]
                END AS required_role_ids,
                go.host_message,
                go.requirements
            FROM giveaways g
            LEFT JOIN giveaway_options go
                ON go.giveaway_id = g.giveaway_id
            WHERE g.giveaway_id = $1
        """, giveaway_id)

        return tuple(row) if row else None


    async def get_entry_count(self, giveaway_id: int) -> int:
        pool = await db.get_pool()
        count = await pool.fetchval("""
            SELECT COUNT(*)
            FROM giveaway_entries
            WHERE giveaway_id = $1
        """, giveaway_id)
        return count or 0

    
    def build_embed(self, giveaway, entry_count: int, ended: bool = False):
        (
            giveaway_id,
            guild_id,
            channel_id,
            message_id,
            host_id,
            prize,
            description,
            image_url,
            winners_count,
            end_time,
            is_ended,
            created_at,
            ended_at,
            required_role_id,
            required_role_ids,
            host_message,
            requirements,
        ) = giveaway

        embed = discord.Embed(
            title="🎉 GIVEAWAY!",
            description=(
                f"**{prize}**\n\n"
                f"{description or 'Good luck to everyone!'}\n\n"
                f"**🎁 Hosted by:** <@{host_id}>\n"
                f"**🏆 Winners:** {winners_count}\n"
                f"**👥 Entries:** {entry_count}\n"
                f"**🆔 Giveaway ID:** `{giveaway_id}`\n\n"
                + (
                    "**Status:** 🔴 Ended"
                    if ended
                    else f"**⏰ Ends:** <t:{int(end_time)}:R>"
                )
            ),
            color=0xE74C3C if ended else EMBED_COLOR,
        )

        role_mentions = (
            ", ".join(f"<@&{role_id}>" for role_id in required_role_ids)
            if required_role_ids else "Everyone"
        )

        embed.add_field(
            name="🔐 Required Roles (ANY ONE)",
            value=role_mentions,
            inline=False,
        )

        if host_message:
            embed.add_field(
                name="💬 Message by Host",
                value=host_message,
                inline=False,
            )

        if requirements:
            embed.add_field(
                name="📋 Requirements",
                value=requirements,
                inline=False,
            )

        if image_url:
            embed.set_image(url=image_url)

        embed.set_footer(text="Manager Aoi • Giveaway System")
        return embed


    async def refresh_giveaway_message(self, giveaway, ended: bool = False):
        message_id = giveaway[3]
        channel_id = giveaway[2]
        if not message_id:
            return

        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except discord.HTTPException:
                return

        try:
            message = await channel.fetch_message(message_id)
            entry_count = await self.get_entry_count(giveaway[0])
            embed = self.build_embed(giveaway, entry_count, ended=ended)
            await message.edit(embed=embed, view=GiveawayView(self, disabled=ended))
        except discord.HTTPException:
            pass

    # ==========================================
    # GIVEAWAY TIMER
    # ==========================================

    def schedule_giveaway(self, giveaway_id: int, end_time: float):
        existing = self.giveaway_tasks.get(giveaway_id)
        if existing and not existing.done():
            existing.cancel()

        self.giveaway_tasks[giveaway_id] = asyncio.create_task(
            self.giveaway_timer(giveaway_id, end_time)
        )

    async def giveaway_timer(self, giveaway_id: int, end_time: float):
        try:
            remaining = max(0, end_time - time.time())
            await asyncio.sleep(remaining)
            await self.finish_giveaway(giveaway_id)
        except asyncio.CancelledError:
            pass
        finally:
            current_task = asyncio.current_task()
            if self.giveaway_tasks.get(giveaway_id) is current_task:
                self.giveaway_tasks.pop(giveaway_id, None)

    # ==========================================
    # ENTER GIVEAWAY
    # ==========================================

    
    async def enter_giveaway(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message(
                "Giveaways can only be entered inside a server.",
                ephemeral=True,
            )
            return

        pool = await db.get_pool()
        row = await pool.fetchrow("""
            SELECT
                g.giveaway_id,
                g.end_time,
                g.ended,
                CASE
                    WHEN COALESCE(cardinality(go.required_role_ids), 0) > 0
                        THEN go.required_role_ids
                    WHEN g.required_role_id IS NOT NULL
                        THEN ARRAY[g.required_role_id]::BIGINT[]
                    ELSE ARRAY[]::BIGINT[]
                END AS required_role_ids
            FROM giveaways g
            LEFT JOIN giveaway_options go
                ON go.giveaway_id = g.giveaway_id
            WHERE g.message_id = $1 AND g.guild_id = $2
        """, interaction.message.id, interaction.guild.id)

        if row is None:
            await interaction.response.send_message(
                "This giveaway could not be found.",
                ephemeral=True,
            )
            return

        giveaway_id = row["giveaway_id"]
        end_time = row["end_time"]
        ended = row["ended"]
        required_role_ids = row["required_role_ids"] or []

        if ended or end_time <= time.time():
            await interaction.response.send_message(
                "This giveaway has already ended!",
                ephemeral=True,
            )
            return

        
        if required_role_ids:
            member = interaction.user

            if not isinstance(member, discord.Member):
                await interaction.response.send_message(
                    "I couldn't verify your server roles. Please try again.",
                    ephemeral=True,
                )
                return

            # Ignore roles that have been deleted from the server.
            active_required_role_ids = [
                role_id
                for role_id in required_role_ids
                if interaction.guild.get_role(role_id) is not None
            ]

            if not active_required_role_ids:
                await interaction.response.send_message(
                    "The required roles for this giveaway no longer exist. Please contact the staff team.",
                    ephemeral=True,
                )
                return

            # Member needs ANY ONE of the remaining required roles.
            member_role_ids = {role.id for role in member.roles}
            matching_role_ids = member_role_ids.intersection(
                active_required_role_ids
            )

            if not matching_role_ids:
                role_mentions = ", ".join(
                    f"<@&{role_id}>"
                    for role_id in active_required_role_ids
                )

                await interaction.response.send_message(
                    f"You need at least one of these roles to enter: {role_mentions}",
                    ephemeral=True,
                )
                return


        status = await pool.execute("""
            INSERT INTO giveaway_entries (giveaway_id, user_id, entered_at)
            VALUES ($1, $2, $3)
            ON CONFLICT (giveaway_id, user_id) DO NOTHING
        """, giveaway_id, interaction.user.id, time.time())

        if status != "INSERT 0 1":
            await interaction.response.send_message(
                "You've already entered this giveaway! 🎉",
                ephemeral=True,
            )
            return

        updated_giveaway = await self.get_giveaway(giveaway_id)
        entry_count = await self.get_entry_count(giveaway_id)
        embed = self.build_embed(updated_giveaway, entry_count)

        await interaction.response.edit_message(
            embed=embed,
            view=GiveawayView(self),
        )

        try:
            await interaction.followup.send(
                "You're in! Good luck! 🎉",
                ephemeral=True,
            )
        except discord.HTTPException:
            pass


    # ==========================================
    # FINISH / REROLL
    # ==========================================

    async def finish_giveaway(self, giveaway_id: int, reroll: bool = False):
        lock = self.finish_locks.setdefault(giveaway_id, asyncio.Lock())
        async with lock:
            return await self._finish_giveaway_locked(giveaway_id, reroll)

    async def _finish_giveaway_locked(self, giveaway_id: int, reroll: bool = False):
        giveaway = await self.get_giveaway(giveaway_id)
        if giveaway is None:
            return False, "Giveaway not found."

        if giveaway[10] and not reroll:
            return False, "This giveaway has already ended."

        if not giveaway[10] and reroll:
            return False, "This giveaway is still active."

        pool = await db.get_pool()
        async with pool.acquire() as conn:
            if reroll:
                winner_rows = await conn.fetch("""
                    SELECT user_id
                    FROM giveaway_winners
                    WHERE giveaway_id = $1
                """, giveaway_id)
                previous_winners = {r["user_id"] for r in winner_rows}

                max_round = await conn.fetchval("""
                    SELECT COALESCE(MAX(round_number), 0)
                    FROM giveaway_winners
                    WHERE giveaway_id = $1
                """, giveaway_id)
                round_number = (max_round or 0) + 1
            else:
                previous_winners = set()
                round_number = 1

            entry_rows = await conn.fetch("""
                SELECT user_id
                FROM giveaway_entries
                WHERE giveaway_id = $1
            """, giveaway_id)
            participants = [
                r["user_id"] for r in entry_rows
                if r["user_id"] not in previous_winners
            ]

            winners = self.random.sample(
                participants,
                min(giveaway[8], len(participants)),
            )

            if not reroll:
                await conn.execute("""
                    UPDATE giveaways
                    SET ended = 1, ended_at = $1
                    WHERE giveaway_id = $2
                """, time.time(), giveaway_id)

            for winner_id in winners:
                await conn.execute("""
                    INSERT INTO giveaway_winners
                    (giveaway_id, user_id, round_number, selected_at)
                    VALUES ($1, $2, $3, $4)
                """, giveaway_id, winner_id, round_number, time.time())

        updated_giveaway = await self.get_giveaway(giveaway_id)
        if not reroll:
            await self.refresh_giveaway_message(updated_giveaway, ended=True)

        channel = self.bot.get_channel(giveaway[2])
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(giveaway[2])
            except discord.HTTPException:
                channel = None

        if channel is not None:
            host_id = giveaway[4]
            if winners:
                mentions = ", ".join(f"<@{winner_id}>" for winner_id in winners)
                if reroll:
                    announcement = (
                        f"🔄 **Giveaway #{giveaway_id} Reroll!**\n"
                        f"Hosted by: <@{host_id}>\n"
                        f"New winner(s): {mentions}\n"
                        f"Congratulations! 🎉"
                    )
                else:
                    announcement = (
                        f"🎉 **GIVEAWAY #{giveaway_id} ENDED!**\n"
                        f"Prize: **{giveaway[5]}**\n"
                        f"Hosted by: <@{host_id}>\n"
                        f"Winner(s): {mentions}\n"
                        f"Congratulations! 🏆"
                    )
            else:
                announcement = (
                    f"😔 Giveaway **#{giveaway_id}** had no eligible participants."
                    if not reroll
                    else f"😔 No new eligible winners remain for giveaway **#{giveaway_id}**."
                )

            try:
                await channel.send(announcement)
            except discord.HTTPException:
                pass

        return True, winners

    # ==========================================
    # CREATE GIVEAWAY
    # ==========================================

    
    @app_commands.command(name="giveaway", description="[Staff] Create a new giveaway!")
    @app_commands.guild_only()
    @config.is_event_staff()
    @app_commands.describe(
        prize="What are you giving away?",
        duration="Duration, for example 30m, 2h, 1d or 1w",
        winners="Number of winners",
        host="Optional member hosting/sponsoring the giveaway",
        description="Optional giveaway description",
        image="Optional giveaway image",
        required_role_1="First eligible role",
        required_role_2="Second eligible role",
        required_role_3="Third eligible role",
        required_role_4="Fourth eligible role",
        required_role_5="Fifth eligible role",
        host_message="Optional message from the host",
        requirements="Additional entry requirements",
    )
    async def giveaway(
        self,
        interaction: discord.Interaction,
        prize: str,
        duration: str,
        winners: app_commands.Range[int, 1, 20] = 1,
        host: discord.Member | None = None,
        description: str = "",
        image: discord.Attachment | None = None,
        required_role_1: discord.Role | None = None,
        required_role_2: discord.Role | None = None,
        required_role_3: discord.Role | None = None,
        required_role_4: discord.Role | None = None,
        required_role_5: discord.Role | None = None,
        host_message: str = "",
        requirements: str = "",
    ):
        seconds = parse_duration(duration)
        if seconds is None:
            await interaction.response.send_message(
                "Invalid duration!\nUse formats like `30m`, `2h`, `1d`, or `1w`.\nMaximum duration is 30 days.",
                ephemeral=True,
            )
            return

        if len(prize) > 200:
            await interaction.response.send_message(
                "Prize name must be 200 characters or fewer.",
                ephemeral=True,
            )
            return

        if len(description) > 1000:
            await interaction.response.send_message(
                "Description must be 1000 characters or fewer.",
                ephemeral=True,
            )
            return

        if len(host_message) > 1000:
            await interaction.response.send_message(
                "Host message must be 1000 characters or fewer.",
                ephemeral=True,
            )
            return

        if len(requirements) > 1000:
            await interaction.response.send_message(
                "Requirements must be 1000 characters or fewer.",
                ephemeral=True,
            )
            return

        if image is not None:
            if not image.content_type or not image.content_type.startswith("image/"):
                await interaction.response.send_message(
                    "Please upload a valid image file.",
                    ephemeral=True,
                )
                return

        await interaction.response.defer(ephemeral=True)

        actual_host = host or interaction.user
        end_time = time.time() + seconds
        image_url = image.url if image else None

        required_roles = [
            role for role in (
                required_role_1,
                required_role_2,
                required_role_3,
                required_role_4,
                required_role_5,
            )
            if role is not None
        ]

        required_role_ids = list(dict.fromkeys(role.id for role in required_roles))
        legacy_role_id = required_role_ids[0] if required_role_ids else None

        pool = await db.get_pool()

        async with pool.acquire() as conn:
            async with conn.transaction():
                giveaway_id = await conn.fetchval("""
                    INSERT INTO giveaways (
                        guild_id,
                        channel_id,
                        host_id,
                        creator_id,
                        prize,
                        description,
                        image_url,
                        winners_count,
                        end_time,
                        ended,
                        created_at,
                        required_role_id
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, 0, $10, $11)
                    RETURNING giveaway_id
                """,
                    interaction.guild_id,
                    interaction.channel_id,
                    actual_host.id,
                    interaction.user.id,
                    prize,
                    description,
                    image_url,
                    winners,
                    end_time,
                    time.time(),
                    legacy_role_id,
                )

                await conn.execute("""
                    INSERT INTO giveaway_options (
                        giveaway_id,
                        required_role_ids,
                        host_message,
                        requirements
                    )
                    VALUES ($1, $2::BIGINT[], $3, $4)
                """,
                    giveaway_id,
                    required_role_ids,
                    host_message or None,
                    requirements or None,
                )

        giveaway = await self.get_giveaway(giveaway_id)
        embed = self.build_embed(giveaway, 0)

        try:
            message = await interaction.channel.send(
                embed=embed,
                view=GiveawayView(self),
            )

            await pool.execute("""
                UPDATE giveaways
                SET message_id = $1
                WHERE giveaway_id = $2
            """, message.id, giveaway_id)

        except discord.HTTPException:
            await pool.execute("""
                DELETE FROM giveaways
                WHERE giveaway_id = $1
            """, giveaway_id)

            await interaction.followup.send(
                "I couldn't publish the giveaway. Check my channel permissions.",
                ephemeral=True,
            )
            return

        self.schedule_giveaway(giveaway_id, end_time)

        await interaction.followup.send(
            f"Your giveaway has been created successfully! 🎉\n"
            f"Giveaway ID: `{giveaway_id}` • Hosted by: {actual_host.mention}",
            ephemeral=True,
        )


    # ==========================================
    # END GIVEAWAY
    # ==========================================

    @app_commands.command(name="endgiveaway", description="[Staff] End a giveaway early.")
    @app_commands.guild_only()
    @config.is_event_staff()
    async def endgiveaway(self, interaction: discord.Interaction, giveaway_id: int):
        giveaway = await self.get_giveaway(giveaway_id)
        if giveaway is None or giveaway[1] != interaction.guild_id:
            await interaction.response.send_message(
                "Giveaway not found in this server.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)

        task = self.giveaway_tasks.get(giveaway_id)
        if task and not task.done():
            task.cancel()

        success, result = await self.finish_giveaway(giveaway_id)
        if success:
            await interaction.followup.send(
                f"Giveaway `{giveaway_id}` has been ended!",
                ephemeral=True,
            )
        else:
            await interaction.followup.send(result, ephemeral=True)

    # ==========================================
    # REROLL
    # ==========================================

    @app_commands.command(name="reroll", description="[Staff] Choose new winners for an ended giveaway.")
    @app_commands.guild_only()
    @config.is_event_staff()
    async def reroll(self, interaction: discord.Interaction, giveaway_id: int):
        giveaway = await self.get_giveaway(giveaway_id)
        if giveaway is None or giveaway[1] != interaction.guild_id:
            await interaction.response.send_message(
                "Giveaway not found in this server.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)

        success, result = await self.finish_giveaway(giveaway_id, reroll=True)
        if success:
            if result:
                await interaction.followup.send(
                    f"Reroll completed for giveaway `{giveaway_id}`! 🎉",
                    ephemeral=True,
                )
            else:
                await interaction.followup.send(
                    "There are no new eligible participants to select.",
                    ephemeral=True,
                )
        else:
            await interaction.followup.send(result, ephemeral=True)

    # ==========================================
    # GIVEAWAY INFORMATION
    # ==========================================

    @app_commands.command(name="giveawayinfo", description="View information about a giveaway.")
    @app_commands.guild_only()
    async def giveawayinfo(self, interaction: discord.Interaction, giveaway_id: int):
        giveaway = await self.get_giveaway(giveaway_id)
        if giveaway is None or giveaway[1] != interaction.guild_id:
            await interaction.response.send_message(
                "Giveaway not found in this server.",
                ephemeral=True,
            )
            return

        entry_count = await self.get_entry_count(giveaway_id)
        embed = self.build_embed(giveaway, entry_count, ended=bool(giveaway[10]))

        pool = await db.get_pool()
        winner_rows = await pool.fetch("""
            SELECT user_id, round_number
            FROM giveaway_winners
            WHERE giveaway_id = $1
            ORDER BY round_number, selected_at
        """, giveaway_id)

        if winner_rows:
            winner_text = "\n".join(
                f"Round {r['round_number']}: <@{r['user_id']}>"
                for r in winner_rows
            )
            embed.add_field(
                name="🏆 Winner History",
                value=winner_text[:1024],
                inline=False,
            )

        await interaction.response.send_message(embed=embed, ephemeral=True)

    async def cog_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ):
        if isinstance(error, app_commands.CheckFailure):
            await interaction.response.send_message(
                "❌ Only Admins, Community Leads, or Minigame Organizers can manage giveaways.",
                ephemeral=True,
            )
        else:
            raise error


async def setup(bot: commands.Bot):
    await bot.add_cog(GiveawayCog(bot))