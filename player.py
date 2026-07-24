#!/usr/bin/env python3
"""
NovosilkyTV — TV Playout Engine v5.2
Сумісно з Python 3.8
"""

from __future__ import annotations   # ← єдине, що рятує dict[str, float] у 3.8

import json
import logging
import re
import signal
import subprocess
import time
import atexit
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from threading import Thread, Lock
from typing import Optional                    # ← Optional залишається з typing

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("novosilkytv")

FFMPEG_LOG = open("/var/log/novosilkytv_ffmpeg.log", "ab")
atexit.register(FFMPEG_LOG.close)

from config import (
    KINO_DIR, LIVE_DIR, EPG_PATH, NOW_PATH, M3U_PATH,
    LOGO_PATH, FONT_PATH, CHANNEL_ID, CHANNEL_NAME,
    PUBLIC_BASE, HLS_URL, LOGO_URL,
    HLS_TIME, HLS_LIST_SIZE, VIDEO_BITRATE, AUDIO_BITRATE,
    BROADCAST_START,
)

# ─── Дурація файлів (кеш) ───────────────────────────────────────────────────

_duration_cache: dict[str, float] = {}      # ← працює завдяки __future__

def get_duration(filepath: str) -> Optional[float]:
    if filepath in _duration_cache:
        return _duration_cache[filepath]
    try:
        result = subprocess.run([
            "ffprobe", "-v", "quiet",
            "-show_entries", "format=duration",
            "-of", "csv=p=0", filepath
        ], capture_output=True, text=True, timeout=10)
        out = result.stdout.strip()
        val = float(out) if out else None
    except Exception:
        val = None

    if val is None or val <= 0:
        log.error(f"НЕ ВДАЛОСЯ визначити тривалість: {filepath} — виключено з розкладу")
        return None

    _duration_cache[filepath] = val
    return val

def clean_title(filename: str) -> str:
    name = Path(filename).stem
    name = name.replace(".", " ").replace("_", " ").replace("-", " ")
    for tag in ["WEB DLRip", "WEBRip", "HDRip", "BDRip", "BluRay",
                "x264", "x265", "AVC", "DUB", "VO", "720p", "1080p",
                "480p", "seleZen", "ExKinoRay", "Dub", "WEB"]:
        name = name.replace(tag, "").replace(tag.lower(), "")
    name = re.sub(r'\b20\d{2}\b', '', name)
    name = re.sub(r'\s+', ' ', name).strip()
    return name.title()

# ─── Сканування папки (з кешем) ─────────────────────────────────────────────

_movies_cache: list[dict] = []              # ← працює завдяки __future__
_last_scan: float = 0.0

def _natural_sort_key(path: Path):
    """Природне сортування: file2.mp4 < file10.mp4."""
    parts = re.split(r'(\d+)', path.name)
    return [int(p) if p.isdigit() else p.lower() for p in parts]

def scan_kino(force: bool = False) -> list[dict]:
    global _movies_cache, _last_scan
    now = time.time()
    if not force and now - _last_scan < 300:
        return _movies_cache

    exts = (".mp4", ".mkv", ".ts", ".avi", ".mov")
    files = sorted(
        [f for f in KINO_DIR.glob("*") if f.suffix.lower() in exts],
        key=_natural_sort_key
    )

    movies = []
    for f in files:
        dur = get_duration(str(f))
        if dur is None:
            continue
        movies.append({"title": clean_title(f.name), "file": str(f), "duration": dur})

    _movies_cache = movies
    _last_scan = time.time()
    log.info(f"Знайдено {len(movies)} файлів у {KINO_DIR}")
    return movies

# ─── Shared state: єдине джерело правди ────────────────────────────────────

@dataclass
class CurrentState:
    idx: int = 0
    movie: Optional[dict] = None        # ← Optional з typing — працює
    seek: float = 0.0
    started: Optional[float] = None

_current_lock = Lock()
CURRENT = CurrentState()

def set_current(idx: int, movie: dict, seek: float):
    with _current_lock:
        CURRENT.idx = idx
        CURRENT.movie = movie
        CURRENT.seek = seek
        CURRENT.started = time.time()

