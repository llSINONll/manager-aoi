import os
import asyncpg

_pool: asyncpg.Pool | None = None


async def get_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        dsn = os.getenv("DATABASE_URL")
        if not dsn:
            raise RuntimeError("DATABASE_URL is missing from environment variables.")
        _pool = await asyncpg.create_pool(dsn, min_size=1, max_size=5)
    return _pool


async def init_db():
    pool = await get_pool()
    async with pool.acquire() as conn:
        # Economy system
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id BIGINT PRIMARY KEY,
                tokens INTEGER DEFAULT 0
            )
        """)

        # Giveaway information
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS giveaways (
                giveaway_id SERIAL PRIMARY KEY,
                guild_id BIGINT NOT NULL,
                channel_id BIGINT NOT NULL,
                message_id BIGINT,
                host_id BIGINT NOT NULL,
                creator_id BIGINT,
                prize TEXT NOT NULL,
                description TEXT,
                image_url TEXT,
                required_role_id BIGINT,
                winners_count INTEGER NOT NULL DEFAULT 1,
                end_time DOUBLE PRECISION NOT NULL,
                ended INTEGER DEFAULT 0,
                created_at DOUBLE PRECISION NOT NULL,
                ended_at DOUBLE PRECISION
            )
        """)

        # Safely add columns if the table already existed from an earlier version
        await conn.execute("""
            ALTER TABLE giveaways
            ADD COLUMN IF NOT EXISTS host_id BIGINT,
            ADD COLUMN IF NOT EXISTS creator_id BIGINT
        """)

        # Giveaway participants
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS giveaway_entries (
                giveaway_id INTEGER NOT NULL,
                user_id BIGINT NOT NULL,
                entered_at DOUBLE PRECISION NOT NULL,
                PRIMARY KEY (giveaway_id, user_id)
            )
        """)

        # Winner history, including rerolls
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS giveaway_winners (
                giveaway_id INTEGER NOT NULL,
                user_id BIGINT NOT NULL,
                round_number INTEGER NOT NULL DEFAULT 1,
                selected_at DOUBLE PRECISION NOT NULL,
                PRIMARY KEY (giveaway_id, user_id, round_number)
            )
        """)

        # Reminders
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS reminders (
                id SERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                channel_id BIGINT,
                message TEXT NOT NULL,
                remind_at DOUBLE PRECISION NOT NULL
            )
        """)

        # Server booster monthly payout tracking
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS booster_rewards (
                user_id BIGINT PRIMARY KEY,
                last_rewarded_at DOUBLE PRECISION NOT NULL
            )
        """)


# ==========================
# ECONOMY FUNCTIONS
# ==========================

async def is_registered(user_id: int) -> bool:
    pool = await get_pool()
    val = await pool.fetchval(
        "SELECT 1 FROM users WHERE user_id = $1",
        user_id,
    )
    return val is not None


async def register_user(user_id: int, starting_tokens: int) -> bool:
    """Registers a new user. Returns False if they are already registered."""
    pool = await get_pool()
    status = await pool.execute(
        """
        INSERT INTO users (user_id, tokens)
        VALUES ($1, $2)
        ON CONFLICT (user_id) DO NOTHING
        """,
        user_id,
        starting_tokens,
    )
    return status == "INSERT 0 1"


async def get_tokens(user_id: int) -> int | None:
    """Returns token balance, or None if the user is not registered."""
    pool = await get_pool()
    return await pool.fetchval(
        "SELECT tokens FROM users WHERE user_id = $1",
        user_id,
    )


async def add_tokens(user_id: int, amount: int) -> int | None:
    """Adds (or subtracts) tokens. Returns new balance, or None if unregistered."""
    pool = await get_pool()
    return await pool.fetchval(
        """
        UPDATE users
        SET tokens = GREATEST(0, tokens + $2)
        WHERE user_id = $1
        RETURNING tokens
        """,
        user_id,
        amount,
    )


async def get_last_booster_reward(user_id: int) -> float | None:
    pool = await get_pool()
    return await pool.fetchval(
        "SELECT last_rewarded_at FROM booster_rewards WHERE user_id = $1",
        user_id,
    )


async def set_last_booster_reward(user_id: int, timestamp: float) -> None:
    pool = await get_pool()
    await pool.execute(
        """
        INSERT INTO booster_rewards (user_id, last_rewarded_at)
        VALUES ($1, $2)
        ON CONFLICT (user_id) DO UPDATE SET last_rewarded_at = EXCLUDED.last_rewarded_at
        """,
        user_id,
        timestamp,
    )


# ==========================
# REMINDER FUNCTIONS
# ==========================

async def add_reminder(
    user_id: int,
    channel_id: int | None,
    message: str,
    remind_at: float,
):
    pool = await get_pool()
    await pool.execute(
        """
        INSERT INTO reminders (user_id, channel_id, message, remind_at)
        VALUES ($1, $2, $3, $4)
        """,
        user_id,
        channel_id,
        message,
        remind_at,
    )


async def get_due_reminders(current_time: float):
    pool = await get_pool()
    rows = await pool.fetch(
        """
        SELECT id, user_id, channel_id, message
        FROM reminders
        WHERE remind_at <= $1
        """,
        current_time,
    )
    return [tuple(r) for r in rows]


async def delete_reminder(reminder_id: int):
    pool = await get_pool()
    await pool.execute(
        "DELETE FROM reminders WHERE id = $1",
        reminder_id,
    )