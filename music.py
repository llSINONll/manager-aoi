from __future__ import annotations

import asyncio
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from collections import defaultdict, deque
from typing import Any
import time

import discord
import yt_dlp
from discord import app_commands
from discord.ext import commands

import config


IDLE_ACTIVITY = discord.CustomActivity(name="Dropping scramble cards!")
MAX_PLAYLIST_TRACKS = 100
FFMPEG_PATH = shutil.which("ffmpeg") or os.getenv("FFMPEG_PATH", r"C:\ffmpeg\bin\ffmpeg.exe")

COOKIE_FILE = None

if os.path.isfile("/etc/secrets/cookies.txt"):
    shutil.copyfile("/etc/secrets/cookies.txt", "/tmp/cookies.txt")
    COOKIE_FILE = "/tmp/cookies.txt"
elif os.path.isfile("cookies.txt"):
    COOKIE_FILE = "cookies.txt"

print(
    f"[Music] YouTube cookies: "
    f"{'FOUND' if COOKIE_FILE and os.path.isfile(COOKIE_FILE) else 'MISSING'}"
)

print(f"[Music] yt-dlp version: {yt_dlp.version.__version__}")

node_path = shutil.which("node")
deno_path = shutil.which("deno")

print(f"[Music] Node executable: {node_path}")
print(f"[Music] Deno executable: {deno_path}")

