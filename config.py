# ─── NovosilkyTV — Конфіг ──────────────────────────────────────────────────────
# Всі налаштування тут. При зміні домену — міняємо тільки цей файл.

from pathlib import Path
from datetime import datetime

# ── Папки ──────────────────────────────────────────────────────────────────────
# ✅ freebuff #5: /opt/tv/media замість домашньої папки
KINO_DIR  = Path("/opt/tv/media")
LIVE_DIR  = Path("/opt/tv/live")
EPG_PATH  = Path("/opt/tv/epg.xml")
NOW_PATH  = Path("/opt/tv/now.json")
M3U_PATH  = Path("/opt/tv/playlist.m3u")
LOGO_PATH = Path("/opt/tv/assets/novosilkytv.png")
FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

# ── Канал ──────────────────────────────────────────────────────────────────────
CHANNEL_ID   = "DOMAIN"
CHANNEL_NAME = "DOMAIN"

# ── Домен — міняємо тут при зміні ─────────────────────────────────────────────
# ✅ freebuff #6: всі URL в одному місці
DOMAIN     = "DOMAIN"
PUBLIC_BASE = f"http://{DOMAIN}:8080"
HLS_URL     = f"http://{DOMAIN}:8080/live/index.m3u8"
LOGO_URL    = f"https://{DOMAIN}/logos/DOMAIN.png"

# ── FFmpeg / HLS ───────────────────────────────────────────────────────────────
HLS_TIME      = 2
HLS_LIST_SIZE = 4
VIDEO_BITRATE = "2500k"
AUDIO_BITRATE = "128k"

# ── Старт ефіру (минула дата — щоб elapsed > 0) ───────────────────────────────
BROADCAST_START = datetime(2024, 1, 1, 0, 0, 0)
