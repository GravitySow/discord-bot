"""
worldcup_cog.py  –  เพิ่มเข้า Discord Bot เดิมของคุณ
ต้องการ:
  pip install discord.py aiohttp python-dotenv aiomysql

ไฟล์ที่ต้องมีในโฟลเดอร์เดียวกัน:
  db.py  –  MySQL helper (แยกไฟล์)

ตั้งค่าใน .env:
  FOOTBALL_API_KEY=your_key_from_football-data.org
  WORLDCUP_CHANNEL_ID=123456789   (fallback ถ้าไม่มีใน DB)
  MYSQL_HOST=localhost
  MYSQL_PORT=3306
  MYSQL_USER=your_user
  MYSQL_PASSWORD=your_password
  MYSQL_DB=your_database

วิธีเอาไปต่อกับ bot เดิม:
  await bot.load_extension("worldcup_cog")

Slash commands:
  /บอลวันนี้       – ตารางแมตช์ 12:00–12:00
  /ผลบอล          – ผลล่าสุด 5 นัด
  /addfootball    – เพิ่มช่องรับแจ้งเตือน (บันทึกลง MySQL)
  /listfootball   – ดูช่องที่ลงทะเบียนไว้
  /removefootball – ลบช่องออก
"""

import os
import asyncio
import aiohttp
import discord
from discord.ext import commands, tasks
from datetime import datetime, timezone, timedelta
from dotenv import load_dotenv
import db  # db.py ที่อยู่ใน folder เดียวกัน

load_dotenv()

FOOTBALL_API_KEY = os.getenv("FOOTBALL_API_KEY", "")
CHANNEL_ID = int(os.getenv("WORLDCUP_CHANNEL_ID", "0"))

# football-data.org: World Cup 2026 competition code (อาจเปลี่ยนเป็น WC หรือ FIFA เมื่อ API อัปเดต)
# ตรวจสอบ code จริงที่ https://api.football-data.org/v4/competitions
COMPETITION_CODE = "WC"

BASE_URL = "https://api.football-data.org/v4"
HEADERS = {"X-Auth-Token": FOOTBALL_API_KEY}

# Bangkok timezone (UTC+7)
BKK = timezone(timedelta(hours=7))

# state ของแมตช์เก็บใน DB (football_match_state) — ดู db.upsert_match_state / db.get_match_state


# ───────────────────────────────────────────
# Helper: เรียก API
# ───────────────────────────────────────────
async def fetch(session: aiohttp.ClientSession, path: str) -> dict | None:
    try:
        async with session.get(f"{BASE_URL}{path}", headers=HEADERS, timeout=aiohttp.ClientTimeout(total=10)) as r:
            if r.status == 200:
                return await r.json()
            return None
    except Exception:
        return None


# ───────────────────────────────────────────
# Helper: สร้าง Embed ต่างๆ
# ───────────────────────────────────────────
def match_summary_embed(match: dict) -> discord.Embed:
    """Embed สรุปแมตช์เดี่ยว"""
    home_info = match["homeTeam"]
    away_info = match["awayTeam"]
    home = home_info["name"]
    away = away_info["name"]
    hf = _flag(home_info)
    af = _flag(away_info)
    score = match.get("score", {})
    ft = score.get("fullTime", {})
    ht = score.get("halfTime", {})
    home_ft = ft.get("home", "?")
    away_ft = ft.get("away", "?")
    home_ht = ht.get("home", "-")
    away_ht = ht.get("away", "-")
    status = match.get("status", "")
    utc_time = match.get("utcDate", "")

    try:
        kick_off = datetime.fromisoformat(utc_time.replace("Z", "+00:00")).astimezone(BKK)
        time_str = kick_off.strftime("%H:%M น.")
    except Exception:
        time_str = "?"

    color = discord.Color.green() if status == "FINISHED" else discord.Color.gold()
    title = f"⚽ {hf} {home}  vs  {away} {af}"
    embed = discord.Embed(title=title, color=color)
    embed.add_field(name="🕐 เตะ", value=time_str, inline=True)
    embed.add_field(name="📊 สถานะ", value=_status_th(status), inline=True)
    embed.add_field(name="\u200b", value="\u200b", inline=True)
    embed.add_field(name="⏱ ครึ่งแรก", value=f"{home_ht} – {away_ht}", inline=True)
    embed.add_field(name="🏁 จบเกม", value=f"{home_ft} – {away_ft}", inline=True)
    return embed


