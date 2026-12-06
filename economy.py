import time
import discord
from discord import app_commands
from discord.ext import commands, tasks

import config
import database as db

BOOSTER_INTERVAL_SECONDS = config.BOOSTER_INTERVAL_DAYS * 24 * 60 * 60


class Economy(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        self.check_boosters.start()

    async def cog_unload(self):
        self.check_boosters.cancel()

    @tasks.loop(hours=1)
    async def check_boosters(self):
        if config.GUILD_ID == 0:
            return

        guild = self.bot.get_guild(config.GUILD_ID)
        if not guild:
            return

        now = time.time()

        for booster in guild.premium_subscribers:
            if booster.bot:
                continue

            if not await db.is_registered(booster.id):
                continue

            last_paid = await db.get_last_booster_reward(booster.id)
            if last_paid is not None and (now - last_paid) < BOOSTER_INTERVAL_SECONDS:
                continue

            new_balance = await db.add_tokens(booster.id, config.BOOSTER_REWARD_AMOUNT)
            if new_balance is not None:
                await db.set_last_booster_reward(booster.id, now)
                await self.send_token_log(
                    staff=guild.me,
                    target=booster,
                    amount=config.BOOSTER_REWARD_AMOUNT,
                    new_balance=new_balance,
                    reason="Monthly Server Booster Auto-Reward",
                )

    @check_boosters.before_loop
    async def before_check_boosters(self):
        await self.bot.wait_until_ready()

    async def send_token_log(
        self,
        staff: discord.Member,
        target: discord.Member,
        amount: int,
        new_balance: int,
        reason: str,
    ):
        if config.LOG_CHANNEL_ID == 0:
            return

        channel = self.bot.get_channel(config.LOG_CHANNEL_ID)
        if not channel:
            try:
                channel = await self.bot.fetch_channel(config.LOG_CHANNEL_ID)
            except Exception as e:
                print(f"[LOG ERROR] Could not fetch log channel: {e}")
                return

        is_add = amount >= 0
        sign = "+" if is_add else ""
        embed = discord.Embed(
            title="📈 Tokens Added" if is_add else "📉 Tokens Removed",
            color=discord.Color.green() if is_add else discord.Color.red(),
            timestamp=discord.utils.utcnow(),
        )
        embed.add_field(name="Staff", value=f"{staff.mention} (`{staff.id}`)", inline=True)
        embed.add_field(name="User", value=f"{target.mention} (`{target.id}`)", inline=True)
        embed.add_field(
            name="Change",
            value=f"**{sign}{amount}** {config.TOKEN_EMOJI} (New Balance: **{new_balance}**)",
            inline=False,
        )
        embed.add_field(name="Reason", value=reason, inline=False)

        await channel.send(embed=embed)

    @app_commands.command(name="register", description="Register your account to participate in events")
    async def register(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message("Use this inside the server.", ephemeral=True)

        if await db.is_registered(interaction.user.id):
            return await interaction.response.send_message(
                "You are already registered! Use `/tokens` to check your balance.",
                ephemeral=True,
            )

        has_order_role = any(role.id == config.ORDER_MEMBER_ROLE_ID for role in interaction.user.roles)
        starting_pts = 10 if has_order_role else 0

        await db.register_user(interaction.user.id, starting_pts)

        if has_order_role:
            msg = f"✅ Registered! As an **Order Member**, you received **{starting_pts}** {config.TOKEN_EMOJI} to start."
        else:
            msg = f"✅ Registered! You currently have **{starting_pts}** {config.TOKEN_EMOJI}. Participate in server activities to earn more!"

        await interaction.response.send_message(msg, ephemeral=True)

    @app_commands.command(name="tokens", description="Check your current token balance")
    async def tokens(self, interaction: discord.Interaction):
        balance = await db.get_tokens(interaction.user.id)
        if balance is None:
            return await interaction.response.send_message(
                "You aren't registered yet! Run `/register` first to create your account.",
                ephemeral=True,
            )

        await interaction.response.send_message(
            f"{config.TOKEN_EMOJI} You currently have **{balance} Tokens**.",
            ephemeral=True,
        )

    @app_commands.command(name="addtokens", description="[Staff] Add tokens to a member's account")
    @config.is_event_staff()
    @app_commands.describe(
        member="The member receiving tokens",
        amount="Number of tokens to add",
        reason="Why are these tokens being added? (e.g., Character drop, Boost, Giveaway)"
    )
    async def add_tokens_cmd(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        amount: app_commands.Range[int, 1],
        reason: str,
    ):
        new_balance = await db.add_tokens(member.id, amount)
        if new_balance is None:
            return await interaction.response.send_message(
                f"{member.mention} is not registered yet. Ask them to run `/register` first.",
                ephemeral=True,
            )

        await interaction.response.send_message(
            f"✅ Added **{amount}** {config.TOKEN_EMOJI} to {member.mention} (New balance: **{new_balance}**).\n**Reason:** {reason}"
        )
        await self.send_token_log(interaction.user, member, amount, new_balance, reason)

    @app_commands.command(name="removetokens", description="[Staff] Remove tokens from a member's account")
    @config.is_event_staff()
    @app_commands.describe(
        member="The member losing tokens",
        amount="Number of tokens to remove",
        reason="Why are these tokens being removed?"
    )
    async def remove_tokens_cmd(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        amount: app_commands.Range[int, 1],
        reason: str,
    ):
        new_balance = await db.add_tokens(member.id, -amount)
        if new_balance is None:
            return await interaction.response.send_message(
                f"{member.mention} is not registered yet.",
                ephemeral=True,
            )

        await interaction.response.send_message(
            f"✅ Removed **{amount}** {config.TOKEN_EMOJI} from {member.mention} (New balance: **{new_balance}**).\n**Reason:** {reason}"
        )
        await self.send_token_log(interaction.user, member, -amount, new_balance, reason)

    @app_commands.command(name="awardraid", description="[Staff] Auto-calculate and award raid season tokens")
    @config.is_event_staff()
    @app_commands.describe(
        member="The member who completed the raid",
        count="Their raid count (70-80 = 3 pts, 80-90 = 6 pts, 90-100 = 9 pts, etc.)"
    )
    async def award_raid(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        count: int,
    ):
        if count < 70:
            return await interaction.response.send_message(
                f"Raid count **{count}** is below the 70 minimum (0 pts awarded).",
                ephemeral=True,
            )

        pts = ((count - 70) // 10 + 1) * 3
        new_balance = await db.add_tokens(member.id, pts)
        if new_balance is None:
            return await interaction.response.send_message(
                f"{member.mention} is not registered yet. Ask them to run `/register` first.",
                ephemeral=True,
            )

        reason = f"Raid Season Reward (Count: {count})"
        await interaction.response.send_message(
            f"⚔️ Awarded **{pts}** {config.TOKEN_EMOJI} to {member.mention} for a raid count of **{count}** (New balance: **{new_balance}**)."
        )
        await self.send_token_log(interaction.user, member, pts, new_balance, reason)

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.CheckFailure):
            await interaction.response.send_message(
                "❌ You don't have permission to use this command.",
                ephemeral=True,
            )
        else:
            raise error


async def setup(bot: commands.Bot):
    await bot.add_cog(Economy(bot))