def get_current() -> CurrentState:
    with _current_lock:
        return CurrentState(
            idx=CURRENT.idx,
            movie=CURRENT.movie,
            seek=CURRENT.seek,
            started=CURRENT.started,
        )

# ─── Сигнал зупинки ─────────────────────────────────────────────────────────

_shutdown_requested = False

def _handle_shutdown(signum, frame):
    global _shutdown_requested
    _shutdown_requested = True
    log.info(f"Отримано сигнал {signum} → плановий стоп")

signal.signal(signal.SIGTERM, _handle_shutdown)
signal.signal(signal.SIGINT, _handle_shutdown)

# ─── Генерація статичних файлів ─────────────────────────────────────────────

def write_playlist_m3u():
    M3U_PATH.write_text(
        f'#EXTM3U url-tvg="{PUBLIC_BASE}/epg.xml" x-tvg-url="{PUBLIC_BASE}/epg.xml"\n'
        f'#EXTINF:-1 tvg-id="{CHANNEL_ID}" tvg-name="{CHANNEL_NAME}" '
        f'tvg-logo="{LOGO_URL}" group-title="Live",{CHANNEL_NAME}\n'
        f'{HLS_URL}\n',
        encoding="utf-8"
    )

def generate_epg(movies: list[dict]):
    if not movies:
        return
    total = sum(m["duration"] for m in movies)
    if total <= 0:
        return

    now      = datetime.utcnow()
    epg_from = now - timedelta(hours=2)
    epg_to   = now + timedelta(hours=72)

    elapsed = (epg_from - BROADCAST_START).total_seconds()
    if elapsed < 0:
        elapsed = 0.0
    pos = elapsed % total

    movie_idx = 0
    offset    = pos
    for i, m in enumerate(movies):
        if offset < m["duration"]:
            movie_idx = i
            break
        offset -= m["duration"]

    xml = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<tv generator-info-name="NovosilkyTV">',
        f'<channel id="{CHANNEL_ID}">',
        f'  <display-name>{CHANNEL_NAME}</display-name>',
        f'  <icon src="{LOGO_URL}"/>',
        '</channel>',
    ]

    current   = epg_from
    remaining = movies[movie_idx]["duration"] - offset
    stop      = current + timedelta(seconds=remaining)

    while current < epg_to:
        movie = movies[movie_idx]
        xml.append(
            f'<programme start="{current.strftime("%Y%m%d%H%M%S")} +0000" '
            f'stop="{stop.strftime("%Y%m%d%H%M%S")} +0000" '
            f'channel="{CHANNEL_ID}">'
        )
        xml.append(f'  <title lang="uk">{movie["title"]}</title>')
        xml.append(f'  <desc lang="uk">NovosilkyTV — {movie["title"]}</desc>')
        xml.append('</programme>')
        current   = stop
        movie_idx = (movie_idx + 1) % len(movies)
        stop      = current + timedelta(seconds=movies[movie_idx]["duration"])

    xml.append('</tv>')
    EPG_PATH.write_text("\n".join(xml), encoding="utf-8")
    log.info(f"EPG оновлено → {EPG_PATH}")

# ─── FFmpeg ─────────────────────────────────────────────────────────────────

