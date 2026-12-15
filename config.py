import os
import re
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

DATA_DIR = BASE_DIR / "data"
TMP_DIR = BASE_DIR / "tmp"
LOGO_PATH = BASE_DIR / "assets" / "logo.png"


def _ids(value: str) -> set[int]:
    return {int(x) for x in re.split(r"[,\s]+", value.strip()) if x.isdigit()}


API_ID = int(os.getenv("API_ID") or 0)
API_HASH = os.getenv("API_HASH", "").strip()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = _ids(os.getenv("ADMIN_IDS", ""))
ALLOWED_IDS = _ids(os.getenv("ALLOWED_IDS", ""))
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.0-flash").strip()
MAX_FILE_MB = int(os.getenv("MAX_FILE_MB") or 2000)
MAX_PARALLEL = max(1, int(os.getenv("MAX_PARALLEL") or 2))
JOB_TTL_MIN = max(5, int(os.getenv("JOB_TTL_MIN") or 30))


def validate() -> None:
    problems = []
    if not API_ID or not API_HASH:
        problems.append("API_ID / API_HASH to'ldirilmagan (https://my.telegram.org)")
    if not BOT_TOKEN:
        problems.append("BOT_TOKEN to'ldirilmagan (@BotFather)")
    if not ADMIN_IDS:
        problems.append("ADMIN_IDS to'ldirilmagan (kamida bitta admin ID kerak)")
    if problems:
        raise SystemExit(".env xatolari:\n - " + "\n - ".join(problems))