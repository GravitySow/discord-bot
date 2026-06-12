import discord
from discord.ext import commands
from discord import app_commands
import asyncio
import yt_dlp
import random
import audioop
import os
import re
import aiohttp
from collections import deque
from pathlib import Path
from dotenv import load_dotenv  # [FIX Minor-8] ใช้ .env แทน hardcode token

# ==================== CONFIG ====================
load_dotenv()

from ai_semantic import (
    add_song,
    semantic_search,
    init_db,
    list_playlists,
    load_playlist,
    save_playlist,
)

TOKEN = os.getenv("DISCORD_TOKEN", "")
SPOTIFY_CLIENT_ID     = os.getenv("SPOTIFY_CLIENT_ID", "")
SPOTIFY_CLIENT_SECRET = os.getenv("SPOTIFY_CLIENT_SECRET", "")
GROQ_API_KEY          = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL            = os.getenv("GROQ_MODEL", "mixtral-8x7b-32768")

SONGS_DIR = Path(__file__).parent / "songs"
DEFAULT_SONGS_FILE = "base.txt"
init_db(SONGS_DIR)

CROSSFADE_STEPS = 50

# [FIX Minor-10] Semaphore ป้องกัน yt-dlp ถูก rate limit เมื่อหลาย guild ใช้พร้อมกัน
YDL_SEMAPHORE = asyncio.Semaphore(3)

# ==================== SETUP ====================
intents = discord.Intents.default()
intents.message_content = True
intents.voice_states = True

bot = commands.Bot(command_prefix="!", intents=intents)

# ==================== YT-DLP OPTIONS ====================
YDL_OPTS_SEARCH = {
    "format": "bestaudio/best",
    "quiet": True,
    "noplaylist": True,
    "default_search": "ytsearch1",
    "extract_flat": False,
    "cookiefile": "cookies.txt",
    "sleep_interval_requests": 1,
    "sleep_interval": 1,
    "max_sleep_interval": 3,
}

YDL_OPTS_PLAYLIST = {
    "format": "bestaudio/best",
    "quiet": True,
    "extract_flat": "in_playlist",
    "noplaylist": False,
    "ignoreerrors": True,
}

YDL_OPTS_SINGLE = {
    "format": "bestaudio/best",
    "quiet": True,
    "noplaylist": True,
}

FFMPEG_OPTIONS = {
    "before_options": "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
    "options": "-vn",
}

MOOD_SEARCHES = {
    "sad": [
        "sad thai songs",
        "sad lofi",
    ],
    "chill": [
        "chill lofi",
        "coffee music",
    ],
    "happy": [
        "happy pop songs",
        "upbeat songs",
    ],
    "anime": [
        "anime opening",
        "anime chill mix",
    ],
}

# ==================== SONGS DIRECTORY HELPERS ====================
def normalize_playlist_name(name: str) -> str:
    name = name.strip()
    if not name.endswith(".txt"):
        name += ".txt"
    return name


def load_songs_file(filename: str) -> list[str]:
    filename = normalize_playlist_name(filename)
    songs = []
    try:
        songs = load_playlist(filename)
    except Exception as e:
        print(f"[DB LOAD PLAYLIST ERROR] {e}")

    if songs:
        return songs

    filepath = SONGS_DIR / filename
    if not filepath.exists():
        return []

    lines = filepath.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip()]


def list_song_files() -> list[str]:
    file_names = []
    try:
        file_names = list_playlists()
    except Exception as e:
        print(f"[DB LIST PLAYLISTS ERROR] {e}")

    if SONGS_DIR.exists():
        file_names.extend(f.name for f in SONGS_DIR.glob("*.txt"))

    return sorted(set(file_names))


def get_next_random_song(state, songs_list):
    if not state["random_pool"]:
        pool = songs_list[:]
        random.shuffle(pool)
        state["random_pool"] = pool
    return state["random_pool"].pop(0)


async def auto_fill_random24hr(guild_id):
    state = get_state(guild_id)

    if not state["random24hr"]:
        return

    if len(state["queue"]) >= 3:
        return

    songs_list = load_songs_file(state["songs_file"])
    if not songs_list:
        return

    while len(state["queue"]) < 3:
        picked = get_next_random_song(state, songs_list)
        song = await search_youtube(picked)
        if song:
            state["queue"].append(song)


def parse_time(time_str: str):
    parts = time_str.split(":")
    if len(parts) == 1:
        return int(parts[0])
    if len(parts) == 2:
        return int(parts[0]) * 60 + int(parts[1])
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    return 0

USE_SEMANTIC_CHANCE = 0.7

async def fetch_related_song(song, radio_history=None):
    try:

        # =========================
        # SEMANTIC MODE
        # =========================

        if random.random() < USE_SEMANTIC_CHANCE:

            results = semantic_search(
                song["title"],
                limit=10
            )

            filtered = [
                s for s in results
                if s["title"] != song["title"]
            ]

            if radio_history:
                history_set = set(radio_history)

                filtered = [
                    s for s in filtered
                    if s["title"] not in history_set
                ]

            if filtered:
                picked = random.choice(filtered)

                yt_song = await search_youtube(
                    picked["title"]
                )

                if yt_song:
                    print(
                        "[AI] semantic recommendation"
                    )

                    return yt_song

        # =========================
        # FALLBACK YOUTUBE
        # =========================

        query = f"ytsearch5:{song['title']}"

        loop = asyncio.get_event_loop()

        def _run():
            with yt_dlp.YoutubeDL(YDL_OPTS_SEARCH) as ydl:
                try:
                    info = ydl.extract_info(
                        query,
                        download=False
                    )

                    entries = info.get(
                        "entries",
                        []
                    )

                    results = []

                    for entry in entries:
                        if not entry:
                            continue

                        results.append(
                            _build_song(entry)
                        )

                    return results

                except Exception as e:
                    print(
                        f"[RELATED ERROR] {e}"
                    )

                    return []

        results = await loop.run_in_executor(
            None,
            _run
        )

        if not results:
            return None

        filtered = [
            s for s in results
            if s["title"] != song["title"]
        ]

        if radio_history:
            history_set = set(radio_history)

            filtered = [
                s for s in filtered
                if s.get("webpage_url") not in history_set
                and s.get("title") not in history_set
            ]

        if not filtered:
            return None

        print("[AI] youtube fallback")

        return random.choice(filtered)

    except Exception as e:
        print(f"[RELATED ERROR] {e}")
        return None


async def preload_next_song(guild_id):
    state = get_state(guild_id)

    if not state["queue"]:
        return

    next_song = state["queue"][0]

    try:
        song = await resolve_song(next_song)
        if not song:
            return

        source = discord.FFmpegPCMAudio(song["url"], **FFMPEG_OPTIONS)
        state["preloaded_source"] = source
        state["preloaded_song"] = song
        print(f"[PRELOAD] {song['title']}")
    except Exception as e:
        print(f"[PRELOAD ERROR] {e}")


def _is_duplicate(song: dict, state: dict) -> bool:
    """เช็คว่าเพลงนี้เคยเล่นใน radio_history หรืออยู่ใน queue แล้วหรือไม่"""
    url = song.get("webpage_url", "")
    title = song.get("title", "")

    # เช็ค history
    for h in state["radio_history"]:
        if h == url or h == title:
            return True

    # เช็ค queue ที่รออยู่
    for q in state["queue"]:
        if q.get("webpage_url") == url or q.get("title") == title:
            return True

    return False


async def auto_fill_radio(guild_id: int):
    state = get_state(guild_id)

    if not state["radio_mode"]:
        return

    if len(state["queue"]) >= 3:
        return

    songs = []

    mood = state.get("mood_mode")
    if mood and mood in MOOD_SEARCHES:
        # ลอง query หลายๆ ตัวเพื่อเพิ่มโอกาสได้เพลงไม่ซ้ำ
        tried = set()
        for _ in range(3):
            query = random.choice(MOOD_SEARCHES[mood])
            if query in tried:
                continue
            tried.add(query)
            song = await search_youtube(query)
            if song and not _is_duplicate(song, state):
                songs.append(song)
                break

    if state["current"]:
        try:
            related = await fetch_related_song(state["current"], state["radio_history"])
            if related and not _is_duplicate(related, state):
                songs.append(related)
        except Exception:
            pass

    songs_list = load_songs_file(state["songs_file"])
    if songs_list:
        # สุ่มจนได้เพลงที่ไม่ซ้ำ (max 10 ครั้ง)
        pool = songs_list[:]
        random.shuffle(pool)
        for picked in pool[:10]:
            song = await search_youtube(picked)
            if song and not _is_duplicate(song, state):
                songs.append(song)
                break

    if not songs:
        for fallback in ["lofi mix", "chill music", "relaxing beats"]:
            song = await search_youtube(fallback)
            if song and not _is_duplicate(song, state):
                songs.append(song)
                break

    for s in songs:
        if s and len(state["queue"]) < 3:
            state["queue"].append(s)

def generate_tags(title: str) -> list[str]:
    """สร้าง tags อัตโนมัติจากชื่อเพลง"""
    t = title.lower()
    tags = []
    if "anime" in t:
        tags.append("anime")
    if "lofi" in t or "lo-fi" in t:
        tags.append("chill")
    if "night" in t:
        tags.append("night drive")
    if "sad" in t:
        tags.append("sad")
    if "happy" in t or "upbeat" in t:
        tags.append("happy")
    if "chill" in t or "coffee" in t:
        tags.append("chill")
    if "thai" in t or "ไทย" in t:
        tags.append("thai")
    return list(set(tags))


def get_db_song_candidates(query: str, limit: int = 8) -> list[dict]:
    try:
        return semantic_search(query, limit=limit)
    except Exception as e:
        print(f"[DB SEMANTIC CHAT ERROR] {e}")
        return []