def build_ffmpeg_cmd(movie: dict, seek: float) -> list[str]:
    # 1. Обрізання довгих назв ДО екранування
    title = movie["title"]
    if len(title) > 42:
        title = title[:39] + "..."

    # 2. Екранування — тільки потрібне для drawtext
    title = (title
             .replace("\\", "\\\\")     # бекслеш першим
             .replace("'", "\\'")
             .replace(":", "\\:")
             .replace("[", "\\[")
             .replace("]", "\\]")
             .replace(",", "\\,")
             .replace("%", "\\%"))

    font_bold = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

    filter_complex = (
        f"[1:v]scale=180:-1[logo];"
        f"[0:v]scale=1280:720[vid];"
        f"[vid][logo]overlay=W-w-35:20,"
        f"drawtext=fontfile={FONT_PATH}:"
        f"text='Зараз у етері':"
        f"fontsize=20:fontcolor=white:"
        f"shadowcolor=black@0.5:shadowx=2:shadowy=2:"
        f"x=W-tw-20:y=H-th-110,"
        f"drawtext=fontfile={font_bold}:"
        f"text='{title}':"
        f"fontsize=38:fontcolor=white:"
        f"shadowcolor=black@0.5:shadowx=2:shadowy=2:"
        f"x=W-tw-20:y=H-th-70,"
        f"drawtext=fontfile={FONT_PATH}:"
        f"text='Наш Telegram':"
        f"fontsize=18:fontcolor=white:"
        f"shadowcolor=black@0.5:shadowx=2:shadowy=2:"
        f"x=W-tw-20:y=H-th-40,"
        f"drawtext=fontfile={FONT_PATH}:"
        f"text='t.me/novosilkytb':"
        f"fontsize=22:fontcolor=white:"
        f"shadowcolor=black@0.5:shadowx=2:shadowy=2:"
        f"x=W-tw-20:y=H-th-20,"
        f"format=yuv420p[outv]"
    )

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-re"]

    if seek >= 1:
        cmd += ["-ss", str(int(seek))]

    cmd += [
        "-i", movie["file"],
        "-i", str(LOGO_PATH),
        "-filter_complex", filter_complex,
        "-map", "[outv]",
        "-map", "0:a?",
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-tune", "zerolatency",
        "-b:v", VIDEO_BITRATE,
        "-maxrate", "3000k",
        "-bufsize", "6000k",
        "-pix_fmt", "yuv420p",
        "-g", "50",
        "-keyint_min", "50",
        "-sc_threshold", "0",
        "-c:a", "aac",
        "-b:a", AUDIO_BITRATE,
        "-ac", "2",
        "-ar", "44100",
        "-f", "hls",
        "-hls_time",             str(HLS_TIME),
        "-hls_list_size",        str(HLS_LIST_SIZE),
        "-hls_flags",            "delete_segments+append_list+temp_file",
        "-hls_segment_filename", str(LIVE_DIR / "segment_%06d.ts"),
        str(LIVE_DIR / "index.m3u8"),
    ]
    return cmd

def stop_ffmpeg(proc):
    if not proc:
        return
    try:
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=10)
    except Exception:
        try:
            proc.kill()
            proc.wait()
        except Exception:
            pass

def _ensure_dead(proc):
    if not proc:
        return
    if proc.poll() is None:
        log.warning(f"FFmpeg (pid={proc.pid}) все ще живий після stop — форсую kill")
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception as e:
            log.error(f"Не вдалось гарантовано завершити ffmpeg pid={proc.pid}: {e}")

# ─── Thread Lock для безпечного оновлення списку ────────────────────────────

_movies_lock = Lock()

# ─── Фонові потоки ──────────────────────────────────────────────────────────

def epg_updater(movies: list):
    while True:
        time.sleep(6 * 3600)
        log.info("Планове оновлення EPG...")
        new = scan_kino(force=True)
        if new:
            with _movies_lock:
                movies.clear()
                movies.extend(new)
            generate_epg(new)

def now_updater():
    while True:
        try:
            cur = get_current()
            movie = cur.movie
            if movie and cur.started:
                real_elapsed = min(
                    cur.seek + (time.time() - cur.started),
                    movie["duration"],
                )
                payload = json.dumps({
                    "title":     movie["title"],
                    "file":      movie["file"],
                    "elapsed":   int(real_elapsed),
                    "remaining": int(max(0, movie["duration"] - real_elapsed)),
                    "duration":  int(movie["duration"]),
                    "updated":   datetime.utcnow().isoformat(),
                }, ensure_ascii=False, indent=2)
                tmp_path = NOW_PATH.with_suffix(".tmp")
                tmp_path.write_text(payload, encoding="utf-8")
                tmp_path.replace(NOW_PATH)
        except Exception as e:
            log.error(f"now_updater: {e}")
        time.sleep(10)

