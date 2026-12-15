import asyncio
import json
from pathlib import Path

TEXT_CODECS = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text",
               "subviewer", "microdvd", "jacosub", "sami", "realtext", "subviewer1"}

LANGS = {
    "uzb": "O'zbek", "uz": "O'zbek", "eng": "English", "en": "English", "rus": "Русский", "ru": "Русский",
    "tur": "Türkçe", "jpn": "日本語", "kor": "한국어", "ara": "العربية", "spa": "Español",
    "fre": "Français", "fra": "Français", "ger": "Deutsch", "deu": "Deutsch", "ita": "Italiano",
    "chi": "中文", "zho": "中文", "por": "Português", "hin": "हिन्दी", "ukr": "Українська",
    "kaz": "Қазақша", "pol": "Polski", "und": "Noma'lum",
}


class MediaError(Exception):
    pass


async def _run(*args: str, timeout: int = 600) -> tuple[int, bytes, bytes]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
    except FileNotFoundError:
        raise MediaError("ffmpeg/ffprobe o'rnatilmagan")
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        raise MediaError("Amal juda uzoq davom etdi (timeout)")
    return proc.returncode, out, err


async def probe_subtitles(video: Path) -> list[dict]:
    code, out, err = await _run(
        "ffprobe", "-v", "error", "-print_format", "json", "-show_streams",
        "-select_streams", "s", str(video), timeout=120,
    )
    if code != 0:
        raise MediaError("Fayl video sifatida o'qilmadi (buzilgan yoki qo'llab-quvvatlanmaydi)")
    streams = []
    for s in json.loads(out or b"{}").get("streams", []):
        tags = {k.lower(): v for k, v in (s.get("tags") or {}).items()}
        lang = (tags.get("language") or "und").lower()
        codec = s.get("codec_name", "?")
        streams.append({
            "index": s["index"],
            "codec": codec,
            "lang": lang,
            "lang_name": LANGS.get(lang, lang.upper()),
            "title": tags.get("title", ""),
            "text": codec in TEXT_CODECS,
            "default": bool((s.get("disposition") or {}).get("default")),
        })
    return streams


async def extract_srt(video: Path, index: int, out: Path) -> None:
    code, _, err = await _run(
        "ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(video),
        "-map", f"0:{index}", "-c:s", "srt", str(out),
    )
    if code != 0 or not out.exists() or out.stat().st_size == 0:
        tail = err.decode(errors="replace").strip().splitlines()[-1:] or ["noma'lum xato"]
        raise MediaError(f"Subtitrni ajratib bo'lmadi: {tail[0]}")