def build_chat_prompt(message: str, db_candidates: list[dict]) -> str:
    if not db_candidates:
        return message

    candidate_lines = []
    for index, song in enumerate(db_candidates, start=1):
        title = song.get("title", "").strip()
        artist = song.get("artist", "").strip()
        if not title:
            continue
        label = f"{title} - {artist}" if artist else title
        candidate_lines.append(f"{index}. {label}")

    if not candidate_lines:
        return message

    return (
        f"{message}\n\n"
        "เพลงที่เจอจาก DB ที่ควรเลือกก่อน:\n"
        + "\n".join(candidate_lines)
        + "\n\nถ้าผู้ใช้ต้องการเปิดเพลง ให้เลือกเพลงจาก DB ด้านบนก่อน "
        "และใส่ชื่อเพลงที่จะเปิดในรูปแบบ [ชื่อเพลง] เท่านั้น"
    )


def resolve_db_candidate_title(song_query: str, db_candidates: list[dict]) -> str:
    normalized_query = song_query.casefold().strip()
    if not normalized_query:
        return song_query

    for song in db_candidates:
        title = song.get("title", "").strip()
        artist = song.get("artist", "").strip()
        if not title:
            continue

        labels = [title]
        if artist:
            labels.append(f"{title} - {artist}")

        for label in labels:
            normalized_label = label.casefold().strip()
            if normalized_query == normalized_label:
                return title

    return song_query

# ==================== STATE ====================
guild_states = {}


def get_state(guild_id):
    defaults = {
        "queue": deque(),
        "voice_client": None,
        "current": None,

        "crossfade": False,
        "crossfade_seconds": 5,

        "volume": 1.0,

        "songs_file": DEFAULT_SONGS_FILE,

        # crossfade
        "cf_task": None,
        # [FIX Minor-7] ลบ cf_lock ออกเพราะไม่ได้ใช้จริง
        "cf_active": False,

        # loop
        "loop_mode": "off",

        # auto random
        "random24hr": False,
        "random_pool": [],

        # auto disconnect
        "disconnect_task": None,

        "song_start_time": 0,
        "paused_at": 0,
        "pause_total": 0,
        "autoplay": False,
        "preloaded_source": None,
        "preloaded_song": None,
        "mood_mode": None,
        "text_channel": None,
        "ai_dj": True,
        "radio_mode": False,
        "radio_seed": None,
        "radio_history": deque(maxlen=50),
        "manual_stop": False,
        "play_lock": asyncio.Lock(),
    }

    if guild_id not in guild_states:
        guild_states[guild_id] = defaults.copy()

    state = guild_states[guild_id]

    for key, value in defaults.items():
        if key not in state:
            state[key] = value

    return state


# ==================== YOUTUBE HELPERS ====================
async def search_youtube(query: str) -> dict | None:
    loop = asyncio.get_event_loop()

    # [FIX Minor-10] ใช้ semaphore ป้องกัน rate limit
    async with YDL_SEMAPHORE:
        def _run():
            with yt_dlp.YoutubeDL(YDL_OPTS_SEARCH) as ydl:
                try:
                    info = ydl.extract_info(query, download=False)
                    if "entries" in info:
                        info = info["entries"][0]
                    return _build_song(info)
                except Exception as e:
                    print(f"[ERROR] search_youtube: {e}")
                    return None

        return await loop.run_in_executor(None, _run)


async def fetch_stream_url(webpage_url: str) -> str | None:
    loop = asyncio.get_event_loop()

    async with YDL_SEMAPHORE:  # [FIX Minor-10] semaphore ครอบทุก yt-dlp call
        def _run():
            opts = {**YDL_OPTS_SINGLE, "quiet": False}
            with yt_dlp.YoutubeDL(opts) as ydl:
                try:
                    info = ydl.extract_info(webpage_url, download=False)
                    if not info:
                        return None
                    if "entries" in info:
                        info = info["entries"][0]
                    stream_url = info.get("url")
                    if not stream_url:
                        for fmt in (info.get("formats") or []):
                            if fmt.get("url") and fmt.get("acodec") != "none":
                                stream_url = fmt["url"]
                                break
                    print(f"[INFO] fetch_stream_url: {'OK' if stream_url else 'FAILED'} — {webpage_url}")
                    return stream_url
                except Exception as e:
                    print(f"[ERROR] fetch_stream_url: {e}")
                    return None

        return await loop.run_in_executor(None, _run)


async def fetch_playlist(url: str) -> list[dict]:
    loop = asyncio.get_event_loop()

    def _run():
        with yt_dlp.YoutubeDL(YDL_OPTS_PLAYLIST) as ydl:
            try:
                info = ydl.extract_info(url, download=False)
                if not info:
                    print("[ERROR] fetch_playlist: yt-dlp returned None")
                    return []

                entries = info.get("entries") or []
                if entries and isinstance(entries[0], dict) and "entries" in entries[0]:
                    entries = entries[0]["entries"]

                entries = entries[:100]

                songs = []
                for entry in entries:
                    if not entry or not isinstance(entry, dict):
                        continue

                    video_id = entry.get("id") or entry.get("video_id")
                    webpage_url = (
                        entry.get("webpage_url")
                        or entry.get("url")
                        or (f"https://www.youtube.com/watch?v={video_id}" if video_id else None)
                    )
                    if not webpage_url:
                        continue

                    songs.append({
                        "title": entry.get("title") or entry.get("fulltitle") or "Unknown",
                        "url": None,
                        "webpage_url": webpage_url,
                        "duration": entry.get("duration", 0),
                        "thumbnail": entry.get("thumbnail") or "",
                        "lazy": True,
                    })

                print(f"[INFO] fetch_playlist: พบ {len(songs)} เพลง")
                return songs

            except Exception as e:
                print(f"[ERROR] fetch_playlist: {e}")
                return []

    return await loop.run_in_executor(None, _run)


def _build_song(info: dict) -> dict:
    return {
        "title": info.get("title", "Unknown"),
        "url": info.get("url"),
        "webpage_url": info.get("webpage_url", ""),
        "duration": info.get("duration", 0),
        "thumbnail": info.get("thumbnail", ""),
        "lazy": False,
    }


def is_playlist_url(url: str) -> bool:
    return url.startswith("http") and ("playlist" in url or "list=" in url)


def format_duration(seconds) -> str:
    # [FIX Minor-9] เช็ค None แยกออกจาก 0 เพื่อให้ 0:00 แสดงได้ถูกต้อง
    if seconds is None:
        return "??:??"
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h:02}:{m:02}:{s:02}" if h else f"{m:02}:{s:02}"


def create_progress_bar(current, total, size=12):
    if total <= 0:
        return "◉────────────"

    ratio = max(0, min(current / total, 1))
    pos = int(ratio * size)
    bar = ""
    for i in range(size):
        if i == pos:
            bar += "◉"
        else:
            bar += "─"
    return bar


def get_current_playback_time(state):
    if not state["current"]:
        return 0

    now = asyncio.get_event_loop().time()
    elapsed = now - state["song_start_time"] - state["pause_total"]

    if state["paused_at"]:
        elapsed -= (now - state["paused_at"])

    return max(0, int(elapsed))


async def get_mood_song(mood):
    searches = MOOD_SEARCHES.get(mood)
    if not searches:
        return None
    query = random.choice(searches)
    return await search_youtube(query)


# ==================== SPOTIFY HELPERS ====================

def parse_spotify_url(url: str) -> tuple[str, str] | tuple[None, None]:
    """แยกประเภทและ ID จาก Spotify URL
    รองรับ: track, album, playlist
    คืน (type, id) หรือ (None, None)
    """
    pattern = r"spotify\.com/(track|album|playlist)/([A-Za-z0-9]+)"
    m = re.search(pattern, url)
    if m:
        return m.group(1), m.group(2)
    # รองรับ spotify:track:ID format ด้วย
    pattern2 = r"spotify:(track|album|playlist):([A-Za-z0-9]+)"
    m2 = re.search(pattern2, url)
    if m2:
        return m2.group(1), m2.group(2)
    return None, None


def is_spotify_url(url: str) -> bool:
    sp_type, _ = parse_spotify_url(url)
    return sp_type is not None


_spotify_token: dict = {"access_token": None, "expires_at": 0}


async def get_spotify_token() -> str | None:
    """ขอ access token แบบ Client Credentials (ไม่ต้อง login)"""
    import time
    import base64
    import aiohttp

    if not SPOTIFY_CLIENT_ID or not SPOTIFY_CLIENT_SECRET:
        print("[SPOTIFY] ไม่ได้ตั้งค่า SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET")
        return None

    # ใช้ token เดิมถ้ายังไม่หมดอายุ
    if _spotify_token["access_token"] and time.time() < _spotify_token["expires_at"] - 30:
        return _spotify_token["access_token"]

    creds = base64.b64encode(f"{SPOTIFY_CLIENT_ID}:{SPOTIFY_CLIENT_SECRET}".encode()).decode()

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                "https://accounts.spotify.com/api/token",
                headers={"Authorization": f"Basic {creds}"},
                data={"grant_type": "client_credentials"},
            ) as resp:
                if resp.status != 200:
                    print(f"[SPOTIFY TOKEN ERROR] status {resp.status}")
                    return None
                data = await resp.json()
                _spotify_token["access_token"] = data["access_token"]
                _spotify_token["expires_at"] = time.time() + data["expires_in"]
                return _spotify_token["access_token"]
    except Exception as e:
        print(f"[SPOTIFY TOKEN ERROR] {e}")
        return None


async def fetch_spotify_track(track_id: str) -> dict | None:
    """ดึงข้อมูล track เดียวจาก Spotify แล้วค้นหาบน YouTube"""
    import aiohttp

    token = await get_spotify_token()
    if not token:
        return None

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"https://api.spotify.com/v1/tracks/{track_id}",
                headers={"Authorization": f"Bearer {token}"},
            ) as resp:
                if resp.status != 200:
                    print(f"[SPOTIFY TRACK ERROR] status {resp.status}")
                    return None
                data = await resp.json()

        artists = ", ".join(a["name"] for a in data.get("artists", []))
        title   = data.get("name", "Unknown")
        query   = f"{artists} - {title}"

        song = await search_youtube(query)
        if song:
            # แนบ thumbnail ของ Spotify ถ้า YouTube ไม่มี
            if not song.get("thumbnail"):
                images = data.get("album", {}).get("images", [])
                if images:
                    song["thumbnail"] = images[0]["url"]
        return song

    except Exception as e:
        print(f"[SPOTIFY TRACK ERROR] {e}")
        return None