def today_schedule_embed(matches: list[dict], date_from: str, date_to: str) -> discord.Embed:
    """Embed ตารางแมตช์ 12:00 น. วันนี้ → 12:00 น. วันพรุ่งนี้"""
    now_bkk = datetime.now(BKK)
    # แสดงช่วงวันในหัวข้อ เช่น "9 Jun 12:00 – 10 Jun 12:00"
    dt_from = datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=BKK)
    dt_to   = datetime.strptime(date_to,   "%Y-%m-%d").replace(tzinfo=BKK)
    period  = f"{dt_from.strftime('%-d %b')} 12:00 – {dt_to.strftime('%-d %b')} 12:00 น."

    embed = discord.Embed(
        title=f"📅 ตารางบอลโลก",
        description=f"🗓 {period}",
        color=discord.Color.blue(),
    )
    if not matches:
        embed.description += "\n\nไม่มีแมตช์ในช่วงนี้ครับ 😴"
        return embed

    lines = []
    for m in matches:
        home_info = m["homeTeam"]
        away_info = m["awayTeam"]
        home = home_info["name"]
        away = away_info["name"]
        hf = _flag(home_info)
        af = _flag(away_info)
        utc_time = m.get("utcDate", "")
        try:
            kick_off = datetime.fromisoformat(utc_time.replace("Z", "+00:00")).astimezone(BKK)
            t = kick_off.strftime("%-d %b %H:%M")
        except Exception:
            t = "?"
        status = _status_th(m.get("status", ""))
        score = m.get("score", {}).get("fullTime", {})
        sh = score.get("home")
        sa = score.get("away")
        score_str = f"  `{sh}–{sa}`" if sh is not None else ""
        lines.append(f"**{t} น.** | {hf} {home} vs {away} {af}{score_str}  _{status}_")

    embed.description += "\n\n" + "\n".join(lines)
    embed.set_footer(text="เวลาไทย (UTC+7)")
    return embed


def goal_embed(match: dict, event: dict, is_home: bool) -> discord.Embed:
    home_info = match["homeTeam"]
    away_info = match["awayTeam"]
    home = home_info["name"]
    away = away_info["name"]
    hf = _flag(home_info)
    af = _flag(away_info)
    scorer = event.get("player", {}).get("name", "ไม่ทราบชื่อ")
    assist = event.get("assist", {})
    assist_name = assist.get("name") if assist else None
    minute = event.get("minute", "?")
    team = home if is_home else away
    team_flag = hf if is_home else af
    score = match.get("score", {}).get("fullTime", {})
    sh = score.get("home", "?")
    sa = score.get("away", "?")

    embed = discord.Embed(
        title=f"⚽ **GOAL!** – {hf} {home} vs {away} {af}",
        description=f"**{scorer}** ยิงให้ {team_flag} **{team}** นาทีที่ {minute}′",
        color=discord.Color.red(),
    )
    if assist_name:
        embed.add_field(name="🎯 แอสซิสต์", value=assist_name, inline=True)
    embed.add_field(name="📊 สกอร์ตอนนี้", value=f"{hf} {home} **{sh}–{sa}** {away} {af}", inline=True)
    return embed


def halftime_embed(match: dict) -> discord.Embed:
    home_info = match["homeTeam"]
    away_info = match["awayTeam"]
    home = home_info["name"]
    away = away_info["name"]
    hf = _flag(home_info)
    af = _flag(away_info)
    ht = match.get("score", {}).get("halfTime", {})
    h = ht.get("home", "?")
    a = ht.get("away", "?")
    embed = discord.Embed(
        title=f"🟡 หมดครึ่งแรก – {hf} {home} vs {away} {af}",
        description=f"**{hf} {home} {h}–{a} {away} {af}**",
        color=discord.Color.yellow(),
    )
    embed.set_footer(text="พักครึ่ง – รอต่อ 15 นาที")
    return embed


