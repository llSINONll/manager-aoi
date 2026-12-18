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
    def __init__(
        self,
        cog: "GiveawayCog",
        entry_count: int = 0,
        disabled: bool = False,
    ):
        super().__init__(timeout=None)
        self.cog = cog

        button = discord.ui.Button(
            label=f"Enter Giveaway ({entry_count})",
            emoji="🎉",
            style=discord.ButtonStyle.success,
            custom_id=GIVEAWAY_BUTTON_ID,
            disabled=disabled,
        )
        button.callback = self.enter_callback
        self.add_item(button)

    
    async def enter_callback(self, interaction: discord.Interaction):
        await self.cog.enter_giveaway(interaction)

    @discord.ui.button(
        label="Participants",
        emoji="👥",
        style=discord.ButtonStyle.secondary,
        custom_id="manager_aoi:giveaway_participants",
    )
    async def participants_callback(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        await self.cog.show_participants(interaction)




class ParticipantsView(discord.ui.View):
    PAGE_SIZE = 10

    def __init__(
        self,
        cog: "GiveawayCog",
        giveaway_id: int,
        participants: list[int],
        winners_count: int,
        viewer_id: int,
        is_admin: bool,
    ):
        super().__init__(timeout=180)

        self.cog = cog
        self.giveaway_id = giveaway_id
        self.participants = participants
        self.winners_count = winners_count
        self.viewer_id = viewer_id
        self.is_admin = is_admin
        self.page = 0

        self.previous_page.disabled = True
        self.next_page.disabled = len(participants) <= self.PAGE_SIZE

        if self.is_admin and self.participants:
            remove_button = discord.ui.Button(
                label="Remove Participant",
                emoji="🗑️",
                style=discord.ButtonStyle.danger,
            )
            remove_button.callback = self.remove_participant_callback
            self.add_item(remove_button)

    def build_embed(self):
        total = len(self.participants)
        start = self.page * self.PAGE_SIZE
        page_participants = self.participants[
            start:start + self.PAGE_SIZE
        ]

        if page_participants:
            participant_text = "\n".join(
                f"**{start + i + 1}.** <@{user_id}>"
                for i, user_id in enumerate(page_participants)
            )
        else:
            participant_text = "No participants yet!"

        has_entered = self.viewer_id in self.participants

        if total > 0 and has_entered:
            winning_chance = (
                min(self.winners_count, total) / total
            ) * 100
        else:
            winning_chance = 0

        embed = discord.Embed(
            title=f"👥 Giveaway Participants ({total})",
            description=participant_text,
            color=EMBED_COLOR,
        )

        embed.add_field(
            name="👥 Total Participants",
            value=str(total),
            inline=True,
        )

        embed.add_field(
            name="🎟️ Your Entries",
            value="1" if has_entered else "0",
            inline=True,
        )

        embed.add_field(
            name="🍀 Your Winning Chance",
            value=f"{winning_chance:.2f}%",
            inline=True,
        )

        total_pages = max(
            1,
            (total + self.PAGE_SIZE - 1) // self.PAGE_SIZE,
        )

        embed.set_footer(
            text=f"Page {self.page + 1}/{total_pages} • Giveaway #{self.giveaway_id}"
        )

        return embed

    async def refresh(self, interaction: discord.Interaction):
        pool = await db.get_pool()

        rows = await pool.fetch("""
            SELECT user_id
            FROM giveaway_entries
            WHERE giveaway_id = $1
            ORDER BY entered_at ASC
        """, self.giveaway_id)

        self.participants = [row["user_id"] for row in rows]

        total_pages = max(
            1,
            (len(self.participants) + self.PAGE_SIZE - 1)
            // self.PAGE_SIZE,
        )

        self.page = min(self.page, total_pages - 1)

        self.previous_page.disabled = self.page == 0
        self.next_page.disabled = self.page >= total_pages - 1

        await interaction.response.edit_message(
            embed=self.build_embed(),
            view=self,
        )

    @discord.ui.button(
        label="Previous",
        emoji="◀️",
        style=discord.ButtonStyle.secondary,
    )
    async def previous_page(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        self.page -= 1
        await self.refresh(interaction)

    @discord.ui.button(
        label="Next",
        emoji="▶️",
        style=discord.ButtonStyle.secondary,
    )
    async def next_page(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        self.page += 1
        await self.refresh(interaction)
    
    async def remove_participant_callback(
        self,
        interaction: discord.Interaction,
    ):
        if (
            interaction.guild is None
            or not interaction.user.guild_permissions.administrator
        ):
            await interaction.response.send_message(
                "You don't have permission to remove participants.",
                ephemeral=True,
            )
            return

        giveaway = await self.cog.get_giveaway(self.giveaway_id)

        if giveaway is None:
            await interaction.response.send_message(
                "This giveaway could not be found.",
                ephemeral=True,
            )
            return

        if giveaway[10]:
            await interaction.response.send_message(
                "Participants cannot be removed from an ended giveaway.",
                ephemeral=True,
            )
            return

        if not self.participants:
            await interaction.response.send_message(
                "There are no participants to remove.",
                ephemeral=True,
            )
            return

        modal = RemoveParticipantSearchModal(
            cog=self.cog,
            giveaway_id=self.giveaway_id,
            winners_count=self.winners_count,
            viewer_id=interaction.user.id,
            return_page=self.page,
        )

        await interaction.response.send_modal(modal)



class RemoveParticipantSearchModal(discord.ui.Modal):
    def __init__(self, cog, giveaway_id, winners_count, viewer_id, return_page=0):
        super().__init__(title="Find Giveaway Participant")

        self.cog = cog
        self.giveaway_id = giveaway_id
        self.winners_count = winners_count
        self.viewer_id = viewer_id
        self.return_page = return_page

        self.search_query = discord.ui.TextInput(
            label="Username or Discord User ID",
            placeholder="Enter a username or user ID...",
            min_length=1,
            max_length=100,
            required=True
        )
        self.add_item(self.search_query)

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.user.id != self.viewer_id:
            await interaction.response.send_message(
                "This search belongs to another administrator.",
                ephemeral=True
            )
            return

        await self.cog.show_participant_search_results(
            interaction=interaction,
            giveaway_id=self.giveaway_id,
            query=self.search_query.value.strip(),
            winners_count=self.winners_count,
            return_page=self.return_page
        )


class RemoveParticipantSelectView(discord.ui.View):
    def __init__(
        self,
        cog: "GiveawayCog",
        giveaway_id: int,
        participants: list[int],
        winners_count: int,
        viewer_id: int,
        page: int = 0,
        display_names: dict[int, str] | None = None,
    ):
        super().__init__(timeout=180)

        self.cog = cog
        self.giveaway_id = giveaway_id
        self.winners_count = winners_count
        self.viewer_id = viewer_id
        self.page = page
        self.display_names = display_names or {}
        display_names = self.display_names
        options = []

        for user_id in participants:
            label = display_names.get(user_id, f"User {user_id}")

            options.append(
                discord.SelectOption(
                    label=label[:100],
                    value=str(user_id),
                    description=f"User ID: {user_id}",
                )
            )

        select = discord.ui.Select(
            placeholder="Choose a participant to remove...",
            min_values=1,
            max_values=1,
            options=options,
        )

        select.callback = self.select_callback
        self.add_item(select)

    async def select_callback(
        self,
        interaction: discord.Interaction,
    ):
        if interaction.user.id != self.viewer_id:
            await interaction.response.send_message(
                "This selection belongs to another administrator.",
                ephemeral=True,
            )
            return
        
        if (
            interaction.guild is None
            or not interaction.user.guild_permissions.administrator
        ):
            await interaction.response.send_message(
                "You don't have permission to remove participants.",
                ephemeral=True,
            )
            return

        select = interaction.data.get("values", [])
        if not select:
            return

        user_id = int(select[0])

        display_name = self.display_names.get(
            user_id,
            f"User {user_id}",
        )

        view = RemoveParticipantConfirmView(
            cog=self.cog,
            giveaway_id=self.giveaway_id,
            user_id=user_id,
            display_name=display_name,
            winners_count=self.winners_count,
            viewer_id=self.viewer_id,
            return_page=self.page,
        )

        await interaction.response.edit_message(
            content=f"Are you sure you want to remove **{display_name}** from this giveaway?",
            embed=None,
            view=view,
        )


class RemoveParticipantConfirmView(discord.ui.View):
    def __init__(
        self,
        cog: "GiveawayCog",
        giveaway_id: int,
        user_id: int,
        display_name: str,
        winners_count: int,
        viewer_id: int,
        return_page: int = 0,
    ):
        super().__init__(timeout=180)

        self.cog = cog
        self.giveaway_id = giveaway_id
        self.user_id = user_id
        self.display_name = display_name
        self.winners_count = winners_count
        self.viewer_id = viewer_id
        self.return_page = return_page

    async def return_to_participants(
        self,
        interaction: discord.Interaction,
        message: str,
    ):
        pool = await db.get_pool()

        rows = await pool.fetch("""
            SELECT user_id
            FROM giveaway_entries
            WHERE giveaway_id = $1
            ORDER BY entered_at ASC
        """, self.giveaway_id)

        participants = [row["user_id"] for row in rows]

        view = ParticipantsView(
            cog=self.cog,
            giveaway_id=self.giveaway_id,
            participants=participants,
            winners_count=self.winners_count,
            viewer_id=self.viewer_id,
            is_admin=True,
        )

        total_pages = max(
            1,
            (len(participants) + view.PAGE_SIZE - 1) // view.PAGE_SIZE,
        )

        view.page = min(self.return_page, total_pages - 1)

        view.previous_page.disabled = view.page == 0
        view.next_page.disabled = view.page >= total_pages - 1

        await interaction.response.edit_message(
            content=message,
            embed=view.build_embed(),
            view=view,
        )

    @discord.ui.button(
        label="Confirm Removal",
        emoji="🗑️",
        style=discord.ButtonStyle.danger,
    )
    async def confirm_removal(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        if interaction.user.id != self.viewer_id:
            await interaction.response.send_message(
                "This confirmation belongs to another administrator.",
                ephemeral=True,
            )
            return
        
        if (
            interaction.guild is None
            or not interaction.user.guild_permissions.administrator
        ):
            await interaction.response.send_message(
                "You don't have permission to remove participants.",
                ephemeral=True,
            )
            return

        giveaway = await self.cog.get_giveaway(self.giveaway_id)

        if giveaway is None or giveaway[10]:
            await interaction.response.send_message(
                "This giveaway is missing or has already ended.",
                ephemeral=True,
            )
            return

        pool = await db.get_pool()

        deleted_user = await pool.fetchval("""
            DELETE FROM giveaway_entries
            WHERE giveaway_id = $1 AND user_id = $2
            RETURNING user_id
        """, self.giveaway_id, self.user_id)

        if deleted_user is None:
            await self.return_to_participants(
                interaction,
                "That participant is no longer in the giveaway.",
            )
            return

        await self.cog.refresh_giveaway_message(
            giveaway,
            ended=False,
        )

        await self.return_to_participants(
            interaction,
            f"Successfully removed **{self.display_name}**!",
        )

    @discord.ui.button(
        label="Cancel",
        emoji="↩️",
        style=discord.ButtonStyle.secondary,
    )
    async def cancel_removal(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        if interaction.user.id != self.viewer_id:
            await interaction.response.send_message(
                "This confirmation belongs to another administrator.",
                ephemeral=True,
            )
            return
        
        if (
            interaction.guild is None
            or not interaction.user.guild_permissions.administrator
        ):
            await interaction.response.send_message(
                "You don't have permission to do this.",
                ephemeral=True,
            )
            return

        await self.return_to_participants(
            interaction,
            "Participant removal cancelled.",
        )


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
                        entry_count = await self.get_entry_count(giveaway_id)

                        await message.edit(
                            view=GiveawayView(self, entry_count=entry_count)
                        )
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
            await message.edit(
                embed=embed,
                view=GiveawayView(
                    self,
                    entry_count=entry_count,
                    disabled=ended,
                ),
            )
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
            view=GiveawayView(self, entry_count=entry_count),
        )

        try:
            await interaction.followup.send(
                "You're in! Good luck! 🎉",
                ephemeral=True,
            )
        except discord.HTTPException:
            pass
    
    async def show_participant_search_results(
        self,
        interaction: discord.Interaction,
        giveaway_id: int,
        query: str,
        winners_count: int,
        return_page: int = 0,
    ):
        if (
            interaction.guild is None
            or not interaction.user.guild_permissions.administrator
        ):
            await interaction.response.send_message(
                "You don't have permission to remove participants.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)

        giveaway = await self.get_giveaway(giveaway_id)

        if giveaway is None or giveaway[10]:
            await interaction.followup.send(
                "This giveaway is missing or has already ended.",
                ephemeral=True,
            )
            return

        pool = await db.get_pool()

        rows = await pool.fetch("""
            SELECT user_id
            FROM giveaway_entries
            WHERE giveaway_id = $1
            ORDER BY entered_at ASC
        """, giveaway_id)

        participant_ids = [row["user_id"] for row in rows]
        participant_set = set(participant_ids)

        matching_ids = []
        display_names = {}

        if query.isdigit():
            matching_ids = [
                user_id
                for user_id in participant_ids
                if query in str(user_id)
            ][:25]

            for user_id in matching_ids:
                member = interaction.guild.get_member(user_id)
                display_names[user_id] = (
                    member.display_name if member else f"User {user_id}"
                )

        else:
            try:
                members = await interaction.guild.query_members(
                    query=query,
                    limit=100,
                    cache=False,
                )
            except (discord.HTTPException, asyncio.TimeoutError):
                await interaction.followup.send(
                    "I couldn't search server members. Please try again.",
                    ephemeral=True,
                )
                return

            matching_members = [
                member
                for member in members
                if member.id in participant_set
            ][:25]

            matching_ids = [member.id for member in matching_members]

            display_names = {
                member.id: member.display_name
                for member in matching_members
            }

        if not matching_ids:
            await interaction.followup.send(
                "No matching giveaway participants were found.",
                ephemeral=True,
            )
            return

        view = RemoveParticipantSelectView(
            cog=self,
            giveaway_id=giveaway_id,
            participants=matching_ids,
            winners_count=winners_count,
            viewer_id=interaction.user.id,
            page=return_page,
            display_names=display_names,
        )

        await interaction.followup.send(
            content=(
                f"Found {len(matching_ids)} matching participant(s). "
                "Select the person you want to remove:"
            ),
            view=view,
            ephemeral=True,
        )

    
    async def show_participants(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message(
                "This can only be used inside a server.",
                ephemeral=True,
            )
            return

        pool = await db.get_pool()

        giveaway_id = await pool.fetchval("""
            SELECT giveaway_id
            FROM giveaways
            WHERE message_id = $1 AND guild_id = $2
        """, interaction.message.id, interaction.guild.id)

        if giveaway_id is None:
            await interaction.response.send_message(
                "This giveaway could not be found.",
                ephemeral=True,
            )
            return

        giveaway = await self.get_giveaway(giveaway_id)
        if giveaway is None:
            await interaction.response.send_message(
                "This giveaway could not be found.",
                ephemeral=True,
            )
            return

        rows = await pool.fetch("""
            SELECT user_id
            FROM giveaway_entries
            WHERE giveaway_id = $1
            ORDER BY entered_at ASC
        """, giveaway_id)

        participants = [row["user_id"] for row in rows]

        view = ParticipantsView(
            cog=self,
            giveaway_id=giveaway_id,
            participants=participants,
            winners_count=giveaway[8],
            viewer_id=interaction.user.id,
            is_admin=interaction.user.guild_permissions.administrator,
        )

        await interaction.response.send_message(
            embed=view.build_embed(),
            view=view,
            ephemeral=True,
        )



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
                view=GiveawayView(self, entry_count=0),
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