async def fetch_spotify_collection(sp_type: str, collection_id: str) -> list[dict]:
    """ดึงรายการเพลงจาก Spotify album หรือ playlist แล้วสร้าง lazy song list"""
    import aiohttp

    token = await get_spotify_token()
    if not token:
        return []

    songs = []

    try:
        async with aiohttp.ClientSession() as session:
            if sp_type == "album":
                url   = f"https://api.spotify.com/v1/albums/{collection_id}/tracks?limit=50"
                album_resp = await session.get(
                    f"https://api.spotify.com/v1/albums/{collection_id}",
                    headers={"Authorization": f"Bearer {token}"},
                )
                album_data = await album_resp.json()
                album_name      = album_data.get("name", "Unknown Album")
                album_thumbnail = (album_data.get("images") or [{}])[0].get("url", "")
            else:
                url        = f"https://api.spotify.com/v1/playlists/{collection_id}/tracks?limit=100"
                album_name = ""
                album_thumbnail = ""

            # paginate
            while url:
                async with session.get(
                    url,
                    headers={"Authorization": f"Bearer {token}"},
                ) as resp:
                    if resp.status != 200:
                        print(f"[SPOTIFY COLLECTION ERROR] status {resp.status}")
                        break
                    data = await resp.json()

                items = data.get("items", [])
                for item in items:
                    track = item.get("track") if sp_type == "playlist" else item
                    if not track or track.get("is_local"):
                        continue
                    artists = ", ".join(a["name"] for a in track.get("artists", []))
                    title   = track.get("name", "Unknown")
                    duration_ms = track.get("duration_ms", 0)

                    images = track.get("album", {}).get("images") or []
                    thumbnail = images[0]["url"] if images else album_thumbnail

                    songs.append({
                        "title":       f"{artists} - {title}",
                        "url":         None,
                        "webpage_url": track.get("external_urls", {}).get("spotify", ""),
                        "duration":    duration_ms // 1000,
                        "thumbnail":   thumbnail,
                        "lazy":        True,
                        "spotify_query": f"{artists} - {title}",  # ใช้ตอน resolve
                    })

                url = data.get("next")  # next page

        print(f"[SPOTIFY] {sp_type} '{album_name}' พบ {len(songs)} เพลง")
        return songs

    except Exception as e:
        print(f"[SPOTIFY COLLECTION ERROR] {e}")
        return []


async def query_gemini(prompt: str) -> str | None:
    if not GROQ_API_KEY:
        print("[GROQ] API key is not configured")
        return None

    url = "https://api.groq.com/openai/v1/chat/completions"
    payload = {
        "model": GROQ_MODEL,
        "messages": [
            {
                "role": "system",
                "content": "คุณคือบอทเปิดเพลง ชื่อหน้ากากทุเรียน เป็นคนนิสัยกวนตีน เป็นกันเอง ตอบแบบเฮฮา พูดภาษาไทยใช้อิโมจิได้ แต่ไม่ต้องใช้เยอะ และสามารถเปิดเพลงได้ด้วย ส่งมาแบบ [ชื่อเพลง]"
            },
            {
                "role": "user",
                "content": prompt
            }
        ],

    }
        # "max_tokens": 512,
        # "temperature": 0.7,
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                url,
                headers={
                    "Authorization": f"Bearer {GROQ_API_KEY}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=60,
            ) as resp:
                if resp.status != 200:
                    text = await resp.text()
                    print(f"[GROQ ERROR] status={resp.status} body={text}")
                    return None
                data = await resp.json()

        choices = data.get("choices") or []
        if not choices:
            return None

        first = choices[0]
        message = first.get("message") or {}
        response_text = message.get("content", "").strip()

        return response_text if response_text else None
    except Exception as e:
        print(f"[GROQ ERROR] {e}")
        return None


# ==================== AUDIO SOURCES ====================

class FadeAudioSource(discord.AudioSource):
    def __init__(self, source: discord.AudioSource, volume: float = 1.0):
        self._source = source
        self.volume = volume
        self.done = False

    def read(self) -> bytes:
        data = self._source.read()
        if not data:
            self.done = True
            return b""
        return audioop.mul(data, 2, max(0.0, min(self.volume, 2.0)))

    def is_opus(self) -> bool:
        return False

    def cleanup(self):
        # [FIX Critical-2] ใช้แค่ cleanup() มาตรฐาน ไม่แตะ _process โดยตรง
        try:
            self._source.cleanup()
        except Exception as e:
            print(f"[CLEANUP ERROR] {e}")


class CrossfadeMixSource(discord.AudioSource):
    SAMPLE_WIDTH = 2
    CHANNELS = 2
    FRAME_SIZE = 3840

    def __init__(self, source_a: FadeAudioSource, source_b: FadeAudioSource,
                 cf_seconds: float, target_volume: float = 1.0):
        self.source_a = source_a
        self.source_b = source_b
        self.cf_seconds = cf_seconds
        self.target_volume = target_volume
        self.total_frames = int(cf_seconds * 50)
        self.frame_count = 0
        self.cf_done = False

    def read(self) -> bytes:
        if not self.cf_done:
            progress = self.frame_count / max(self.total_frames, 1)
            progress = min(progress, 1.0)

            vol_a = self.target_volume * (1.0 - progress)
            vol_b = self.target_volume * progress

            data_a = self.source_a._source.read() if self.source_a else b""
            data_b = self.source_b._source.read()

            self.frame_count += 1

            if self.frame_count >= self.total_frames:
                self.cf_done = True
                if self.source_a:
                    self.source_a.cleanup()
                    self.source_a = None  # [FIX Logic-5] ป้องกัน read หลัง cleanup

            if not data_a and not data_b:
                return b""
            if not data_a:
                return audioop.mul(data_b, self.SAMPLE_WIDTH, max(0.0, min(vol_b, 2.0)))
            if not data_b:
                self.cf_done = True
                if self.source_a:
                    self.source_a.cleanup()
                    self.source_a = None  # [FIX Logic-5]
                return b""

            data_a_vol = audioop.mul(data_a, self.SAMPLE_WIDTH, max(0.0, min(vol_a, 2.0)))
            data_b_vol = audioop.mul(data_b, self.SAMPLE_WIDTH, max(0.0, min(vol_b, 2.0)))

            if len(data_a_vol) != len(data_b_vol):
                min_len = min(len(data_a_vol), len(data_b_vol))
                data_a_vol = data_a_vol[:min_len]
                data_b_vol = data_b_vol[:min_len]

            return audioop.add(data_a_vol, data_b_vol, self.SAMPLE_WIDTH)

        # หลัง crossfade จบ: เล่นแค่ source_b
        data = self.source_b._source.read()
        if not data:
            return b""
        return audioop.mul(data, self.SAMPLE_WIDTH, max(0.0, min(self.target_volume, 2.0)))

    def is_opus(self) -> bool:
        return False

    def cleanup(self):
        try:
            self.source_b.cleanup()
        except Exception:
            pass


# ==================== UI COMPONENTS ====================