def fulltime_embed(match: dict) -> discord.Embed | None:
    home_info = match["homeTeam"]
    away_info = match["awayTeam"]
    home = home_info["name"]
    away = away_info["name"]
    hf = _flag(home_info)
    af = _flag(away_info)
    ft = match.get("score", {}).get("fullTime", {})
    h = ft.get("home")
    a = ft.get("away")
    # API ยังไม่มีสกอร์จริง → ไม่แจ้งเตือน
    if h is None or a is None:
        return None
    winner = match.get("score", {}).get("winner", "DRAW")
    if winner == "HOME_TEAM":
        result = f"🏆 {hf} {home} ชนะ!"
    elif winner == "AWAY_TEAM":
        result = f"🏆 {af} {away} ชนะ!"
    else:
        result = "🤝 เสมอ!"
    embed = discord.Embed(
        title=f"🏁 จบเกม – {hf} {home} vs {away} {af}",
        description=f"**{hf} {home} {h}–{a} {away} {af}**\n{result}",
        color=discord.Color.dark_green(),
    )
    return embed


def _flag(team_info: dict) -> str:
    """
    แปลง tla (three-letter code) หรือ countryCode จาก API → flag emoji Unicode
    Discord รองรับ flag emoji แบบ regional indicator symbols ได้ตรงๆ
    ตัวอย่าง: "BR" → 🇧🇷, "FR" → 🇫🇷
    """
    # football-data.org คืน shortName / tla / crestUrl
    # บางทีมใช้ชื่อแทนรหัสประเทศ → ต้อง map เอง
    NAME_TO_CODE: dict[str, str] = {
        # กลุ่ม A–F บอลโลก 2026 (ทีมที่ผ่านรอบ คาดการณ์)
        "Argentina": "AR", "Australia": "AU", "Belgium": "BE", "Bolivia": "BO",
        "Brazil": "BR", "Cameroon": "CM", "Canada": "CA", "Chile": "CL",
        "Colombia": "CO", "Costa Rica": "CR", "Croatia": "HR", "Denmark": "DK",
        "Ecuador": "EC", "Egypt": "EG", "England": "GB-ENG", "France": "FR",
        "Germany": "DE", "Ghana": "GH", "Honduras": "HN", "Hungary": "HU",
        "IR Iran": "IR", "Japan": "JP", "Korea Republic": "KR", "Mexico": "MX",
        "Morocco": "MA", "Netherlands": "NL", "New Zealand": "NZ", "Nigeria": "NG",
        "Panama": "PA", "Paraguay": "PY", "Peru": "PE", "Poland": "PL",
        "Portugal": "PT", "Qatar": "QA", "Romania": "RO", "Saudi Arabia": "SA",
        "Senegal": "SN", "Serbia": "RS", "Slovakia": "SK", "Slovenia": "SI",
        "South Africa": "ZA", "Spain": "ES", "Switzerland": "CH", "Tunisia": "TN",
        "Turkey": "TR", "Ukraine": "UA", "United States": "US", "Uruguay": "UY",
        "Venezuela": "VE", "Wales": "GB-WLS", "Scotland": "GB-SCT",
        "Northern Ireland": "GB-NIR",
        # ชื่อสั้นที่ API อาจใช้
        "USA": "US", "Korea DPR": "KP", "Ivory Coast": "CI", "Congo DR": "CD",
        "Czech Republic": "CZ", "Czechia": "CZ",
    }

    name = team_info.get("name", "")
    short = team_info.get("shortName", "")
    tla = team_info.get("tla", "")          # เช่น "BRA", "FRA"
    country = team_info.get("area", {}).get("code", "")  # เช่น "BRA", "FRA"

    code = NAME_TO_CODE.get(name) or NAME_TO_CODE.get(short) or ""

    # ถ้าหาจาก name map ไม่เจอ ใช้ area code (ISO 3166-1 alpha-3 → alpha-2 table)
    if not code:
        ALPHA3_TO_2: dict[str, str] = {
            "ARG": "AR", "AUS": "AU", "BEL": "BE", "BOL": "BO", "BRA": "BR",
            "CMR": "CM", "CAN": "CA", "CHL": "CL", "COL": "CO", "CRI": "CR",
            "HRV": "HR", "DNK": "DK", "ECU": "EC", "EGY": "EG", "ENG": "GB",
            "FRA": "FR", "DEU": "DE", "GHA": "GH", "HND": "HN", "HUN": "HU",
            "IRN": "IR", "JPN": "JP", "KOR": "KR", "MEX": "MX", "MAR": "MA",
            "NLD": "NL", "NZL": "NZ", "NGA": "NG", "PAN": "PA", "PRY": "PY",
            "PER": "PE", "POL": "PL", "PRT": "PT", "QAT": "QA", "ROU": "RO",
            "SAU": "SA", "SEN": "SN", "SRB": "RS", "SVK": "SK", "SVN": "SI",
            "ZAF": "ZA", "ESP": "ES", "CHE": "CH", "TUN": "TN", "TUR": "TR",
            "UKR": "UA", "USA": "US", "URY": "UY", "VEN": "VE", "WLS": "GB",
            "SCO": "GB", "NIR": "GB",
        }
        code = ALPHA3_TO_2.get(country, "") or ALPHA3_TO_2.get(tla, "")

    if not code or len(code) < 2:
        return "🏳"

    # แปลง 2-letter ISO → regional indicator symbols
    base = 0x1F1E6 - ord("A")
    cc = code[:2].upper()
    return chr(base + ord(cc[0])) + chr(base + ord(cc[1]))