def rescan_updater(movies: list):
    while True:
        time.sleep(7200)
        new = scan_kino()
        with _movies_lock:
            old_files = [m["file"] for m in movies]
            new_files = [m["file"] for m in new]
            if new_files != old_files:
                log.info(f"Плейлист змінився: {len(new)} файлів (було {len(movies)})")
                movies.clear()
                movies.extend(new)
                generate_epg(new)

# ─── Головний цикл відтворення ──────────────────────────────────────────────

def compute_start_position(movies: list[dict]) -> tuple:
    """Викликається ОДИН РАЗ при старті/reboot."""
    total = sum(m["duration"] for m in movies)
    if total <= 0:
        return 0, 0.0

    elapsed = (datetime.now() - BROADCAST_START).total_seconds()
    if elapsed < 0:
        elapsed = 0.0
    pos = elapsed % total

    for idx, movie in enumerate(movies):
        if pos < movie["duration"]:
            return idx, pos
        pos -= movie["duration"]

    return 0, 0.0

def _wait_for_hls_start(idx_file: Path, timeout_sec: float = 10.0, poll_interval: float = 0.5) -> bool:
    attempts = int(timeout_sec / poll_interval)
    for _ in range(attempts):
        time.sleep(poll_interval)
        if idx_file.exists() and idx_file.stat().st_size > 0:
            has_segment = any(LIVE_DIR.glob("*.ts"))
            if has_segment:
                return True
    return False

def _cleanup_ts_segments():
    for ts_file in LIVE_DIR.glob("*.ts"):
        try:
            ts_file.unlink()
        except Exception:
            pass

def play_loop(movies: list[dict]):
    idx, seek = compute_start_position(movies)
    crash_count = 0

    while not _shutdown_requested:
        with _movies_lock:
            snap = list(movies)
        if not snap:
            time.sleep(5)
            continue

        idx = idx % len(snap)
        movie = dict(snap[idx])

        log.info(f"▶ {movie['title']} (seek: {int(seek)}s)")

        idx_file = LIVE_DIR / "index.m3u8"
        _cleanup_ts_segments()

        proc_start_time = time.time()
        ffmpeg_proc = subprocess.Popen(
            build_ffmpeg_cmd(movie, seek),
            stdout=subprocess.DEVNULL,
            stderr=FFMPEG_LOG,
        )

        started_ok = _wait_for_hls_start(idx_file, timeout_sec=10.0)
        if started_ok:
            set_current(idx, movie, seek)
        else:
            log.warning("index.m3u8/сегменти не з'явились — можлива помилка FFmpeg")
            set_current(idx, movie, seek)

        ret = None
        while ret is None:
            try:
                ret = ffmpeg_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                if _shutdown_requested:
                    break
                continue

        if _shutdown_requested:
            log.info("Плановий стоп: FFmpeg зупинено, завершую play_loop")
            stop_ffmpeg(ffmpeg_proc)
            _ensure_dead(ffmpeg_proc)
            return

        played_now = time.time() - proc_start_time

        if not started_ok or ret != 0:
            crash_count += 1
            wait = min(crash_count * 5, 30)
            log.warning(f"FFmpeg завершився з кодом {ret} (#{crash_count}) → чекаю {wait}с")
            seek = min(seek + played_now, movie["duration"])
            time.sleep(wait)
            continue

        crash_count = 0
        idx += 1
        seek = 0.0

# ─── Main ────────────────────────────────────────────────────────────────────

def main():
    LIVE_DIR.mkdir(parents=True, exist_ok=True)
    EPG_PATH.parent.mkdir(parents=True, exist_ok=True)

    log.info("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    log.info("  NovosilkyTV — TV Playout Engine v5.2")
    log.info(f"  Медіа : {KINO_DIR}")
    log.info(f"  Live  : {LIVE_DIR}")
    log.info("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")

    movies = scan_kino(force=True)
    if not movies:
        log.error(f"Немає файлів у {KINO_DIR}")
        return

    generate_epg(movies)
    write_playlist_m3u()

    Thread(target=epg_updater,    args=(movies,), daemon=True).start()
    Thread(target=now_updater,    daemon=True).start()
    Thread(target=rescan_updater, args=(movies,), daemon=True).start()

    play_loop(movies)

if __name__ == "__main__":
    main()