if node_path:
    try:
        result = subprocess.run(
            [node_path, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        print(
            f"[Music] Node version: "
            f"{(result.stdout or result.stderr).strip()}"
        )
    except Exception as exc:
        print(
            f"[Music] Node version check failed: "
            f"{type(exc).__name__}: {exc}"
        )
else:
    print("[Music] Node version: unavailable")

def _is_url(value: str) -> bool:
    return value.startswith(("http://", "https://"))


def _entry_url(entry: dict[str, Any]) -> str | None:
    webpage_url = entry.get("webpage_url") or entry.get("original_url")
    if webpage_url and _is_url(webpage_url):
        return webpage_url

    raw_url = entry.get("url")
    if raw_url and _is_url(raw_url):
        return raw_url

    video_id = entry.get("id") or raw_url
    if video_id:
        return f"https://www.youtube.com/watch?v={video_id}"
    return None


def _base_ydl_options(use_cookies: bool = True) -> dict[str, Any]:
    options: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "js_runtimes": {"deno": {}},
        "remote_components": ["ejs:github"],
    }
    if use_cookies and COOKIE_FILE:
        options["cookiefile"] = COOKIE_FILE
        options["extractor_args"] = {
            "youtube": {
                "player_client": ["web_creator", "mweb", "default"],
            },
        }
    else:
        options["extractor_args"] = {
            "youtube": {
                "player_client": ["visionos", "android_vr", "ios", "default"],
            },
        }
    return options


def _extract_listing(query: str) -> list[dict[str, Any]]:
    """Resolve a single YouTube/SoundCloud URL, search result, or playlist into queue items."""
    clean_query = query.strip()
    is_url = _is_url(clean_query)
    target = clean_query if is_url else f"ytsearch1:{clean_query}"

    info = None
    last_error: Exception | None = None
    cookie_order = (True, False) if COOKIE_FILE else (False, True)

    for use_cookies in cookie_order:
        options = _base_ydl_options(use_cookies=use_cookies)
        options["extract_flat"] = "in_playlist"
        options["playlistend"] = 100
        options["ignore_no_formats_error"] = True
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                extracted = ydl.extract_info(target, download=False)
                if extracted and (extracted.get("entries") or _entry_url(extracted)):
                    info = extracted
                    break
        except Exception as exc:
            last_error = exc

    if not info:
        if last_error:
            raise last_error
        return []

    entries = info.get("entries")
    if entries is not None:
        tracks = []
        for entry in entries:
            if not entry:
                continue
            url = _entry_url(entry)
            if not url:
                continue
            tracks.append({
                "title": entry.get("title") or clean_query,
                "webpage_url": url,
                "duration": entry.get("duration"),
                "uploader": entry.get("uploader") or entry.get("channel"),
                "raw_query": None if is_url else clean_query,
            })
            if len(tracks) >= MAX_PLAYLIST_TRACKS:
                break
        return tracks

    url = _entry_url(info)
    if not url:
        return []
    return [{
        "title": info.get("title") or clean_query,
        "webpage_url": url,
        "duration": info.get("duration"),
        "uploader": info.get("uploader") or info.get("channel"),
        "raw_query": None if is_url else clean_query,
    }]

def _pick_audio_stream(info: dict[str, Any]) -> tuple[str | None, dict[str, str]]:
    http_headers = info.get("http_headers") or {}
    if info.get("url") and info.get("acodec") != "none":
        return info["url"], http_headers

    formats = [
        f for f in (info.get("formats") or [])
        if f.get("url")
        and f.get("acodec") not in (None, "none")
        and "preview" not in str(f.get("format_id", "")).lower()
    ]
    if not formats:
        return None, http_headers

    audio_only = [f for f in formats if f.get("vcodec") == "none"]
    chosen = (audio_only or formats)[-1]
    return chosen["url"], chosen.get("http_headers") or http_headers



def _resolve_stream(webpage_url: str, fallback_query: str | None = None) -> dict[str, Any]:
    """Resolve an audio stream and report why each attempt fails."""

    candidates: list[tuple[str, bool]] = [
        (webpage_url, True),
        (webpage_url, False),
    ]

    last_error = None
    failures = []

    for target, use_cookies in candidates:
        started_at = time.perf_counter()
        options = _base_ydl_options(use_cookies=use_cookies)
        options["format"] = "bestaudio/best"
        options["quiet"] = False
        options["no_warnings"] = False
        options["verbose"] = True

        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(target, download=False)

            # Measure extraction time immediately after yt-dlp finishes.
            print(
                f"[Music] Stream extraction took "
                f"{time.perf_counter() - started_at:.2f}s"
            )

            if not info:
                failures.append(
                    f"cookies={use_cookies}: yt-dlp returned no info"
                )
                continue

            if "entries" in info:
                entries = info.get("entries") or []
                if not entries:
                    failures.append(
                        f"cookies={use_cookies}: empty entries"
                    )
                    continue
                info = entries[0]

            stream_url, http_headers = _pick_audio_stream(info)

            if not stream_url:
                failures.append(
                    f"cookies={use_cookies}: no audio URL; "
                    f"formats={len(info.get('formats') or [])}; "
                    f"acodec={info.get('acodec')}; "
                    f"vcodec={info.get('vcodec')}"
                )
                continue

            print(
                f"[Music] Resolved successfully: "
                f"{info.get('title')} | cookies={use_cookies}"
            )

            return {
                "url": stream_url,
                "title": info.get("title") or fallback_query or "Untitled track",
                "webpage_url": info.get("webpage_url") or webpage_url,
                "duration": info.get("duration"),
                "uploader": info.get("uploader") or info.get("channel"),
                "http_headers": http_headers,
            }

        except Exception as exc:
            last_error = exc
            failures.append(
                f"cookies={use_cookies}: {type(exc).__name__}: {exc}"
            )

    details = " | ".join(failures) or "No extraction attempts produced a result."

    raise RuntimeError(
        f"Could not resolve audio stream. Details: {details}"
    ) from last_error



def _duration(seconds: int | float | None) -> str:
    if not seconds:
        return "Live / unknown"
    seconds = int(seconds)
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _dark_embed(*, title: str | None = None, description: str | None = None) -> discord.Embed:
    return discord.Embed(title=title, description=description, color=0x101820)


class MusicManager:
    """Music state is isolated per Discord server (guild)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.queues: dict[int, deque[dict[str, Any]]] = defaultdict(deque)
        self.current: dict[int, dict[str, Any] | None] = {}
        self.loops: dict[int, bool] = defaultdict(bool)
        self.volumes: dict[int, float] = defaultdict(lambda: 0.5)
        self.text_channels: dict[int, discord.abc.Messageable] = {}
        self.voice_channels: dict[int, discord.abc.GuildChannel] = {}
        self.starting: set[int] = set()
        self.loop = asyncio.get_running_loop()

    def voice_client(self, guild: discord.Guild) -> discord.VoiceClient | None:
        vc = guild.voice_client
        return vc if isinstance(vc, discord.VoiceClient) else None

    async def set_idle_if_all_idle(self) -> None:
        if not any(track is not None for track in self.current.values()):
            await self.bot.change_presence(activity=IDLE_ACTIVITY)

    async def set_song_presence(
        self,
        guild: discord.Guild,
        track: dict[str, Any],
        voice_channel: discord.abc.GuildChannel,
    ) -> None:
        location = f"{guild.name} / #{voice_channel.name}"
        title = re.sub(r"\s+", " ", track.get("title") or "a song")
        max_title = max(12, 120 - len(location) - 3)
        if len(title) > max_title:
            title = title[: max_title - 3] + "..."
        activity = discord.Activity(
            type=discord.ActivityType.listening,
            name=f"{title} | {location}",
        )
        await self.bot.change_presence(activity=activity)

    async def add_query(
        self,
        guild: discord.Guild | None,
        member: discord.abc.User,
        text_channel: discord.abc.Messageable,
        query: str,
    ) -> tuple[int, bool]:
        if guild is None:
            raise ValueError("Music commands can only be used in a server.")

        voice_state = getattr(member, "voice", None)
        if not voice_state or not voice_state.channel:
            raise ValueError("Join a voice channel first.")

        voice_channel = voice_state.channel
        vc = self.voice_client(guild)
        if vc and vc.channel and vc.channel.id != voice_channel.id:
            raise ValueError(f"I'm already playing in **{vc.channel.name}**.")

        # yt-dlp is blocking; keep it off Discord's event loop.
        tracks = await asyncio.to_thread(_extract_listing, query)
        if not tracks:
            raise ValueError("I couldn't find any playable tracks for that input.")

        if vc is None:
            vc = await voice_channel.connect(timeout=30.0, reconnect=True)
        elif vc.channel is None:
            await vc.move_to(voice_channel)

        self.text_channels[guild.id] = text_channel
        self.voice_channels[guild.id] = voice_channel

        queue = self.queues[guild.id]

        is_idle = (
            not vc.is_playing()
            and not vc.is_paused()
            and self.current.get(guild.id) is None
            and guild.id not in self.starting
        )
        queue.extend(tracks)

        if is_idle:
            await self.play_next(guild.id)

        print(
            f"[Music] Queue check | "
            f"guild={guild.id} | "
            f"playing={vc.is_playing()} | "
            f"paused={vc.is_paused()} | "
            f"current_exists={self.current.get(guild.id) is not None} | "
            f"starting={guild.id in self.starting} | "
            f"idle={is_idle} | "
            f"new_tracks={len(tracks)}"
        )

        return len(tracks), not is_idle

    async def play_next(self, guild_id: int) -> None:
        if guild_id in self.starting:
            return

        self.starting.add(guild_id)
        try:
            guild = self.bot.get_guild(guild_id)
            if guild is None:
                return

            vc = self.voice_client(guild)
            if vc is None or not vc.is_connected():
                self.current[guild_id] = None
                await self.set_idle_if_all_idle()
                return

            if vc.is_playing() or vc.is_paused():
                return

            if not self.queues[guild_id]:
                self.current[guild_id] = None
                await self.set_idle_if_all_idle()
                return

            track = self.queues[guild_id].popleft()
            self.current[guild_id] = track

            try:
                resolved = await asyncio.to_thread(
                    _resolve_stream,
                    track["webpage_url"],
                    track.get("raw_query") or track.get("title"),
                )
                track.update(resolved)

                headers = track.get("http_headers", {})

                header_string = "".join(
                    f"{key}: {value}\r\n"
                    for key, value in headers.items()
                )

                before_options = (
                    "-report "
                    "-loglevel verbose "
                    "-reconnect 1 "
                    "-reconnect_streamed 1 "
                    "-reconnect_delay_max 5"
                )

                if header_string:
                    before_options += f" -headers {shlex.quote(header_string)}"

                ffmpeg_log = tempfile.TemporaryFile(mode="w+b")

                source = discord.FFmpegPCMAudio(
                    track["url"],
                    executable=FFMPEG_PATH,
                    before_options=before_options,
                    options="-vn",
                    stderr=ffmpeg_log,
                )
                source._ffmpeg_log = ffmpeg_log

                audio = discord.PCMVolumeTransformer(
                    source,
                    volume=self.volumes[guild_id],
                )

                def after_playing(error: Exception | None) -> None:
                    if error:
                        print(f"[Music] Playback error in guild {guild_id}: {error}")

                    log_file = getattr(source, "_ffmpeg_log", None)
                    if log_file:
                        log_file.seek(0)
                        error = log_file.read().decode("utf-8", errors="replace")
                        if error:
                            print("\n========== FFMPEG ERROR ==========")
                            print(error[-5000:])
                            print("==================================\n")
                        log_file.close()
                    asyncio.run_coroutine_threadsafe(
                        self.after_track(guild_id),
                        self.loop,
                    )

                vc.play(audio, after=after_playing)

                channel = self.voice_channels.get(guild_id) or vc.channel
                await self.set_song_presence(guild, track, channel)

                text_channel = self.text_channels.get(guild_id)
                if text_channel:
                    embed = _dark_embed(
                        title="🎶 Now Playing",
                        description=f"[{track['title']}]({track['webpage_url']})",
                    )
                    embed.add_field(
                        name="Duration",
                        value=_duration(track.get("duration")),
                        inline=True,
                    )
                    embed.add_field(name="Server", value=guild.name, inline=True)
                    embed.add_field(
                        name="Voice Channel",
                        value=f"#{channel.name}",
                        inline=True,
                    )
                    if track.get("uploader"):
                        embed.add_field(
                            name="Uploader",
                            value=str(track["uploader"])[:1024],
                            inline=False,
                        )
                    try:
                        await text_channel.send(embed=embed)
                    except (discord.Forbidden, discord.HTTPException):
                        pass

            except Exception as exc:
                import traceback
                print(f"[Music] Could not play {track.get('title')}: {exc}")
                traceback.print_exc()
                self.current[guild_id] = None
                text_channel = self.text_channels.get(guild_id)
                if text_channel:
                    try:
                        await text_channel.send(
                            embed=_dark_embed(
                                description=(
                                    f"⚠️ Couldn't play **{track.get('title', 'that track')}**. "
                                    "Trying the next queued track."
                                )
                            )
                        )
                    except (discord.Forbidden, discord.HTTPException):
                        pass
                self.loop.call_soon(
                    lambda: asyncio.create_task(self.play_next(guild_id))
                )
        finally:
            self.starting.discard(guild_id)

    async def after_track(self, guild_id: int) -> None:
        finished = self.current.get(guild_id)
        self.current[guild_id] = None

        if finished and self.loops.get(guild_id):
            self.queues[guild_id].appendleft(finished)

        await self.play_next(guild_id)

    def pause(self, guild: discord.Guild) -> bool:
        vc = self.voice_client(guild)
        if vc and vc.is_playing():
            vc.pause()
            return True
        return False

    def resume(self, guild: discord.Guild) -> bool:
        vc = self.voice_client(guild)
        if vc and vc.is_paused():
            vc.resume()
            return True
        return False

    def skip(self, guild: discord.Guild) -> bool:
        vc = self.voice_client(guild)
        if vc and (vc.is_playing() or vc.is_paused()):
            self.loops[guild.id] = False
            vc.stop()
            return True
        return False

    def toggle_loop(self, guild: discord.Guild) -> bool:
        self.loops[guild.id] = not self.loops[guild.id]
        return self.loops[guild.id]

    async def stop(self, guild: discord.Guild) -> None:
        self.queues[guild.id].clear()
        self.current[guild.id] = None
        self.loops[guild.id] = False
        vc = self.voice_client(guild)
        if vc:
            if vc.is_playing() or vc.is_paused():
                vc.stop()
            await vc.disconnect(force=True)
        self.voice_channels.pop(guild.id, None)
        self.text_channels.pop(guild.id, None)
        await self.set_idle_if_all_idle()

    def set_volume(self, guild: discord.Guild, percent: int) -> None:
        self.volumes[guild.id] = percent / 100
        vc = self.voice_client(guild)
        if vc and isinstance(vc.source, discord.PCMVolumeTransformer):
            vc.source.volume = percent / 100

    def queue_embed(self, guild: discord.Guild) -> discord.Embed:
        embed = _dark_embed(title="📜 Aoi's Music Queue")
        current = self.current.get(guild.id)
        if current:
            loop_tag = " 🔁" if self.loops.get(guild.id) else ""
            embed.add_field(
                name=f"Now Playing{loop_tag}",
                value=f"[{current['title']}]({current['webpage_url']})",
                inline=False,
            )

        pending = list(self.queues[guild.id])
        if pending:
            lines = [
                f"`{index}.` [{item['title']}]({item['webpage_url']}) "
                f"— `{_duration(item.get('duration'))}`"
                for index, item in enumerate(pending[:10], start=1)
            ]
            embed.add_field(
                name=f"Up Next ({len(pending)} queued)",
                value="\n".join(lines),
                inline=False,
            )
            if len(pending) > 10:
                embed.set_footer(text=f"And {len(pending) - 10} more track(s).")
        elif not current:
            embed.description = "The queue is empty. Use `/play` or `+p` to add music."
        return embed

    def nowplaying_embed(self, guild: discord.Guild) -> discord.Embed | None:
        track = self.current.get(guild.id)
        if not track:
            return None

        channel = self.voice_channels.get(guild.id)
        embed = _dark_embed(
            title="🎧 Aoi is Playing",
            description=f"[{track['title']}]({track['webpage_url']})",
        )
        embed.add_field(name="Duration", value=_duration(track.get("duration")))
        embed.add_field(name="Volume", value=f"{int(self.volumes[guild.id] * 100)}%")
        embed.add_field(name="Loop", value="🔁 On" if self.loops.get(guild.id) else "Off")
        embed.add_field(name="Server", value=guild.name)
        if channel:
            embed.add_field(name="Voice Channel", value=f"#{channel.name}")
        return embed


class MusicCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.music = MusicManager(bot)

    # ==========================================
    # PREFIX COMMANDS (+p, +skip, +stop, +loop)
    # ==========================================

    @commands.command(name="p", aliases=["play"])
    @config.in_music_channel_prefix()
    async def prefix_play(self, ctx: commands.Context, *, query: str):
        async with ctx.typing():
            try:
                count, queued = await self.music.add_query(
                    ctx.guild,
                    ctx.author,
                    ctx.channel,
                    query,
                )
                if count == 1:
                    text = "🎵 Added **1 track**."
                else:
                    text = f"🎵 Added **{count} tracks** in playlist order."
                if queued:
                    text += " They'll play after the current track."
                await ctx.send(embed=_dark_embed(description=text))
            except ValueError as exc:
                await ctx.send(embed=_dark_embed(description=f"⚠️ {exc}"))
            except Exception as exc:
                import traceback
                print(f"[Music] +p failed ({type(exc).__name__}): {exc!r}")
                traceback.print_exc()
                await ctx.send(
                    embed=_dark_embed(description="⚠️ I couldn't play that track. Check the bot console.")
                )

    @commands.command(name="skip", aliases=["s"])
    @config.in_music_channel_prefix()
    async def prefix_skip(self, ctx: commands.Context):
        if not ctx.guild:
            return
        ok = self.music.skip(ctx.guild)
        await ctx.send(
            embed=_dark_embed(description="⏭️ Skipping..." if ok else "Nothing is currently playing.")
        )

    @commands.command(name="stop", aliases=["dc", "leave"])
    @config.in_music_channel_prefix()
    async def prefix_stop(self, ctx: commands.Context):
        if not ctx.guild:
            return
        await self.music.stop(ctx.guild)
        await ctx.send(
            embed=_dark_embed(description="⏹️ Music stopped, queue cleared, and Aoi disconnected.")
        )

    @commands.command(name="loop", aliases=["l"])
    @config.in_music_channel_prefix()
    async def prefix_loop(self, ctx: commands.Context):
        if not ctx.guild:
            return
        enabled = self.music.toggle_loop(ctx.guild)
        await ctx.send(
            embed=_dark_embed(
                description="🔁 Track loop **enabled**." if enabled else "➡️ Track loop **disabled**."
            )
        )

    # ==========================================
    # SLASH COMMANDS
    # ==========================================

    @app_commands.command(
        name="play",
        description="Play a YouTube URL or search YouTube by song title",
    )
    @config.in_music_channel()
    @app_commands.describe(query="YouTube video/playlist URL or song title")
    async def play(self, interaction: discord.Interaction, query: str):
        await interaction.response.defer(thinking=True)
        try:
            count, queued = await self.music.add_query(
                interaction.guild,
                interaction.user,
                interaction.channel,
                query,
            )
            if count == 1:
                text = "🎵 Added **1 track**."
            else:
                text = f"🎵 Added **{count} tracks** in playlist order."
            if queued:
                text += " They'll play after the current track."
            await interaction.followup.send(
                embed=_dark_embed(description=text),
                ephemeral=True,
            )
        except ValueError as exc:
            await interaction.followup.send(
                embed=_dark_embed(description=f"⚠️ {exc}"),
                ephemeral=True,
            )
        except Exception as exc:
            import traceback
            print(f"[Music] /play failed ({type(exc).__name__}): {exc!r}")
            traceback.print_exc()
            await interaction.followup.send(
                embed=_dark_embed(description="⚠️ I couldn't play that track. Check the bot console."),
                ephemeral=True,
            )

    @app_commands.command(
        name="playlist",
        description="Add every available track from a YouTube playlist",
    )
    @config.in_music_channel()
    @app_commands.describe(url="YouTube playlist URL")
    async def playlist(self, interaction: discord.Interaction, url: str):
        if not _is_url(url):
            await interaction.response.send_message(
                embed=_dark_embed(description="Please provide a YouTube playlist URL."),
                ephemeral=True,
            )
            return

        await interaction.response.defer(thinking=True)
        try:
            count, queued = await self.music.add_query(
                interaction.guild,
                interaction.user,
                interaction.channel,
                url,
            )
            text = (
                f"📚 Added **{count} track(s)** in playlist order "
                f"(maximum {MAX_PLAYLIST_TRACKS})."
            )
            if queued:
                text += " They'll play after the current track."
            await interaction.followup.send(
                embed=_dark_embed(description=text),
                ephemeral=True,
            )
        except ValueError as exc:
            await interaction.followup.send(
                embed=_dark_embed(description=f"⚠️ {exc}"),
                ephemeral=True,
            )
        except Exception as exc:
            import traceback
            print(f"[Music] /playlist failed ({type(exc).__name__}): {exc!r}")
            traceback.print_exc()
            await interaction.followup.send(
                embed=_dark_embed(description="⚠️ I couldn't load that playlist. Check the bot console."),
                ephemeral=True,
            )

    @app_commands.command(name="pause", description="Pause the current track")
    @config.in_music_channel()
    async def pause(self, interaction: discord.Interaction):
        ok = interaction.guild and self.music.pause(interaction.guild)
        await interaction.response.send_message(
            embed=_dark_embed(description="⏸️ Paused." if ok else "Nothing is currently playing."),
            ephemeral=not bool(ok),
        )

    @app_commands.command(name="resume", description="Resume the paused track")
    @config.in_music_channel()
    async def resume(self, interaction: discord.Interaction):
        ok = interaction.guild and self.music.resume(interaction.guild)
        await interaction.response.send_message(
            embed=_dark_embed(description="▶️ Resumed." if ok else "There isn't a paused track to resume."),
            ephemeral=not bool(ok),
        )

    @app_commands.command(name="skip", description="Skip the current track")
    @config.in_music_channel()
    async def skip(self, interaction: discord.Interaction):
        ok = interaction.guild and self.music.skip(interaction.guild)
        await interaction.response.send_message(
            embed=_dark_embed(description="⏭️ Skipping..." if ok else "Nothing is currently playing."),
            ephemeral=not bool(ok),
        )

    @app_commands.command(name="loop", description="Toggle looping the current track")
    @config.in_music_channel()
    async def loop_cmd(self, interaction: discord.Interaction):
        if not interaction.guild:
            await interaction.response.send_message(
                "Use this command in a server.",
                ephemeral=True,
            )
            return
        enabled = self.music.toggle_loop(interaction.guild)
        await interaction.response.send_message(
            embed=_dark_embed(
                description="🔁 Track loop **enabled**." if enabled else "➡️ Track loop **disabled**."
            )
        )

    @app_commands.command(name="queue", description="Show Aoi's music queue")
    @config.in_music_channel()
    async def queue(self, interaction: discord.Interaction):
        if not interaction.guild:
            await interaction.response.send_message(
                "Use this command in a server.",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            embed=self.music.queue_embed(interaction.guild)
        )

    @app_commands.command(name="nowplaying", description="Show the current track")
    @config.in_music_channel()
    async def nowplaying(self, interaction: discord.Interaction):
        embed = (
            self.music.nowplaying_embed(interaction.guild)
            if interaction.guild
            else None
        )
        if embed:
            await interaction.response.send_message(embed=embed)
        else:
            await interaction.response.send_message(
                "Aoi isn't playing anything right now.",
                ephemeral=True,
            )

    @app_commands.command(name="volume", description="Set volume from 0 to 100 percent")
    @config.in_music_channel()
    @app_commands.describe(percent="Volume percentage (0–100)")
    async def volume(
        self,
        interaction: discord.Interaction,
        percent: app_commands.Range[int, 0, 100],
    ):
        if not interaction.guild:
            await interaction.response.send_message(
                "Use this command in a server.",
                ephemeral=True,
            )
            return
        self.music.set_volume(interaction.guild, percent)
        await interaction.response.send_message(
            embed=_dark_embed(description=f"🔊 Volume set to **{percent}%**.")
        )

    @app_commands.command(
        name="stop",
        description="Stop music, clear the queue, and disconnect Aoi",
    )
    @config.in_music_channel()
    async def stop(self, interaction: discord.Interaction):
        if not interaction.guild:
            await interaction.response.send_message(
                "Use this command in a server.",
                ephemeral=True,
            )
            return
        await self.music.stop(interaction.guild)
        await interaction.response.send_message(
            embed=_dark_embed(
                description="⏹️ Music stopped, queue cleared, and Aoi disconnected."
            )
        )

    # ==========================================
    # ERROR HANDLERS
    # ==========================================

    def _wrong_channel_msg(self) -> str:
        if config.MUSIC_CHANNEL_ID != 0:
            return f"❌ Please use music commands in <#{config.MUSIC_CHANNEL_ID}> or inside a Voice Channel's text chat."
        return "❌ Please use music commands in the designated music channel or inside a Voice Channel's text chat."

    async def cog_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ):
        if isinstance(error, app_commands.CheckFailure):
            await interaction.response.send_message(
                self._wrong_channel_msg(),
                ephemeral=True,
            )
        else:
            raise error

    async def cog_command_error(
        self,
        ctx: commands.Context,
        error: commands.CommandError,
    ):
        if isinstance(error, commands.CheckFailure):
            await ctx.send(self._wrong_channel_msg(), delete_after=10)
        elif isinstance(error, commands.MissingRequiredArgument):
            await ctx.send("⚠️ Usage: `+p <song name or YouTube URL>`", delete_after=10)
        else:
            raise error


async def setup(bot: commands.Bot):
    await bot.add_cog(MusicCog(bot))