def upcoming_embed(match: dict, minutes_left: int) -> discord.Embed:
    """แจ้งเตือนก่อนเตะ 60 / 15 นาที"""
    home_info = match["homeTeam"]
    away_info = match["awayTeam"]
    home = home_info["name"]
    away = away_info["name"]
    hf = _flag(home_info)
    af = _flag(away_info)
    utc_time = match.get("utcDate", "")
    try:
        kick_off = datetime.fromisoformat(utc_time.replace("Z", "+00:00")).astimezone(BKK)
        time_str = kick_off.strftime("%H:%M น.")
    except Exception:
        time_str = "?"

    if minutes_left <= 15:
        title = f"⏰ อีก 15 นาทีจะเตะแล้ว!"
        color = discord.Color.orange()
    else:
        title = f"🔔 อีก 1 ชั่วโมงจะเตะ!"
        color = discord.Color.blurple()

    embed = discord.Embed(title=title, color=color)
    embed.add_field(name="⚽ แมตช์", value=f"{hf} **{home}** vs **{away}** {af}", inline=False)
    embed.add_field(name="🕐 เตะ", value=time_str, inline=True)
    embed.add_field(name="⏳ อีก", value=f"{minutes_left} นาที", inline=True)
    return embed


def next_match_embed(match: dict) -> discord.Embed:
    """แจ้งเตือนแมตช์ถัดไปหลังจบเกม"""
    home_info = match["homeTeam"]
    away_info = match["awayTeam"]
    home = home_info["name"]
    away = away_info["name"]
    hf = _flag(home_info)
    af = _flag(away_info)
    utc_time = match.get("utcDate", "")
    try:
        kick_off = datetime.fromisoformat(utc_time.replace("Z", "+00:00")).astimezone(BKK)
        time_str = kick_off.strftime("%-d %b %H:%M น.")
        now = datetime.now(BKK)
        delta = kick_off - now
        total_minutes = int(delta.total_seconds() // 60)
        if total_minutes < 60:
            time_left = f"{total_minutes} นาที"
        elif total_minutes < 1440:
            h, m = divmod(total_minutes, 60)
            time_left = f"{h} ชม. {m} นาที" if m else f"{h} ชม."
        else:
            d, rem = divmod(total_minutes, 1440)
            time_left = f"{d} วัน {rem//60} ชม."
    except Exception:
        time_str = "?"
        time_left = "?"

    embed = discord.Embed(
        title="📣 แมตช์ถัดไป",
        color=discord.Color.teal(),
    )
    embed.add_field(name="⚽ แมตช์", value=f"{hf} **{home}** vs **{away}** {af}", inline=False)
    embed.add_field(name="🕐 เตะ", value=time_str, inline=True)
    embed.add_field(name="⏳ อีก", value=time_left, inline=True)
    return embed


def _status_th(status: str) -> str:
    mapping = {
        "SCHEDULED": "รอเตะ",
        "TIMED": "รอเตะ",
        "IN_PLAY": "🔴 กำลังแข่ง",
        "PAUSED": "⏸ พักครึ่ง",
        "FINISHED": "✅ จบแล้ว",
        "POSTPONED": "⏰ เลื่อน",
        "CANCELLED": "❌ ยกเลิก",
    }
    return mapping.get(status, status)


# ───────────────────────────────────────────
# Helper: คำนวณช่วงเวลา 12:00 น. วันนี้ → 12:00 น. พรุ่งนี้
# ───────────────────────────────────────────
def _schedule_date_range() -> tuple[str, str]:
    """
    คืนค่า (date_from, date_to) โดย:
    - date_from = วันที่ของ 12:00 น. ล่าสุด (วันนี้ถ้าเวลาปัจจุบัน >= 12:00, ไม่งั้นเมื่อวาน)
    - date_to   = วันถัดไป (เพื่อให้ API คืนแมตช์ดึกๆ ที่เตะหลัง เที่ยงคืนไปจนถึง 12:00 น. พรุ่งนี้)
    """
    now = datetime.now(BKK)
    if now.hour < 12:
        # ก่อน 12:00 → "วันนี้" คือวาน, "พรุ่งนี้" คือวันนี้
        date_from = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        date_to   = now.strftime("%Y-%m-%d")
    else:
        date_from = now.strftime("%Y-%m-%d")
        date_to   = (now + timedelta(days=1)).strftime("%Y-%m-%d")
    return date_from, date_to


def _filter_matches_in_window(matches: list[dict]) -> list[dict]:
    """
    กรองเฉพาะแมตช์ที่เตะใน window 06:00 น. วันนี้ → 06:00 น. พรุ่งนี้
    (API อาจคืนมาเกินช่วง ต้องกรองเอง)
    """
    now = datetime.now(BKK)
    if now.hour < 12:
        window_start = (now - timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
    else:
        window_start = now.replace(hour=12, minute=0, second=0, microsecond=0)
    window_end = window_start + timedelta(hours=24)

    result = []
    for m in matches:
        try:
            kick_off = datetime.fromisoformat(m["utcDate"].replace("Z", "+00:00")).astimezone(BKK)
            if window_start <= kick_off < window_end:
                result.append(m)
        except Exception:
            result.append(m)
    return result


# ───────────────────────────────────────────
# Cog หลัก
# ───────────────────────────────────────────
class WorldCupCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.session: aiohttp.ClientSession | None = None
        self._morning_task: asyncio.Task | None = None
        self.match_monitor.start()

    def cog_unload(self):
        self.match_monitor.cancel()
        if self._morning_task:
            self._morning_task.cancel()
        if self.session and not self.session.closed:
            asyncio.create_task(self.session.close())

    async def get_session(self) -> aiohttp.ClientSession:
        if not self.session or self.session.closed:
            self.session = aiohttp.ClientSession()
        return self.session

    async def get_channel(self) -> discord.TextChannel | None:
        await self.bot.wait_until_ready()
        ch = self.bot.get_channel(CHANNEL_ID)
        return ch  # type: ignore

    # ── Slash: ตารางบอล 12:00 น. วันนี้ → 12:00 น. พรุ่งนี้ ──
    @discord.app_commands.command(name="บอลวันนี้", description="ตารางบอลโลก 12:00 น. วันนี้ ถึง 12:00 น. พรุ่งนี้")
    async def today_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer()
        session = await self.get_session()
        date_from, date_to = _schedule_date_range()
        data = await fetch(session, f"/competitions/{COMPETITION_CODE}/matches?dateFrom={date_from}&dateTo={date_to}")
        if not data:
            await interaction.followup.send("❌ ดึงข้อมูลไม่ได้ครับ ลองใหม่ทีหลัง")
            return
        matches = _filter_matches_in_window(data.get("matches", []))
        embed = today_schedule_embed(matches, date_from, date_to)
        await interaction.followup.send(embed=embed)

    # ── Slash: ผลแมตช์ล่าสุด ──
    @discord.app_commands.command(name="ผลบอล", description="ผลบอลโลกล่าสุด 5 นัด")
    async def results_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer()
        session = await self.get_session()
        data = await fetch(session, f"/competitions/{COMPETITION_CODE}/matches?status=FINISHED")
        if not data:
            await interaction.followup.send("❌ ดึงข้อมูลไม่ได้ครับ")
            return
        matches = data.get("matches", [])[-5:]
        if not matches:
            await interaction.followup.send("ยังไม่มีผลการแข่งขันครับ")
            return
        embeds = [match_summary_embed(m) for m in reversed(matches)]
        await interaction.followup.send(embeds=embeds[:10])

    # ── Slash: เพิ่มช่องแจ้งเตือนบอลโลก ──
    @discord.app_commands.command(name="addfootball", description="เพิ่มช่องนี้ (หรือช่องที่เลือก) เป็นช่องแจ้งเตือนบอลโลก")
    @discord.app_commands.describe(
        channel="ช่องที่ต้องการรับแจ้งเตือน (ถ้าไม่เลือกจะใช้ช่องปัจจุบัน)",
        label="ชื่อเรียกช่องนี้ เช่น 'บอลโลก 2026'",
    )
    @discord.app_commands.default_permissions(manage_channels=True)
    async def add_football_cmd(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
        label: str = "บอลโลก",
    ):
        target = channel or interaction.channel
        ok = await db.add_channel(
            guild_id   = interaction.guild_id,
            channel_id = target.id,
            label      = label[:64],
            added_by   = interaction.user.id,
        )
        if ok:
            await interaction.response.send_message(
                f"✅ เพิ่ม {target.mention} เป็นช่องแจ้งเตือน **{label}** แล้วครับ",
                ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                f"⚠️ {target.mention} มีอยู่ในระบบแล้วครับ",
                ephemeral=True,
            )

    # ── Slash: debug เช็ค API (ลบทิ้งหลัง debug เสร็จ) ──
    @discord.app_commands.command(name="debugfootball", description="เช็ค API response ดิบ")
    async def debug_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        session = await self.get_session()

        # 1. เช็ค competitions ที่มีอยู่
        comps = await fetch(session, "/competitions")
        comp_names = []
        if comps:
            for c in comps.get("competitions", [])[:20]:
                comp_names.append(f"`{c.get('code','?')}` – {c.get('name','?')}")

        # 2. เช็คแมตช์วันนี้
        date_from, date_to = _schedule_date_range()
        data = await fetch(session, f"/competitions/{COMPETITION_CODE}/matches?dateFrom={date_from}&dateTo={date_to}")
        match_count = len(data.get("matches", [])) if data else -1
        error_msg = data.get("message", "") if data else "No response"

        lines = [
            f"**Competition code ที่ใช้:** `{COMPETITION_CODE}`",
            f"**แมตช์วันนี้ ({date_from}→{date_to}):** {match_count} แมตช์",
            f"**API error:** {error_msg}" if error_msg else "**API:** OK",
            "",
            "**Competitions ที่ account นี้เข้าถึงได้:**",
        ] + (comp_names or ["ดึงไม่ได้"])

        await interaction.followup.send("\n".join(lines), ephemeral=True)

    # ── Slash: ดูรายชื่อช่องแจ้งเตือนของ guild ──
    @discord.app_commands.command(name="listfootball", description="ดูช่องแจ้งเตือนบอลโลกทั้งหมดของ server นี้")
    @discord.app_commands.default_permissions(manage_channels=True)
    async def list_football_cmd(self, interaction: discord.Interaction):
        rows = await db.list_channels(interaction.guild_id)
        if not rows:
            await interaction.response.send_message("ยังไม่มีช่องแจ้งเตือนครับ ใช้ `/addfootball` เพื่อเพิ่ม", ephemeral=True)
            return
        lines = []
        for r in rows:
            ch = interaction.guild.get_channel(r["channel_id"])
            mention = ch.mention if ch else f"`{r['channel_id']}`"
            added_at = r["added_at"].strftime("%d %b %Y %H:%M") if r.get("added_at") else "?"
            lines.append(f"• {mention} — **{r['label']}** (เพิ่ม {added_at})")
        embed = discord.Embed(
            title="📋 ช่องแจ้งเตือนบอลโลก",
            description="\n".join(lines),
            color=discord.Color.blue(),
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ── Slash: ลบช่องแจ้งเตือน ──
    @discord.app_commands.command(name="removefootball", description="ลบช่องแจ้งเตือนบอลโลก")
    @discord.app_commands.describe(channel="ช่องที่ต้องการลบ (ถ้าไม่เลือกจะใช้ช่องปัจจุบัน)")
    @discord.app_commands.default_permissions(manage_channels=True)
    async def remove_football_cmd(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
    ):
        target = channel or interaction.channel
        ok = await db.remove_channel(interaction.guild_id, target.id)
        if ok:
            await interaction.response.send_message(
                f"🗑️ ลบ {target.mention} ออกจากช่องแจ้งเตือนแล้วครับ",
                ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                f"⚠️ ไม่พบ {target.mention} ในระบบครับ",
                ephemeral=True,
            )

    # ── Background task: monitor live matches ──
    @tasks.loop(minutes=1)
    async def match_monitor(self):
        if not FOOTBALL_API_KEY:
            print("[WC] match_monitor: ไม่มี FOOTBALL_API_KEY")
            return

        # ดึงทุก channel_id จาก DB
        try:
            channel_ids = await db.get_all_channel_ids()
        except Exception as e:
            print(f"[WC] DB error: {e}")
            channel_ids = [CHANNEL_ID] if CHANNEL_ID else []

        print(f"[WC] monitor tick — channels: {channel_ids}")

        if not channel_ids:
            print("[WC] ไม่มี channel ใน DB เลย ลอง /addfootball ก่อนนะครับ")
            return

        session = await self.get_session()
        date_from, date_to = _schedule_date_range()
        data = await fetch(session, f"/competitions/{COMPETITION_CODE}/matches?dateFrom={date_from}&dateTo={date_to}")
        if not data:
            print("[WC] API ไม่คืนข้อมูล")
            return

        print(f"[WC] แมตช์ที่ดึงได้: {len(data.get('matches', []))} แมตช์")

        embeds_to_send: list[discord.Embed] = []
        all_matches = data.get("matches", [])
        now = datetime.now(BKK)

        for match in all_matches:
            mid = match["id"]
            status = match.get("status", "")
            prev = await db.get_match_state(mid)

            # ── ถ้า DB บันทึกว่า FINISHED แล้ว → ข้ามทั้งหมด ──
            if prev.get("status") == "FINISHED":
                continue

            # ── ครึ่งแรกจบ ──
            if status == "PAUSED" and prev.get("status") != "PAUSED":
                embeds_to_send.append(halftime_embed(match))

            # ── จบเกม + หาแมตช์ถัดไป ──
            if status == "FINISHED" and prev.get("status") != "FINISHED":
                ft_embed = fulltime_embed(match)
                if ft_embed is None:
                    # API ยังไม่อัปเดตสกอร์จริง (null) → ข้ามรอบนี้
                    await db.upsert_match_state(mid, status=status)
                    continue
                embeds_to_send.append(ft_embed)
                # หาแมตช์ถัดไปที่ยังไม่เตะ
                upcoming = [
                    m for m in all_matches
                    if m["id"] != mid and m.get("status") in ("SCHEDULED", "TIMED")
                ]
                if not upcoming:
                    # ถ้าไม่มีในวันนี้ ดึงแมตช์ถัดไปจาก API
                    next_data = await fetch(
                        session,
                        f"/competitions/{COMPETITION_CODE}/matches?status=SCHEDULED&limit=1"
                    )
                    if next_data:
                        upcoming = next_data.get("matches", [])[:1]
                if upcoming:
                    next_m = upcoming[0]
                    nid = next_m["id"]
                    next_prev = await db.get_match_state(nid)
                    if not next_prev.get("notified_next"):
                        await db.upsert_match_state(nid, notified_next=1)
                        embeds_to_send.append(next_match_embed(next_m))

            # ── แจ้งเตือนประตู ──
            if status in ("IN_PLAY", "PAUSED", "FINISHED"):
                ft = match.get("score", {}).get("fullTime", {})
                raw_h = ft.get("home")
                raw_a = ft.get("away")
                if raw_h is None or raw_a is None:
                    continue
                new_h = int(raw_h)
                new_a = int(raw_a)
                old_h = int(prev.get("home_score") or 0)
                old_a = int(prev.get("away_score") or 0)

                if new_h > old_h:
                    goal_event = {"player": {"name": "—"}, "minute": "?"}
                    embeds_to_send.append(goal_embed(match, goal_event, is_home=True))
                if new_a > old_a:
                    goal_event = {"player": {"name": "—"}, "minute": "?"}
                    embeds_to_send.append(goal_embed(match, goal_event, is_home=False))

            # ── แจ้งเตือนล่วงหน้า 1 ชม. และ 15 นาที ──
            if status in ("SCHEDULED", "TIMED"):
                try:
                    kick_off = datetime.fromisoformat(
                        match["utcDate"].replace("Z", "+00:00")
                    ).astimezone(BKK)
                    minutes_left = int((kick_off - now).total_seconds() // 60)

                    if 55 <= minutes_left <= 65 and not prev.get("notified_1h"):
                        await db.upsert_match_state(mid, notified_1h=1)
                        embeds_to_send.append(upcoming_embed(match, minutes_left))

                    if 10 <= minutes_left <= 20 and not prev.get("notified_15m"):
                        await db.upsert_match_state(mid, notified_15m=1)
                        embeds_to_send.append(upcoming_embed(match, minutes_left))
                except Exception:
                    pass

            ft = match.get("score", {}).get("fullTime", {})
            raw_h = ft.get("home")
            raw_a = ft.get("away")
            update_kwargs = {"status": status}
            if raw_h is not None:
                update_kwargs["home_score"] = int(raw_h)
            if raw_a is not None:
                update_kwargs["away_score"] = int(raw_a)
            await db.upsert_match_state(mid, **update_kwargs)

        # ส่งไปทุกช่องที่ลงทะเบียนไว้ใน DB
        if embeds_to_send:
            await self.bot.wait_until_ready()
            for cid in channel_ids:
                ch = self.bot.get_channel(cid)
                if ch:
                    for emb in embeds_to_send:
                        try:
                            await ch.send(embed=emb)
                        except discord.Forbidden:
                            pass

    @match_monitor.before_loop
    async def before_monitor(self):
        await self.bot.wait_until_ready()


# ───────────────────────────────────────────
# Morning summary — standalone task (loop ทุก 1 นาที เช็คเวลาเอง)
# หลีกเลี่ยง tasks.loop(time=...) ที่มีปัญหา timezone กับ server ที่ไม่ใช่ UTC+7
# ───────────────────────────────────────────
class MorningSummaryTask:
    def __init__(self, cog: "WorldCupCog"):
        self.cog = cog
        self._sent_today: str = ""   # เก็บวันที่ส่งไปแล้ว เช่น "2026-06-10"

    async def run_forever(self):
        await self.cog.bot.wait_until_ready()
        while not self.cog.bot.is_closed():
            now_bkk = datetime.now(BKK)
            today_str = now_bkk.strftime("%Y-%m-%d")

            # ส่งเมื่อถึง 12:00 น. และยังไม่เคยส่งวันนี้
            if now_bkk.hour == 12 and now_bkk.minute == 0 and self._sent_today != today_str:
                self._sent_today = today_str
                await self._send_summary()

            await asyncio.sleep(30)   # เช็คทุก 30 วินาที แม่นยำกว่า 1 นาที

    async def _send_summary(self):
        try:
            channel_ids = await db.get_all_channel_ids()
        except Exception:
            channel_ids = [CHANNEL_ID] if CHANNEL_ID else []

        if not channel_ids:
            return

        session = await self.cog.get_session()
        date_from, date_to = _schedule_date_range()
        data = await fetch(session, f"/competitions/{COMPETITION_CODE}/matches?dateFrom={date_from}&dateTo={date_to}")
        matches = _filter_matches_in_window(data.get("matches", [])) if data else []
        embed = today_schedule_embed(matches, date_from, date_to)

        for cid in channel_ids:
            ch = self.cog.bot.get_channel(cid)
            if ch:
                try:
                    await ch.send(embed=embed)
                except discord.Forbidden:
                    pass


# ───────────────────────────────────────────
# Setup function (discord.py 2.x)
# ───────────────────────────────────────────
async def setup(bot: commands.Bot):
    # เริ่ม MySQL connection pool
    await db.init_pool()
    cog = WorldCupCog(bot)
    await bot.add_cog(cog)
    # start morning summary (asyncio loop)
    morning = MorningSummaryTask(cog)
    cog._morning_task = asyncio.create_task(morning.run_forever())
    print("[WorldCup] Cog registered (sync จะทำใน on_ready)")