class MusicControlView(discord.ui.View):
    def __init__(self, guild_id: int):
        super().__init__(timeout=None)
        self.guild_id = guild_id

    @discord.ui.button(label="⏯️ Play/Pause", style=discord.ButtonStyle.primary)
    async def play_pause(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = get_state(self.guild_id)
        vc = state["voice_client"]

        if not vc:
            await interaction.response.send_message("❌ บอทไม่ได้อยู่ในห้องเสียง", ephemeral=True)
            return

        if vc.is_paused():
            vc.resume()
            if state["paused_at"]:
                state["pause_total"] += asyncio.get_event_loop().time() - state["paused_at"]
            state["paused_at"] = 0
            await interaction.response.send_message("▶️ เล่นเพลงต่อแล้ว", ephemeral=True)
        elif vc.is_playing():
            vc.pause()
            state["paused_at"] = asyncio.get_event_loop().time()
            await interaction.response.send_message("⏸️ หยุดเพลงชั่วคราวแล้ว", ephemeral=True)
        else:
            await interaction.response.send_message("❌ ไม่มีเพลงกำลังเล่น", ephemeral=True)

    @discord.ui.button(label="⏭️ Skip", style=discord.ButtonStyle.secondary)
    async def skip(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = get_state(self.guild_id)
        vc = state["voice_client"]

        if not vc or not vc.is_connected():
            await interaction.response.send_message("❌ บอทไม่ได้อยู่ในห้องเสียง", ephemeral=True)
            return

        if not vc.is_playing() and not vc.is_paused():
            await interaction.response.send_message("❌ ไม่มีเพลงกำลังเล่น", ephemeral=True)
            return

        # radio mode: เติม queue ก่อน stop
        if state["radio_mode"] and len(state["queue"]) < 1:
            await auto_fill_radio(self.guild_id)

        if state["random24hr"] and len(state["queue"]) < 1:
            await auto_fill_random24hr(self.guild_id)

        state["manual_stop"] = True
        vc.stop()
        asyncio.create_task(play_next(self.guild_id))

        await interaction.response.send_message("⏭️ ข้ามเพลงแล้ว", ephemeral=True)

    @discord.ui.button(label="⏹️ Stop", style=discord.ButtonStyle.danger)
    async def stop(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = get_state(self.guild_id)
        vc = state["voice_client"]

        if not vc:
            await interaction.response.send_message("❌ บอทไม่ได้อยู่ในห้องเสียง", ephemeral=True)
            return

        state["queue"].clear()
        state["current"] = None
        state["loop_mode"] = "off"
        state["random24hr"] = False
        state["random_pool"] = []
        state["mood_mode"] = None
        state["preloaded_song"] = None
        state["preloaded_source"] = None
        state["cf_active"] = False

        cf_task = state.get("cf_task")
        if cf_task and not cf_task.done():
            cf_task.cancel()
        state["cf_task"] = None

        if vc.is_playing() or vc.is_paused():
            state["manual_stop"] = True
            vc.stop()

        await interaction.response.send_message("⏹️ หยุดเพลงและล้าง Queue แล้ว", ephemeral=True)

    @discord.ui.button(label="🔀 Shuffle", style=discord.ButtonStyle.secondary)
    async def shuffle(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = get_state(self.guild_id)

        if len(state["queue"]) < 2:
            await interaction.response.send_message("❌ เพลงใน Queue น้อยเกินไป", ephemeral=True)
            return

        queue_list = list(state["queue"])
        random.shuffle(queue_list)
        state["queue"] = deque(queue_list)
        await interaction.response.send_message("🔀 สุ่ม Queue แล้ว", ephemeral=True)

    @discord.ui.button(label="🔁 Loop", style=discord.ButtonStyle.secondary)
    async def loop_toggle(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = get_state(self.guild_id)
        modes = ["off", "song", "queue"]
        current = modes.index(state["loop_mode"]) if state["loop_mode"] in modes else 0
        next_mode = modes[(current + 1) % len(modes)]
        state["loop_mode"] = next_mode

        texts = {
            "off": "🔁 ปิด Loop แล้ว",
            "song": "🔂 Loop เพลงปัจจุบัน",
            "queue": "🔁 Loop ทั้ง Queue",
        }
        await interaction.response.send_message(texts[next_mode], ephemeral=True)


# ==================== PLAYER ====================
async def resolve_song(song: dict) -> dict | None:
    if song.get("lazy") and not song.get("url"):
        # Spotify lazy song → ค้นหาบน YouTube แทนการ fetch stream โดยตรง
        if song.get("spotify_query"):
            yt_song = await search_youtube(song["spotify_query"])
            if not yt_song:
                return None
            # คัดลอก url และ webpage_url จาก YouTube แต่เก็บ title/thumbnail ของ Spotify ไว้
            song["url"]         = yt_song["url"]
            song["webpage_url"] = yt_song["webpage_url"]
            song["lazy"]        = False
            if not song.get("thumbnail") and yt_song.get("thumbnail"):
                song["thumbnail"] = yt_song["thumbnail"]
        else:
            url = await fetch_stream_url(song["webpage_url"])
            if not url:
                return None
            song["url"]  = url
            song["lazy"] = False
    return song


async def play_next(guild_id: int):
    state = get_state(guild_id)

    # [FIX Critical-1] ครอบ logic ทั้งหมดไว้ใน play_lock เพื่อป้องกัน play_next ซ้อนกัน
    async with state["play_lock"]:

        vc: discord.VoiceClient | None = state["voice_client"]

        if not vc or not vc.is_connected():
            return

        # [FIX Logic-4] เช็ค is_playing ก่อน ป้องกัน double play
        if vc.is_playing():
            return

        try:
            # =====================================================
            # หาเพลงถัดไป
            # =====================================================
            while True:
                if not state["queue"]:
                    if state["autoplay"] and state["current"]:
                        related = await fetch_related_song(state["current"])
                        if related:
                            state["queue"].append(related)

                    if state["radio_mode"]:
                        await auto_fill_radio(guild_id)

                    if state["random24hr"]:
                        await auto_fill_random24hr(guild_id)

                    if state["mood_mode"] and not state["queue"]:
                        while len(state["queue"]) < 3:
                            mood_song = await get_mood_song(state["mood_mode"])
                            if mood_song:
                                state["queue"].append(mood_song)

                    if not state["queue"]:
                        state["current"] = None
                        return

                loop_mode = state["loop_mode"]

                if loop_mode == "song" and state["current"]:
                    song = dict(state["current"])
                else:
                    song = state["queue"].popleft()
                    if loop_mode == "queue":
                        state["queue"].append(dict(song))

                song = await resolve_song(song)
                if song:
                    break
                print("[WARN] resolve failed, skipping...")

            # =====================================================
            # update state
            # =====================================================
            state["current"] = song
            state["song_start_time"] = asyncio.get_event_loop().time()
            state["paused_at"] = 0

            # บันทึก history เพื่อกันเพลงซ้ำใน radio mode
            if state["radio_mode"]:
                url = song.get("webpage_url", "")
                title = song.get("title", "")
                if url:
                    state["radio_history"].append(url)
                if title:
                    state["radio_history"].append(title)
            state["pause_total"] = 0

            # =====================================================
            # preload source
            # =====================================================
            if (
                state.get("preloaded_song")
                and state["preloaded_song"]["webpage_url"] == song["webpage_url"]
            ):
                raw = state["preloaded_source"]
                state["preloaded_song"] = None
                state["preloaded_source"] = None
            else:
                raw = discord.FFmpegPCMAudio(song["url"], **FFMPEG_OPTIONS)

            # =====================================================
            # CROSSFADE
            # =====================================================
            if state["crossfade"] and vc.is_playing():
                state["cf_active"] = True

                new_fade = FadeAudioSource(raw, volume=0.0)
                old_source = vc.source

                if isinstance(old_source, CrossfadeMixSource):
                    old_fade = old_source.source_b
                    old_source.cf_done = True
                else:
                    old_fade = FadeAudioSource(
                        old_source._source if hasattr(old_source, "_source") else old_source,
                        volume=state["volume"]
                    )

                mix = CrossfadeMixSource(
                    source_a=old_fade,
                    source_b=new_fade,
                    cf_seconds=state["crossfade_seconds"],
                    target_volume=state["volume"],
                )

                vc.source = mix

                async def reset_cf():
                    await asyncio.sleep(state["crossfade_seconds"])
                    state["cf_active"] = False

                asyncio.create_task(reset_cf())

            else:
                # =====================================================
                # NORMAL PLAY
                # =====================================================
                state["cf_active"] = False

                if vc.is_playing() or vc.is_paused():
                    state["manual_stop"] = True
                    vc.stop()

                fade_src = FadeAudioSource(raw, volume=state["volume"])

                def _after_play(error):
                    if error:
                        print(f"[PLAYER ERROR] {error}")

                    if state.get("manual_stop"):
                        state["manual_stop"] = False
                        return

                    # [FIX Logic-4] เช็ค is_playing ก่อนเรียก play_next เพื่อป้องกัน double play
                    current_vc = state.get("voice_client")
                    if current_vc and current_vc.is_playing():
                        return

                    asyncio.run_coroutine_threadsafe(
                        play_next(guild_id),
                        bot.loop
                    )

                vc.play(fade_src, after=_after_play)

            # =====================================================
            # preload next song
            # =====================================================
            asyncio.create_task(preload_next_song(guild_id))

            # =====================================================
            # crossfade trigger
            # =====================================================
            if state["crossfade"] and song["duration"]:
                cf_task = asyncio.create_task(
                    _schedule_crossfade_trigger(guild_id, song["duration"])
                )
                state["cf_task"] = cf_task

            # =====================================================
            # auto queue refill
            # =====================================================
            if state["random24hr"]:
                asyncio.create_task(auto_fill_random24hr(guild_id))

            if state["radio_mode"]:
                asyncio.create_task(auto_fill_radio(guild_id))

            # =====================================================
            # AI DJ
            # =====================================================
            channel = state.get("text_channel")
            if state["radio_mode"] and state["ai_dj"]:
                msgs = [
                    f"📻 Radio vibes: **{song['title']}**",
                    f"🎧 ต่อเนื่องไม่มีพัก: **{song['title']}**",
                    f"🔥 เพลงนี้เข้ากับ flow มาก: **{song['title']}**",
                ]
                try:
                    await channel.send(random.choice(msgs))
                except Exception as e:
                    print(f"[RADIO MESSAGE ERROR] {e}")

            elif state["ai_dj"] and channel:
                try:
                    current = state["current"]
                    messages = [
                        f"🎧 Now playing: **{current['title']}**",
                        f"🔥 ต่อด้วย: **{current['title']}**",
                        f"✨ เพลงถัดไปมาแล้ว: **{current['title']}**",
                        f"🌙 ขอเชิญพบกับ: **{current['title']}**",
                        f"🎶 เพลงนี้กำลังมาแรง: **{current['title']}**",
                    ]

                    if state.get("mood_mode"):
                        mood = state["mood_mode"]
                        messages.extend([
                            f"🎭 โหมด {mood} ต่อด้วย: **{current['title']}**",
                            f"💫 คืนนี้ขอเพลงแนว {mood} ต่อเนื่องนะ",
                        ])

                    await channel.send(random.choice(messages))
                except Exception as e:
                    print(f"[AI DJ ERROR] {e}")

        except Exception as e:
            print(f"[ERROR] play_next: {e}")
            import traceback
            traceback.print_exc()
            await asyncio.sleep(1)
            asyncio.create_task(play_next(guild_id))


async def _schedule_crossfade_trigger(guild_id: int, song_duration: int):
    state = get_state(guild_id)
    cf_sec = state["crossfade_seconds"]
    wait = max(0, song_duration - cf_sec - 1)
    await asyncio.sleep(wait)

    if not state["crossfade"] or not state["queue"]:
        return

    vc = state["voice_client"]
    if not vc or not vc.is_playing():
        return

    await play_next(guild_id)


# ==================== VOICE HELPER ====================
async def ensure_voice(interaction: discord.Interaction) -> bool:
    if not interaction.user.voice or not interaction.user.voice.channel:
        await interaction.followup.send("❌ กรุณาเข้าห้องเสียงก่อนนะครับ!")
        return False

    voice_channel = interaction.user.voice.channel
    state = get_state(interaction.guild_id)
    vc = interaction.guild.voice_client if interaction.guild else None

    if vc and vc.is_connected():
        state["voice_client"] = vc
        if vc.channel != voice_channel:
            await vc.move_to(voice_channel)
    else:
        try:
            vc = await voice_channel.connect()
        except discord.ClientException:
            vc = interaction.guild.voice_client if interaction.guild else None
            if not vc or not vc.is_connected():
                await interaction.followup.send("❌ ไม่สามารถเชื่อมห้องเสียงได้ ลองสั่งใหม่อีกครั้งนะครับ")
                return False
            if vc.channel != voice_channel:
                await vc.move_to(voice_channel)
        state["voice_client"] = vc

    return True


# ==================== EVENTS ====================
@bot.event
async def on_ready():
    print(f"✅ Bot พร้อมใช้งาน: {bot.user} (ID: {bot.user.id})")

    # โหลด WorldCup cog ครั้งเดียว
    if not bot.cogs.get("WorldCupCog"):
        try:
            await bot.load_extension("worldcup_cog")
            print("✅ WorldCup cog loaded")
        except Exception as e:
            print(f"[ERROR] WorldCup cog: {e}")

    try:
        synced = await bot.tree.sync()
        print(f"✅ Synced {len(synced)} slash command(s)")
    except Exception as e:
        print(f"[ERROR] Sync: {e}")


@bot.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    if member.bot:
        return

    if before.channel == after.channel:
        return

    voice_channel = before.channel or after.channel
    if not voice_channel:
        return

    guild = voice_channel.guild
    vc = guild.voice_client
    if not vc or not vc.is_connected():
        return

    if vc.channel != voice_channel:
        return

    human_members = [m for m in voice_channel.members if not m.bot]
    if human_members:
        return

    state = get_state(guild.id)
    state["queue"].clear()
    state["current"] = None
    state["crossfade"] = False
    state["loop_mode"] = "off"
    state["random24hr"] = False
    state["random_pool"] = []
    state["radio_mode"] = False
    state["radio_history"] = deque(maxlen=50)
    state["manual_stop"] = True

    try:
        if vc.is_playing() or vc.is_paused():
            vc.stop()
        await vc.disconnect()
    except Exception as e:
        print(f"[VOICE UPDATE DISCONNECT ERROR] {e}")
    finally:
        state["voice_client"] = None


# ==================== SLASH COMMANDS ====================

# /play
@bot.tree.command(name="play", description="เล่นเพลง / YouTube URL / Spotify track·album·playlist")
@app_commands.describe(query="ชื่อเพลง, YouTube URL, หรือ Spotify URL")
async def play(interaction: discord.Interaction, query: str):
    await interaction.response.defer(thinking=True)

    if not await ensure_voice(interaction):
        return

    state = get_state(interaction.guild_id)
    state["text_channel"] = interaction.channel

    # ========== SPOTIFY ==========
    if is_spotify_url(query):
        sp_type, sp_id = parse_spotify_url(query)

        if sp_type == "track":
            await interaction.followup.send("🎵 กำลังโหลดเพลงจาก Spotify...")
            song = await fetch_spotify_track(sp_id)

            if not song:
                await interaction.channel.send("❌ โหลดเพลงจาก Spotify ไม่ได้ กรุณาลองใหม่")
                return

            state["queue"].append(song)
            try:
                add_song(
                    title=song["title"],
                    tags=generate_tags(song["title"])
                )
            except Exception as e:
                print(f"[ADD_SONG ERROR] {e}")

            embed = discord.Embed(
                title="✅ เพิ่มเพลง Spotify เข้า Queue แล้ว!",
                description=f"[{song['title']}]({song['webpage_url']})",
                color=discord.Color.green(),
            )
            embed.add_field(name="⏱ ความยาว", value=format_duration(song["duration"]))
            embed.add_field(name="📋 ตำแหน่งใน Queue", value=str(len(state["queue"])))
            if song.get("thumbnail"):
                embed.set_thumbnail(url=song["thumbnail"])
            await interaction.channel.send(embed=embed)

        else:
            # album หรือ playlist
            label = "Album" if sp_type == "album" else "Playlist"
            await interaction.followup.send(f"📋 กำลังโหลด Spotify {label} กรุณารอสักครู่...")
            songs = await fetch_spotify_collection(sp_type, sp_id)

            if not songs:
                await interaction.channel.send(f"❌ โหลด Spotify {label} ไม่ได้ กรุณาตรวจสอบ URL")
                return

            for s in songs:
                state["queue"].append(s)
                try:
                    add_song(
                        title=s["title"],
                        tags=generate_tags(s["title"])
                    )
                except Exception as e:
                    print(f"[ADD_SONG ERROR] {e}")

            preview = "\n".join(
                f"`{i+1}.` {s['title']} `{format_duration(s['duration'])}`"
                for i, s in enumerate(songs[:5])
            )
            if len(songs) > 5:
                preview += f"\n_...และอีก {len(songs) - 5} เพลง_"

            embed = discord.Embed(
                title=f"📋 เพิ่ม Spotify {label} เข้า Queue แล้ว!",
                color=discord.Color.green()
            )
            embed.add_field(name="🎵 จำนวนเพลง", value=f"{len(songs)} เพลง", inline=True)
            embed.add_field(name="📋 Queue ทั้งหมด", value=f"{len(state['queue'])} เพลง", inline=True)
            embed.add_field(name="🎶 รายการเพลง", value=preview, inline=False)
            embed.set_footer(text="⏳ แต่ละเพลงจะถูก resolve บน YouTube ตอนเล่น")
            await interaction.channel.send(embed=embed)

    # ========== YOUTUBE PLAYLIST ==========
    elif is_playlist_url(query):
        await interaction.followup.send("📋 กำลังโหลด Playlist กรุณารอสักครู่...")
        songs = await fetch_playlist(query)

        if not songs:
            await interaction.channel.send("❌ โหลด Playlist ไม่ได้ กรุณาตรวจสอบ URL")
            return

        for s in songs:
            state["queue"].append(s)
            try:
                add_song(
                    title=s["title"],
                    tags=generate_tags(s["title"])
                )
            except Exception as e:
                print(f"[ADD_SONG ERROR] {e}")

        preview = "\n".join(
            f"`{i+1}.` {s['title']} `{format_duration(s['duration'])}`"
            for i, s in enumerate(songs[:5])
        )
        if len(songs) > 5:
            preview += f"\n_...และอีก {len(songs) - 5} เพลง_"

        embed = discord.Embed(title="📋 เพิ่ม Playlist เข้า Queue แล้ว!", color=discord.Color.green())
        embed.add_field(name="🎵 จำนวนเพลง", value=f"{len(songs)} เพลง", inline=True)
        embed.add_field(name="📋 Queue ทั้งหมด", value=f"{len(state['queue'])} เพลง", inline=True)
        embed.add_field(name="🎶 รายการเพลง", value=preview, inline=False)
        await interaction.channel.send(embed=embed)

    # ========== YOUTUBE / SEARCH ==========
    else:
        await interaction.followup.send(f"🔍 กำลังค้นหา: **{query}**...")
        song = await search_youtube(query)

        if not song:
            await interaction.channel.send("❌ ไม่พบเพลงที่ค้นหา กรุณาลองใหม่")
            return
        
        tags = generate_tags(
            song["title"]
        )

        try:
            add_song(
                title=song["title"],
                tags=tags
            )
        except Exception as e:
            print(f"[ADD_SONG ERROR] {e}")

        state["queue"].append(song)

        embed = discord.Embed(
            title="✅ เพิ่มเพลงเข้า Queue แล้ว!",
            description=f"[{song['title']}]({song['webpage_url']})",
            color=discord.Color.green(),
        )
        embed.add_field(name="⏱ ความยาว", value=format_duration(song["duration"]))
        embed.add_field(name="📋 ตำแหน่งใน Queue", value=str(len(state["queue"])))
        if song["thumbnail"]:
            embed.set_thumbnail(url=song["thumbnail"])
        await interaction.channel.send(embed=embed)

    if not state["voice_client"].is_playing() and not state["voice_client"].is_paused():
        await play_next(interaction.guild_id)


# /pause
@bot.tree.command(name="pause", description="หยุดเพลงชั่วคราว")
async def pause(interaction: discord.Interaction):
    state = get_state(interaction.guild_id)
    vc = state["voice_client"]

    if not vc or not vc.is_playing():
        await interaction.response.send_message("❌ ไม่มีเพลงกำลังเล่นอยู่")
        return

    vc.pause()
    state["paused_at"] = asyncio.get_event_loop().time()
    await interaction.response.send_message("⏸️ หยุดเพลงชั่วคราวแล้ว")


# /random
@bot.tree.command(name="random", description="สุ่มเพลงจาก playlist ของฐานข้อมูลหรือ songs/ directory")
@app_commands.describe(file="ชื่อ playlist ที่ต้องการสุ่ม เช่น kpop.txt (ถ้าไม่ระบุใช้ playlist ล่าสุด)")
async def random_song(interaction: discord.Interaction, file: str = ""):
    await interaction.response.defer(thinking=True)

    if not await ensure_voice(interaction):
        return

    state = get_state(interaction.guild_id)

    if file:
        file = normalize_playlist_name(file)
        available = list_song_files()
        if file not in available:
            file_list = "\n".join(f"• `{f}`" for f in available) if available else "ไม่มี playlist หรือไฟล์ใดเลย"
            await interaction.followup.send(
                f"❌ ไม่พบ playlist หรือไฟล์ `{file}`\n\n**รายการที่มี:**\n{file_list}"
            )
            return
        state["songs_file"] = file

    songs_list = load_songs_file(state["songs_file"])
    if not songs_list:
        await interaction.followup.send(f"❌ ไฟล์ `{state['songs_file']}` ว่างเปล่าหรือไม่มีอยู่")
        return

    picked = random.choice(songs_list)
    await interaction.followup.send(
        f"🎲 สุ่มจาก `{state['songs_file']}` ได้: **{picked}** กำลังโหลด..."
    )

    song = await search_youtube(picked)
    if not song:
        await interaction.channel.send("❌ โหลดเพลงไม่ได้ ลองสุ่มใหม่!")
        return

    state["queue"].append(song)

    embed = discord.Embed(
        title="🎲 สุ่มเพลงสำเร็จ!",
        description=f"[{song['title']}]({song['webpage_url']})",
        color=discord.Color.purple(),
    )
    embed.add_field(name="📁 จาก", value=f"`{state['songs_file']}`")
    embed.add_field(name="⏱ ความยาว", value=format_duration(song["duration"]))
    embed.add_field(name="📋 ตำแหน่งใน Queue", value=str(len(state["queue"])))
    if song["thumbnail"]:
        embed.set_thumbnail(url=song["thumbnail"])
    await interaction.channel.send(embed=embed)

    if not state["voice_client"].is_playing() and not state["voice_client"].is_paused():
        await play_next(interaction.guild_id)


# /songs
@bot.tree.command(name="songs", description="ดูรายการ playlist ทั้งหมดในฐานข้อมูลหรือ songs/ directory")
async def songs_list_cmd(interaction: discord.Interaction):
    state = get_state(interaction.guild_id)
    files = list_song_files()

    embed = discord.Embed(title="📁 Playlist ทั้งหมด", color=discord.Color.blurple())

    if not files:
        embed.description = "ไม่มีไฟล์เพลงใดเลย"
    else:
        lines = []
        for f in files:
            songs = load_songs_file(f)
            active = " ← ใช้อยู่" if f == state["songs_file"] else ""
            lines.append(f"📄 `{f}` — {len(songs)} เพลง{active}")
        embed.description = "\n".join(lines)

    embed.set_footer(text="ใช้ /random file:ชื่อ playlist เพื่อเปลี่ยน หรือ /createplaylist เพื่อสร้าง playlist ใหม่")
    await interaction.response.send_message(embed=embed)


# /crossfade
@bot.tree.command(name="crossfade", description="เปิด/ปิด Crossfade ระหว่างเพลง")
@app_commands.describe(seconds="ระยะเวลา crossfade (วินาที, 2–15, ค่าเริ่มต้น = 5)")
async def crossfade_cmd(interaction: discord.Interaction, seconds: int = 5):
    if seconds < 2 or seconds > 15:
        await interaction.response.send_message("❌ ระยะเวลา crossfade ต้องอยู่ระหว่าง 2–15 วินาที")
        return

    state = get_state(interaction.guild_id)
    state["crossfade"] = not state["crossfade"]
    state["crossfade_seconds"] = seconds

    if state["crossfade"]:
        embed = discord.Embed(
            title="🎚️ Crossfade เปิดแล้ว! 🟢",
            description=f"เพลงจะค่อยๆ fade in/out ทุก **{seconds} วินาที** ระหว่างเปลี่ยนเพลง",
            color=discord.Color.teal(),
        )
        embed.set_footer(text="ใช้ /crossfade อีกครั้งเพื่อปิด")
    else:
        embed = discord.Embed(
            title="🎚️ Crossfade ปิดแล้ว 🔴",
            description="เพลงจะเปลี่ยนแบบปกติ",
            color=discord.Color.red(),
        )

    await interaction.response.send_message(embed=embed)


# /skip
@bot.tree.command(name="skip", description="ข้ามเพลง")
@app_commands.describe(amount="จำนวนเพลงที่ต้องการ skip (ค่าเริ่มต้น = 1)")
async def skip(interaction: discord.Interaction, amount: int = 1):
    await interaction.response.defer(thinking=True)

    state = get_state(interaction.guild_id)
    vc = state["voice_client"]

    if not vc or not vc.is_connected():
        await interaction.followup.send("❌ บอทไม่ได้อยู่ในห้องเสียง!")
        return

    if not vc.is_playing() and not vc.is_paused():
        await interaction.followup.send("❌ ไม่มีเพลงกำลังเล่นอยู่!")
        return

    if amount < 1:
        await interaction.followup.send("❌ จำนวนต้องมากกว่า 0!")
        return

    # ถอด amount-1 เพลงออกจาก queue (เพลงที่ skip ไป)
    for _ in range(min(amount - 1, len(state["queue"]))):
        state["queue"].popleft()

    # radio mode: เติม queue ก่อน stop เพื่อให้เพลงถัดไปพร้อมทันที
    if state["radio_mode"] and len(state["queue"]) < 1:
        await auto_fill_radio(interaction.guild_id)

    # random24hr: เช่นกัน
    if state["random24hr"] and len(state["queue"]) < 1:
        await auto_fill_random24hr(interaction.guild_id)

    # stop แล้วให้ _after_play หรือ play_next จัดการต่อเอง
    state["manual_stop"] = True
    vc.stop()

    # เรียก play_next โดยตรงเพราะ manual_stop ทำให้ _after_play ไม่เรียกให้
    asyncio.create_task(play_next(interaction.guild_id))

    embed = discord.Embed(
        title="⏭ Skip เพลงแล้ว!",
        description=f"ข้ามไป **{amount}** เพลง",
        color=discord.Color.orange(),
    )
    q = len(state["queue"])
    embed.add_field(name="📋 เหลือใน Queue", value=f"{q} เพลง" if q else "กำลังโหลดเพลงถัดไป...")
    if state["radio_mode"]:
        embed.set_footer(text="📻 Radio mode: กำลังหาเพลงถัดไปอัตโนมัติ")
    await interaction.followup.send(embed=embed)


# /leave
@bot.tree.command(name="leave", description="ให้บอทออกจากห้องเสียง และล้าง queue")
async def leave(interaction: discord.Interaction):
    state = get_state(interaction.guild_id)
    vc = state["voice_client"]

    if not vc or not vc.is_connected():
        await interaction.response.send_message("❌ บอทไม่ได้อยู่ในห้องเสียง!")
        return

    state["queue"].clear()
    state["current"] = None
    state["crossfade"] = False
    state["loop_mode"] = "off"
    state["random24hr"] = False
    state["random_pool"] = []

    if vc.is_playing() or vc.is_paused():
        state["manual_stop"] = True
        vc.stop()

    await vc.disconnect()
    state["voice_client"] = None

    await interaction.response.send_message("👋 ออกจากห้องเสียงแล้ว และล้าง Queue เรียบร้อย!")


# /queue
@bot.tree.command(name="queue", description="ดูรายการเพลงใน Queue")
async def show_queue(interaction: discord.Interaction):
    state = get_state(interaction.guild_id)

    embed = discord.Embed(title="📋 รายการเพลงใน Queue", color=discord.Color.blue())

    cf_text = f"🟢 เปิด ({state['crossfade_seconds']}s)" if state["crossfade"] else "🔴 ปิด"
    embed.add_field(name="🎚️ Crossfade", value=cf_text, inline=True)
    embed.add_field(name="📁 Random จาก", value=f"`{state['songs_file']}`", inline=True)

    if state["current"]:
        embed.add_field(
            name="🎵 กำลังเล่น",
            value=f"[{state['current']['title']}]({state['current']['webpage_url']}) `{format_duration(state['current']['duration'])}`",
            inline=False,
        )

    if state["queue"]:
        lines = []
        for i, s in enumerate(list(state["queue"])[:10], 1):
            tag = "⏳ " if s.get("lazy") else ""
            lines.append(f"`{i}.` {tag}[{s['title']}]({s['webpage_url']}) `{format_duration(s['duration'])}`")
        text = "\n".join(lines)
        if len(state["queue"]) > 10:
            text += f"\n_...และอีก {len(state['queue']) - 10} เพลง_"
        embed.add_field(name="📝 รายการถัดไป", value=text, inline=False)
    else:
        embed.add_field(name="📝 รายการถัดไป", value="ไม่มีเพลงใน Queue", inline=False)

    await interaction.response.send_message(embed=embed)


# /resume
@bot.tree.command(name="resume", description="เล่นเพลงต่อ")
async def resume(interaction: discord.Interaction):
    state = get_state(interaction.guild_id)
    vc = state["voice_client"]

    if not vc or not vc.is_paused():
        await interaction.response.send_message("❌ ไม่มีเพลงที่ pause อยู่")
        return

    vc.resume()

    if state["paused_at"]:
        state["pause_total"] += asyncio.get_event_loop().time() - state["paused_at"]

    state["paused_at"] = 0
    await interaction.response.send_message("▶️ เล่นเพลงต่อแล้ว")


# /stop
@bot.tree.command(name="stop", description="หยุดเพลงและล้าง queue")
async def stop(interaction: discord.Interaction):
    state = get_state(interaction.guild_id)
    vc = state["voice_client"]

    if not vc:
        await interaction.response.send_message("❌ บอทยังไม่ได้อยู่ในห้องเสียง")
        return

    state["queue"].clear()
    state["current"] = None
    state["loop_mode"] = "off"
    state["random24hr"] = False
    state["random_pool"] = []
    state["mood_mode"] = None
    state["preloaded_song"] = None
    state["preloaded_source"] = None
    state["cf_active"] = False

    cf_task = state.get("cf_task")
    if cf_task and not cf_task.done():
        cf_task.cancel()
    state["cf_task"] = None

    if vc.is_playing() or vc.is_paused():
        state["manual_stop"] = True
        vc.stop()

    await interaction.response.send_message("⏹️ หยุดเพลงและล้าง Queue แล้ว")


# /volume
@bot.tree.command(name="volume", description="ปรับเสียง")
@app_commands.describe(percent="ระดับเสียง 1-200")
async def volume(interaction: discord.Interaction, percent: int):
    if percent < 1 or percent > 200:
        await interaction.response.send_message("❌ Volume ต้องอยู่ระหว่าง 1-200")
        return

    state = get_state(interaction.guild_id)
    state["volume"] = percent / 100
    vc = state["voice_client"]

    if vc and vc.source:
        try:
            if hasattr(vc.source, "volume"):
                vc.source.volume = state["volume"]

            if isinstance(vc.source, CrossfadeMixSource):
                if vc.source.source_a:
                    vc.source.source_a.volume = state["volume"]
                vc.source.source_b.volume = state["volume"]
        except Exception:
            pass

    await interaction.response.send_message(f"🔊 ตั้งระดับเสียงเป็น {percent}%")


# /shuffle
@bot.tree.command(name="shuffle", description="สุ่ม Queue")
async def shuffle(interaction: discord.Interaction):
    state = get_state(interaction.guild_id)

    if len(state["queue"]) < 2:
        await interaction.response.send_message("❌ เพลงใน Queue น้อยเกินไป")
        return

    queue_list = list(state["queue"])
    random.shuffle(queue_list)
    state["queue"] = deque(queue_list)
    await interaction.response.send_message("🔀 สุ่ม Queue แล้ว")


# /loop
@bot.tree.command(name="loop", description="ตั้งค่า Loop")
@app_commands.describe(mode="off / song / queue")
async def loop(interaction: discord.Interaction, mode: str):
    mode = mode.lower()

    if mode not in ["off", "song", "queue"]:
        await interaction.response.send_message("❌ ใช้ได้เฉพาะ off, song, queue")
        return

    state = get_state(interaction.guild_id)
    state["loop_mode"] = mode

    texts = {
        "off": "🔁 ปิด Loop แล้ว",
        "song": "🔂 Loop เพลงปัจจุบัน",
        "queue": "🔁 Loop ทั้ง Queue",
    }
    await interaction.response.send_message(texts[mode])


# /random24hr
@bot.tree.command(name="random24hr", description="สุ่มเล่นเพลงต่อเนื่องอัตโนมัติ")
@app_commands.describe(file="ชื่อไฟล์ เช่น kpop.txt")
async def random24hr(interaction: discord.Interaction, file: str = ""):
    await interaction.response.defer(thinking=True)

    if not await ensure_voice(interaction):
        return

    state = get_state(interaction.guild_id)

    if file:
        if not file.endswith(".txt"):
            file += ".txt"
        if not (SONGS_DIR / file).exists():
            await interaction.followup.send(f"❌ ไม่พบไฟล์ `{file}`")
            return
        state["songs_file"] = file

    songs_list = load_songs_file(state["songs_file"])
    if not songs_list:
        await interaction.followup.send("❌ ไม่มีเพลงในไฟล์")
        return

    state["random24hr"] = True
    await auto_fill_random24hr(interaction.guild_id)
    await interaction.followup.send(f"📻 เปิด Auto Random จาก `{state['songs_file']}` แล้ว")

    vc = state["voice_client"]
    if not vc.is_playing() and not vc.is_paused():
        await play_next(interaction.guild_id)


# /randomoff
@bot.tree.command(name="randomoff", description="ปิด Auto Random")
async def randomoff(interaction: discord.Interaction):
    state = get_state(interaction.guild_id)
    state["random24hr"] = False
    state["random_pool"] = []
    await interaction.response.send_message("🛑 ปิด Auto Random แล้ว")


# /clear
@bot.tree.command(name="clear", description="ล้าง Queue")
async def clear(interaction: discord.Interaction):
    state = get_state(interaction.guild_id)
    count = len(state["queue"])
    state["queue"].clear()
    await interaction.response.send_message(f"🗑 ล้าง Queue แล้ว ({count} เพลง)")


# /move
@bot.tree.command(name="move", description="ย้ายเพลงใน Queue")
@app_commands.describe(from_pos="ตำแหน่งเดิม", to_pos="ตำแหน่งใหม่")
async def move(interaction: discord.Interaction, from_pos: int, to_pos: int):
    state = get_state(interaction.guild_id)
    queue = list(state["queue"])

    if from_pos < 1 or to_pos < 1 or from_pos > len(queue) or to_pos > len(queue):
        await interaction.response.send_message("❌ ตำแหน่งไม่ถูกต้อง")
        return

    song = queue.pop(from_pos - 1)
    queue.insert(to_pos - 1, song)
    state["queue"] = deque(queue)
    await interaction.response.send_message(f"📦 ย้ายเพลง {from_pos} → {to_pos}")


# /seek
@bot.tree.command(name="seek", description="ข้ามเวลาเพลง")
@app_commands.describe(position="เช่น 1:30")
async def seek(interaction: discord.Interaction, position: str):
    state = get_state(interaction.guild_id)
    vc = state["voice_client"]
    current = state["current"]

    if not vc or not current:
        await interaction.response.send_message("❌ ไม่มีเพลง")
        return

    seconds = parse_time(position)

    try:
        # [FIX Critical-3] cancel cf_task เดิมก่อน seek เพื่อป้องกัน trigger ผิดเวลา
        cf_task = state.get("cf_task")
        if cf_task and not cf_task.done():
            cf_task.cancel()
        state["cf_task"] = None

        source = discord.FFmpegPCMAudio(
            current["url"],
            before_options=(
                f"-ss {seconds} "
                "-reconnect 1 "
                "-reconnect_streamed 1 "
                "-reconnect_delay_max 5"
            ),
            options="-vn"
        )

        fade_src = FadeAudioSource(source, volume=state["volume"])
        state["manual_stop"] = True
        vc.stop()

        vc.play(
            fade_src,
            after=lambda e: asyncio.run_coroutine_threadsafe(
                play_next(interaction.guild_id),
                bot.loop
            )
        )

        state["song_start_time"] = asyncio.get_event_loop().time() - seconds
        state["paused_at"] = 0
        state["pause_total"] = 0

        # [FIX Critical-3] re-schedule crossfade trigger หลัง seek
        if state["crossfade"] and current["duration"]:
            new_cf_task = asyncio.create_task(
                _schedule_crossfade_trigger(interaction.guild_id, current["duration"] - seconds)
            )
            state["cf_task"] = new_cf_task

        await interaction.response.send_message(f"⏩ Seek ไป {position}")

    except Exception as e:
        await interaction.response.send_message(f"❌ Seek ไม่สำเร็จ: {e}")


# /control
@bot.tree.command(name="control", description="แสดงแผงควบคุมเพลง")
async def control(interaction: discord.Interaction):
    state = get_state(interaction.guild_id)
    current = state["current"]
    vc = state["voice_client"]

    if not current or not vc:
        await interaction.response.send_message(
            "❌ ไม่มีเพลงกำลังเล่น"
        )
        return

    current_time = get_current_playback_time(state)
    bar = create_progress_bar(
        current_time,
        current["duration"]
    )

    if vc.is_paused():
        status = "⏸ Paused"
    elif state["cf_active"]:
        status = "🎚 Crossfading"
    else:
        status = "▶ Playing"

    loop_mode = state["loop_mode"]

    loop_texts = {
        "off": "ปิด",
        "song": "เพลงเดียว",
        "queue": "ทั้ง Queue",
    }

    embed = discord.Embed(
        title="🎵 Now Playing",
        description=f"[{current['title']}]({current['webpage_url']})",
        color=discord.Color.green(),
    )

    embed.add_field(
        name="📊 Progress",
        value=(
            f"`{bar}`\n"
            f"`{format_duration(current_time)}` / "
            f"`{format_duration(current['duration'])}`"
        ),
        inline=False
    )

    embed.add_field(
        name="🎚 Status",
        value=status,
        inline=True
    )

    embed.add_field(
        name="🔊 Volume",
        value=f"{int(state['volume'] * 100)}%",
        inline=True
    )

    embed.add_field(
        name="🔁 Loop",
        value=loop_texts.get(loop_mode, "ปิด"),
        inline=True
    )

    embed.add_field(
        name="📋 Queue",
        value=f"{len(state['queue'])} เพลง",
        inline=True
    )

    embed.add_field(
        name="🎲 Auto Random",
        value="🟢 เปิด" if state["random24hr"] else "🔴 ปิด",
        inline=True
    )

    embed.add_field(
        name="🎚 Crossfade",
        value=(
            f"🟢 {state['crossfade_seconds']}s"
            if state["crossfade"]
            else "🔴 ปิด"
        ),
        inline=True
    )

    if current.get("thumbnail"):
        embed.set_thumbnail(
            url=current["thumbnail"]
        )

    embed.set_footer(text="Music Bot")

    view = MusicControlView(
        interaction.guild_id
    )

    await interaction.response.send_message(
        embed=embed,
        view=view
    )

# /autoplay
@bot.tree.command(name="autoplay", description="เปิด/ปิด AutoPlay เพลงใกล้เคียง")
async def autoplay(interaction: discord.Interaction):
    state = get_state(interaction.guild_id)
    state["autoplay"] = not state["autoplay"]
    text = "🟢 เปิด AutoPlay แล้ว" if state["autoplay"] else "🔴 ปิด AutoPlay แล้ว"
    await interaction.response.send_message(text)


# /mood
@bot.tree.command(name="mood", description="เปิดโหมดสุ่มตามอารมณ์")
@app_commands.describe(mood="เช่น sad, chill, happy")
async def mood(interaction: discord.Interaction, mood: str):
    state = get_state(interaction.guild_id)
    state["mood_mode"] = mood.lower()
    await interaction.response.send_message(f"🎭 Mood mode: {mood}")


# /aidj
@bot.tree.command(name="aidj", description="เปิด/ปิด AI DJ")
async def aidj(interaction: discord.Interaction):
    state = get_state(interaction.guild_id)
    state["ai_dj"] = not state["ai_dj"]
    text = "🟢 เปิด AI DJ แล้ว" if state["ai_dj"] else "🔴 ปิด AI DJ แล้ว"
    await interaction.response.send_message(text)


# /help
@bot.tree.command(name="help", description="ดูรายการคำสั่งทั้งหมด")
async def help_cmd(interaction: discord.Interaction):
    embed = discord.Embed(
        title="🎵 Music Bot Commands",
        description="ระบบ Music Bot พร้อม Radio / AI DJ / Crossfade / Queue",
        color=discord.Color.blurple()
    )

    embed.add_field(
        name="🎶 Music",
        value=(
            "`/play <query>` เล่นเพลงหรือ playlist\n"
            "`/pause` หยุดชั่วคราว\n"
            "`/resume` เล่นต่อ\n"
            "`/skip [amount]` ข้ามเพลง\n"
            "`/stop` หยุดและล้าง queue\n"
            "`/leave` ออกจากห้องเสียง\n"
            "`/seek <time>` ข้ามเวลาเพลง"
        ),
        inline=False
    )

    embed.add_field(
        name="📋 Queue",
        value=(
            "`/queue` ดู queue\n"
            "`/clear` ล้าง queue\n"
            "`/shuffle` สุ่ม queue\n"
            "`/move <from> <to>` ย้ายเพลง\n"
            "`/loop off|song|queue` ตั้ง loop"
        ),
        inline=False
    )

    embed.add_field(
        name="🎲 Random & Playlist",
        value=(
            "`/random [file]` สุ่มเพลง\n"
            "`/random24hr [file]` สุ่มต่อเนื่อง\n"
            "`/randomoff` ปิด auto random\n"
            "`/songs` ดูไฟล์เพลง\n"
            "`/createplaylist` สร้าง playlist"
        ),
        inline=False
    )

    embed.add_field(
        name="📻 Radio",
        value=(
            "`/radio <mood>` เปิด radio mode\n"
            "`/radiostop` ปิด radio\n"
            "`mood:` chill / sad / happy / anime"
        ),
        inline=False
    )

    embed.add_field(
        name="🎚 Player",
        value=(
            "`/volume <1-200>` ปรับเสียง\n"
            "`/crossfade [sec]` เปิด crossfade\n"
            "`/nowplaying` ดูเพลงปัจจุบัน\n"
            "`/control` แผงควบคุมด้วยปุ่ม"
        ),
        inline=False
    )

    embed.add_field(
        name="🧠 AI Features",
        value=(
            "`/chat <message>` คุยกับ bot โดยใช้ Groq\n"
            "`/autoplay` เพลงใกล้เคียงอัตโนมัติ\n"
            "`/mood <mood>` ตั้ง mood\n"
            "`/aidj` เปิด/ปิด AI DJ"
        ),
        inline=False
    )

    embed.set_footer(text="🔥 Advanced Discord Music Bot")
    await interaction.response.send_message(embed=embed)


# /radio
@bot.tree.command(name="radio", description="เปิด Radio Mode")
@app_commands.describe(mood="chill / sad / happy / anime / auto")
async def radio(interaction: discord.Interaction, mood: str = "auto"):
    await interaction.response.defer(thinking=True)

    if not await ensure_voice(interaction):
        return

    state = get_state(interaction.guild_id)
    state["radio_mode"] = True
    state["mood_mode"] = mood.lower()
    state["radio_seed"] = None
    state["radio_history"] = deque(maxlen=50)  # reset history เมื่อเริ่ม radio ใหม่

    await auto_fill_radio(interaction.guild_id)
    await interaction.followup.send(f"📻 เปิด Radio Mode ({mood}) แล้ว")

    vc = state["voice_client"]
    if not vc.is_playing():
        await play_next(interaction.guild_id)


# /radiostop
@bot.tree.command(name="radiostop", description="ปิด Radio Mode")
async def radiostop(interaction: discord.Interaction):
    state = get_state(interaction.guild_id)
    state["radio_mode"] = False
    state["radio_history"] = deque(maxlen=50)  # reset history เมื่อปิด radio
    await interaction.response.send_message("📻 ปิด Radio Mode แล้ว")


# /createplaylist
@bot.tree.command(name="createplaylist", description="สร้าง playlist ใหม่ในฐานข้อมูล")
@app_commands.describe(
    name="ชื่อ playlist เช่น kpop",
    songs="ใส่เพลงคั่นด้วย | เช่น song1 | song2 | song3"
)
async def createplaylist(interaction: discord.Interaction, name: str, songs: str):
    await interaction.response.defer(thinking=True)

    invalid_chars = ['/', '\\', ':', '*', '?', '"', '<', '>', '|']
    if any(c in name for c in invalid_chars):
        await interaction.followup.send("❌ ชื่อ playlist มีอักษรต้องห้าม")
        return

    filename = name.strip()
    if not filename.endswith(".txt"):
        filename += ".txt"

    song_list = [s.strip() for s in songs.split("|") if s.strip()]
    if not song_list:
        await interaction.followup.send("❌ ไม่มีเพลง")
        return

    try:
        save_playlist(filename, song_list)
    except Exception as e:
        await interaction.followup.send(f"❌ สร้าง playlist ไม่สำเร็จ\n```{e}```")
        return

    preview = "\n".join(f"`{i+1}.` {song}" for i, song in enumerate(song_list[:10]))
    if len(song_list) > 10:
        preview += f"\n_...และอีก {len(song_list)-10} เพลง_"

    embed = discord.Embed(title="📁 สร้าง Playlist สำเร็จ!", color=discord.Color.green())
    embed.add_field(name="📄 Playlist", value=f"`{filename}`", inline=False)
    embed.add_field(name="🎵 จำนวนเพลง", value=str(len(song_list)), inline=True)
    embed.add_field(name="📝 Preview", value=preview, inline=False)
    embed.set_footer(text="ใช้ /random file:ชื่อ playlist เพื่อสุ่มเพลง")
    await interaction.followup.send(embed=embed)

@bot.tree.command(
    name="vibe",
    description="ค้นหาเพลงจาก vibe"
)
async def vibe(
    interaction: discord.Interaction,
    query: str,
):
    await interaction.response.defer()

    results = semantic_search(
        query,
        limit=5
    )

    if not results:
        await interaction.followup.send(
            "❌ ไม่พบเพลง"
        )
        return

    text = "\n".join(
        f"• {s['title']}"
        for s in results
    )

    await interaction.followup.send(
        f"🧠 Results for: **{query}**\n\n{text}"
    )


# /chat
@bot.tree.command(name="chat", description="คุยกับ bot โดยใช้ Groq AI")
@app_commands.describe(message="ข้อความที่ต้องการคุยกับ bot")
async def chat(interaction: discord.Interaction, message: str):
    await interaction.response.defer(thinking=True)

    if not GROQ_API_KEY:
        await interaction.followup.send("❌ ยังไม่ได้ตั้งค่า GROQ_API_KEY")
        return

    db_candidates = get_db_song_candidates(message)
    ai_prompt = build_chat_prompt(message, db_candidates)
    response_text = await query_gemini(ai_prompt)
    if not response_text:
        await interaction.followup.send("❌ เกิดข้อผิดพลาดในการเชื่อมต่อ Groq")
        return

    song_match = re.search(r"\[([^\[\]]+)\]", response_text)

    if song_match:
        song_query = song_match.group(1).strip()
        song_query = resolve_db_candidate_title(song_query, db_candidates)
        if not song_query:
            await interaction.followup.send("❌ AI ส่งชื่อเพลงว่างมา ลองพิมพ์ใหม่อีกทีนะ")
            return

        if not await ensure_voice(interaction):
            return

        state = get_state(interaction.guild_id)
        state["text_channel"] = interaction.channel

        await interaction.followup.send(f"🎵 AI เลือกเพลงให้: **{song_query}**\n🔍 กำลังค้นหา...")
        song = await search_youtube(song_query)
        if not song:
            await interaction.channel.send(
                f"{response_text}\n❌ ไม่พบเพลงที่ AI เลือก ลองขอเพลงใหม่อีกทีนะ"
            )
            return

        try:
            add_song(
                title=song["title"],
                tags=generate_tags(song["title"])
            )
        except Exception as e:
            print(f"[ADD_SONG ERROR] {e}")

        state["queue"].append(song)
        await interaction.channel.send(response_text)

        vc = state["voice_client"]
        if vc and not vc.is_playing() and not vc.is_paused():
            await play_next(interaction.guild_id)
        return

    await interaction.followup.send(
        f"🗨️ Bot: {response_text}"
    )


# /nowplaying
@bot.tree.command(name="nowplaying", description="ดูเพลงที่กำลังเล่นอยู่")
async def nowplaying(interaction: discord.Interaction):
    state = get_state(interaction.guild_id)
    current = state["current"]
    vc = state["voice_client"]

    if not current or not vc:
        await interaction.response.send_message("❌ ไม่มีเพลงกำลังเล่น")
        return

    current_time = get_current_playback_time(state)
    bar = create_progress_bar(current_time, current["duration"])

    if vc.is_paused():
        status = "⏸ Paused"
    elif state["cf_active"]:
        status = "🎚 Crossfading"
    else:
        status = "▶ Playing"

    loop_mode = state["loop_mode"]
    loop_texts = {"off": "ปิด", "song": "เพลงเดียว", "queue": "ทั้ง Queue"}

    embed = discord.Embed(
        title="🎵 Now Playing",
        description=f"[{current['title']}]({current['webpage_url']})",
        color=discord.Color.green(),
    )

    embed.add_field(
        name="📊 Progress",
        value=(
            f"`{bar}`\n"
            f"`{format_duration(current_time)}` / `{format_duration(current['duration'])}`"
        ),
        inline=False
    )
    embed.add_field(name="🎚 Status", value=status, inline=True)
    embed.add_field(name="🔊 Volume", value=f"{int(state['volume'] * 100)}%", inline=True)
    embed.add_field(name="🔁 Loop", value=loop_texts.get(loop_mode, "ปิด"), inline=True)
    embed.add_field(name="📋 Queue", value=f"{len(state['queue'])} เพลง", inline=True)
    embed.add_field(name="🎲 Auto Random", value="🟢 เปิด" if state["random24hr"] else "🔴 ปิด", inline=True)
    embed.add_field(
        name="🎚 Crossfade",
        value=f"🟢 {state['crossfade_seconds']}s" if state["crossfade"] else "🔴 ปิด",
        inline=True
    )

    if current.get("thumbnail"):
        embed.set_thumbnail(url=current["thumbnail"])

    embed.set_footer(text="Music Bot")
    view = MusicControlView(interaction.guild_id)
    await interaction.response.send_message(embed=embed, view=view)


# ==================== RUN ====================
bot.run(TOKEN)
