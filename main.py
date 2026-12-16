"""SRT Extractor Bot (Telethon / MTProto) — 2 GB gacha videolardan subtitr ajratadi."""
import asyncio
import html
import logging
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path

from telethon import Button, TelegramClient, errors, events, functions, types

import config as cfg
import media
import srt_utils
from database import Database
from gemini import GeminiError, GeminiTranslator

cfg.DATA_DIR.mkdir(exist_ok=True)
cfg.TMP_DIR.mkdir(exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(),
        RotatingFileHandler(cfg.DATA_DIR / "bot.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"),
    ],
)
log = logging.getLogger("srtbot")

# ---- global holatlar (main() da to'ldiriladi) ----
client: TelegramClient
db: Database
translator: GeminiTranslator
sem: asyncio.Semaphore

jobs: dict[str, "Job"] = {}
busy: set[int] = set()            # bir vaqtda bitta fayl/foydalanuvchi
admin_state: dict[int, str] = {}  # admin_id -> "add" | "bc"
pending_bc: dict[int, str] = {}
last_request: dict[int, float] = {}
PAGE = 8


@dataclass
class Job:
    id: str
    user_id: int
    name: str
    size: int
    dir: Path
    video: Path
    streams: list = field(default_factory=list)
    srts: dict = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    touched: float = field(default_factory=time.time)

    def stream(self, idx):
        return next((s for s in self.streams if s["index"] == idx), None)


# ---------------- yordamchi funksiyalar ----------------
def esc(s) -> str:
    return html.escape(str(s))


def human(n: float) -> str:
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return f"{n:.0f} B" if u == "B" else f"{n:.1f} {u}"
        n /= 1024


def is_admin(uid: int) -> bool:
    return uid in cfg.ADMIN_IDS


def allowed(uid: int) -> bool:
    return is_admin(uid) or db.is_allowed(uid)


def user_label(row) -> str:
    name = row["first_name"] or ""
    un = f"@{row['username']}" if row["username"] else ""
    return (f"{name} {un}".strip() or "—") + f" · {row['id']}"


def safe_name(s: str) -> str:
    return re.sub(r"[^\w.\- ]", "_", s, flags=re.UNICODE).strip() or "subtitle"


async def render(event, text, buttons=None):
    """Callback bo'lsa tahrirlaydi, aks holda yangi xabar yuboradi."""
    try:
        if isinstance(event, events.CallbackQuery.Event):
            await event.edit(text, buttons=buttons, parse_mode="html")
        else:
            await event.respond(text, buttons=buttons, parse_mode="html")
    except errors.MessageNotModifiedError:
        pass


class Progress:
    def __init__(self, msg, title):
        self.msg, self.title = msg, title
        self.last = 0.0
        self.t0 = time.monotonic()

    async def __call__(self, cur, total):
        now = time.monotonic()
        if cur < total and now - self.last < 3:
            return
        self.last = now
        pct = cur * 100 / total if total else 0
        bar = "█" * int(pct // 10) + "░" * (10 - int(pct // 10))
        speed = cur / max(now - self.t0, 0.1)
        try:
            await self.msg.edit(f"{self.title}\n<code>{bar}</code> {pct:.0f}%\n"
                                f"{human(cur)} / {human(total)} · {human(speed)}/s", parse_mode="html")
        except Exception:
            pass


def drop_job(jid: str):
    job = jobs.pop(jid, None)
    if job:
        shutil.rmtree(job.dir, ignore_errors=True)


async def janitor():
    while True:
        await asyncio.sleep(60)
        now = time.time()
        for jid, job in list(jobs.items()):
            if now - job.touched > cfg.JOB_TTL_MIN * 60:
                drop_job(jid)
                log.info("Job %s muddati tugadi, tozalandi", jid)


# ---------------- matnlar ----------------
WELCOME = (
    "👋 <b>Salom, {name}!</b>\n\n"
    "Men videodan <b>SRT subtitrlarini</b> ajratib beraman.\n\n"
    "📥 <b>Qanday ishlatiladi:</b>\n"
    "1. Menga MKV (yoki MP4/AVI…) video yuboring — fayl sifatida ham bo'ladi\n"
    "2. Videodagi subtitr treklaridan keraklisini tanlang\n"
    "3. .srt faylni oling{gem}\n\n"
    "Buyruqlar: /help · /id"
)
GEM_LINE = "\n4. Xohlasangiz Gemini AI orqali o'zbek/rus/ingliz tiliga tarjima qiling 🌐"


# ---------------- foydalanuvchi qismi ----------------
async def deny(event):
    uid = event.sender_id
    await event.respond(
        "🔒 <b>Bu bot yopiq.</b>\nFoydalanish uchun admin ruxsati kerak.\n\n"
        f"Sizning ID: <code>{uid}</code>",
        buttons=[[Button.inline("🙋 Ruxsat so'rash", "req")]], parse_mode="html")


async def send_start(event, name):
    gem = GEM_LINE if translator.enabled else ""
    buttons = [[Button.inline("⚙️ Admin panel", "adm:new")]] if is_admin(event.sender_id) else None
    text = WELCOME.format(name=esc(name), gem=gem)
    if cfg.LOGO_PATH.exists():
        await client.send_file(event.chat_id, str(cfg.LOGO_PATH), caption=text, buttons=buttons, parse_mode="html")
    else:
        await event.respond(text, buttons=buttons, parse_mode="html")


def stream_line(n, s) -> str:
    mark = "✅" if s["text"] else "❌"
    title = f" — {esc(s['title'])}" if s["title"] else ""
    dflt = " ⭐" if s["default"] else ""
    note = "" if s["text"] else " (rasmli, ajratib bo'lmaydi)"
    return f"{mark} <b>{n}.</b> {esc(s['lang_name'])}{title} <i>[{esc(s['codec'])}]</i>{dflt}{note}"


def menu_buttons(job: Job):
    rows = []
    usable = [s for s in job.streams if s["text"]]
    for n, s in enumerate(job.streams, 1):
        if s["text"]:
            rows.append([Button.inline(f"📝 {n}. {s['lang_name']}", f"dl:{job.id}:{s['index']}")])
    if len(usable) > 1:
        rows.append([Button.inline("📦 Hammasini olish", f"all:{job.id}")])
    rows.append([Button.inline("🗑 Tozalash", f"fin:{job.id}")])
    return rows


def tr_buttons(job_id, idx):
    rows = []
    if translator.enabled:
        rows.append([Button.inline("🇺🇿 O'zbekcha", f"tr:{job_id}:{idx}:uz"),
                     Button.inline("🇷🇺 Русский", f"tr:{job_id}:{idx}:ru"),
                     Button.inline("🇬🇧 English", f"tr:{job_id}:{idx}:en")])
    rows.append([Button.inline("⬅️ Treklar", f"menu:{job_id}"), Button.inline("🗑 Tozalash", f"fin:{job_id}")])
    return rows


async def show_menu(target, job: Job):
    text = f"🎞 <b>{esc(job.name)}</b> · {human(job.size)}\n\nTopilgan subtitr treklari:\n\n"
    text += "\n".join(stream_line(n, s) for n, s in enumerate(job.streams, 1))
    text += f"\n\n⏱ Fayl {cfg.JOB_TTL_MIN} daqiqadan so'ng avtomatik o'chiriladi."
    await render(target, text, menu_buttons(job))


def srt_path(job: Job, st: dict) -> Path:
    same = [s for s in job.streams if s["lang"] == st["lang"]]
    stem = safe_name(Path(job.name).stem)[:80]
    suffix = f"_{st['index']}" if len(same) > 1 else ""
    return job.dir / f"{stem}.{safe_name(st['lang'])}{suffix}.srt"


async def ensure_srt(job: Job, idx: int) -> Path:
    async with job.lock:
        job.touched = time.time()
        if idx in job.srts and job.srts[idx].exists():
            return job.srts[idx]
        if not job.video.exists():
            raise media.MediaError("Subtitr fayli topilmadi. Videoni qayta yuboring.")
        out = srt_path(job, job.stream(idx))
        async with sem:
            await media.extract_srt(job.video, idx, out)
        job.srts[idx] = out
        return out


async def send_srt(chat_id, job: Job, idx: int) -> Path:
    path = await ensure_srt(job, idx)
    st = job.stream(idx)
    count = len(srt_utils.parse_srt(path.read_text("utf-8", errors="replace")))
    await client.send_file(
        chat_id, str(path), force_document=True, parse_mode="html",
        caption=f"✅ <b>{esc(st['lang_name'])}</b> · {count} ta subtitr qatori")
    db.log_job(job.user_id, job.name, job.size, f"extract:{st['lang']}")
    return path


HEAD_CHUNKS = 16  # ~8 MB: trek ro'yxatini o'qish uchun fayl boshi yetarli


def is_matroska(f, ext: str) -> bool:
    mime = (f.mime_type or "").lower()
    return ext.lower() in {".mkv", ".webm", ".mka"} or "matroska" in mime or "webm" in mime


async def stream_extract(message, job: Job, status) -> bool:
    """Videoni diskka saqlamasdan, oqim bilan ffmpeg ga uzatib subtitrlarni ajratadi.
    True -> tayyor; False -> oddiy (diskka yuklash) usuliga o'tish kerak."""
    head = job.dir / "head.bin"
    try:
        with open(head, "wb") as fh:
            async for chunk in client.iter_download(message.media, limit=HEAD_CHUNKS):
                fh.write(chunk)
        try:
            streams = await media.probe_subtitles(head)
        except media.MediaError:
            return False
    finally:
        head.unlink(missing_ok=True)

    if not streams and job.size > HEAD_CHUNKS * 512 * 1024:
        return False  # fayl boshidan trek topilmadi — ishonch uchun to'liq tekshiramiz
    job.streams = streams
    text = [s for s in streams if s["text"]]
    if not text:
        return True

    outs = {}
    cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", "pipe:0"]
    for s in text:
        out = srt_path(job, s)
        outs[s["index"]] = out
        cmd += ["-map", f"0:{s['index']}", "-c:s", "srt", str(out)]

    proc = await asyncio.create_subprocess_exec(
        *cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE)
    err_task = asyncio.create_task(proc.stderr.read())
    prog = Progress(status, "📥 Yuklab olinmoqda (diskka saqlanmaydi)")
    got = 0
    try:
        try:
            async for chunk in client.iter_download(message.media):
                proc.stdin.write(chunk)
                await proc.stdin.drain()
                got += len(chunk)
                await prog(got, job.size)
        except (BrokenPipeError, ConnectionResetError):
            pass  # ffmpeg erta tugadi — sababi stderr da
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass
        await asyncio.wait_for(proc.wait(), 300)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
        raise
    err = (await err_task).decode(errors="replace").strip()

    for s in text:
        out = outs[s["index"]]
        if out.exists() and out.stat().st_size > 0:
            job.srts[s["index"]] = out
        else:
            s["text"] = False  # bu trekni ajratib bo'lmadi
    if not job.srts:
        tail = err.splitlines()[-1] if err else "noma'lum xato"
        raise media.MediaError(f"Subtitrni ajratib bo'lmadi: {tail}")
    return True


async def handle_media(event):
    uid = event.sender_id
    f = event.message.file
    if f.size and f.size > cfg.MAX_FILE_MB * 1024 * 1024:
        await event.reply(f"❌ Fayl juda katta. Maksimum: {cfg.MAX_FILE_MB} MB")
        return
    if uid in busy:
        await event.reply("⏳ Avvalgi faylingiz hali ishlanmoqda. Iltimos, kuting.")
        return
    busy.add(uid)
    job = None
    status = await event.reply("⏳ Navbatda…")
    try:
        async with sem:
            name = f.name or f"video{f.ext or '.mkv'}"
            ext = Path(name).suffix or f.ext or ".mkv"
            jid = uuid.uuid4().hex[:8]
            jdir = cfg.TMP_DIR / jid
            jdir.mkdir(parents=True)
            job = Job(jid, uid, name, f.size or 0, jdir, jdir / f"input{ext}")
            jobs[jid] = job
            await status.edit("📥 Yuklab olinmoqda…")
            streamed = False
            if is_matroska(f, ext):
                streamed = await stream_extract(event.message, job, status)
                if not streamed:
                    log.info("Oqim usuli mos kelmadi, diskka yuklanadi: %s", name)
                    job.streams, job.srts = [], {}
            if not streamed:
                await client.download_media(event.message, file=str(job.video),
                                            progress_callback=Progress(status, "📥 Yuklab olinmoqda"))
                await status.edit("🔎 Subtitrlar qidirilmoqda…")
                job.streams = await media.probe_subtitles(job.video)
        job.touched = time.time()
        if not job.streams:
            await status.edit("😕 Bu videoda subtitr treki topilmadi.\n"
                              "(Subtitr videoga qotirib yozilgan bo'lishi mumkin — uni ajratib bo'lmaydi.)")
            drop_job(job.id)
            return
        usable = [s for s in job.streams if s["text"]]
        if not usable:
            await status.edit("😕 Subtitrlar faqat rasm formatida (PGS/VobSub) — ularni SRT ga aylantirib bo'lmaydi "
                              "(OCR kerak).")
            drop_job(job.id)
            return
        if len(usable) == 1 and len(job.streams) == 1:
            idx = usable[0]["index"]
            await status.edit("⚙️ Subtitr ajratilmoqda…")
            await send_srt(event.chat_id, job, idx)
            await status.delete()
            await event.respond("Yana nima qilamiz?", buttons=tr_buttons(job.id, idx))
        else:
            await status.delete()
            await show_menu(event, job)
    except media.MediaError as e:
        await status.edit(f"❌ {esc(e)}", parse_mode="html")
        if job:
            drop_job(job.id)
    except Exception:
        log.exception("handle_media xatosi")
        try:
            await status.edit("❌ Kutilmagan xato yuz berdi. Qayta urinib ko'ring.")
        except Exception:
            pass
        if job:
            drop_job(job.id)
    finally:
        busy.discard(uid)


def get_job(parts_id, uid):
    job = jobs.get(parts_id)
    if job and job.user_id == uid:
        job.touched = time.time()
        return job
    return None


async def cb_user(event, parts):
    uid = event.sender_id
    cmd = parts[0]
    job = get_job(parts[1], uid) if len(parts) > 1 else None
    if not job:
        await event.answer("⌛ Muddati tugagan. Videoni qayta yuboring.", alert=True)
        return

    if cmd == "menu":
        await show_menu(event, job)
    elif cmd == "fin":
        drop_job(job.id)
        await event.edit("🗑 Tozalandi. Yangi video yuborishingiz mumkin.")
    elif cmd == "dl":
        idx = int(parts[2])
        await event.answer("⚙️ Ajratilmoqda…")
        try:
            await send_srt(event.chat_id, job, idx)
        except media.MediaError as e:
            await event.respond(f"❌ {esc(e)}", parse_mode="html")
            return
        await event.respond("Tarjima qilasizmi yoki boshqa trek olasizmi?", buttons=tr_buttons(job.id, idx))
    elif cmd == "all":
        await event.answer("📦 Hammasi ajratilmoqda…")
        for s in [s for s in job.streams if s["text"]]:
            try:
                await send_srt(event.chat_id, job, s["index"])
            except media.MediaError as e:
                await event.respond(f"❌ {esc(s['lang_name'])}: {esc(e)}", parse_mode="html")
    elif cmd == "tr":
        await do_translate(event, job, int(parts[2]), parts[3])


async def do_translate(event, job: Job, idx: int, lang: str):
    uid = event.sender_id
    if not translator.enabled:
        await event.answer("Tarjima o'chirilgan.", alert=True)
        return
    if uid in busy:
        await event.answer("⏳ Avvalgi amal tugashini kuting.", alert=True)
        return
    busy.add(uid)
    await event.answer("🌐 Tarjima boshlandi…")
    status = await event.respond("🌐 Tarjima tayyorlanmoqda…")
    try:
        path = await ensure_srt(job, idx)
        entries = srt_utils.parse_srt(path.read_text("utf-8", errors="replace"))
        if not entries:
            await status.edit("❌ Subtitr bo'sh.")
            return

        async def prog(done, total):
            try:
                await status.edit(f"🌐 Gemini tarjima qilmoqda… {done}/{total} bo'lak")
            except Exception:
                pass

        translated, failed = await translator.translate([t for _, t in entries], lang, prog)
        out_entries = [(tm, tx) for (tm, _), tx in zip(entries, translated)]
        out = job.dir / f"{path.stem}.{lang}.srt"
        out.write_text(srt_utils.build_srt(out_entries), encoding="utf-8")
        note = f"\n⚠️ {failed} ta qator tarjima qilinmadi (asl holida qoldi)" if failed else ""
        await client.send_file(event.chat_id, str(out), force_document=True,
                               caption=f"✅ Tarjima tayyor ({lang.upper()}) · {len(out_entries)} qator{note}")
        db.log_job(uid, job.name, job.size, f"tr:{lang}")
        await status.delete()
    except GeminiError as e:
        await status.edit(f"❌ {esc(e)}", parse_mode="html")
    except Exception:
        log.exception("Tarjima xatosi")
        await status.edit("❌ Tarjima vaqtida xato yuz berdi.")
    finally:
        busy.discard(uid)


# ---------------- admin qismi ----------------
def admin_home_buttons():
    return [
        [Button.inline("👥 Foydalanuvchilar", "adm:list:0"), Button.inline("➕ Qo'shish", "adm:add")],
        [Button.inline("📊 Statistika", "adm:stats"), Button.inline("📢 Xabar yuborish", "adm:bc")],
    ]


async def admin_home(event):
    await render(event, "⚙️ <b>Admin panel</b>\n\nBotdan foydalanuvchilarni boshqaring.", admin_home_buttons())


async def admin_list(event, page):
    total = db.count_users()
    page = max(0, min(page, max(0, (total - 1) // PAGE)))
    rows = db.list_users(page * PAGE, PAGE)
    text = f"👥 <b>Ruxsat berilganlar:</b> {total}\n"
    text += "\n(ro'yxat bo'sh — «➕ Qo'shish» orqali qo'shing)" if not rows else "\nO'chirish uchun bosing:"
    buttons = [[Button.inline(f"❌ {user_label(r)}"[:60], f"adm:rm:{r['id']}:{page}")] for r in rows]
    nav = []
    if page > 0:
        nav.append(Button.inline("◀️", f"adm:list:{page - 1}"))
    if (page + 1) * PAGE < total:
        nav.append(Button.inline("▶️", f"adm:list:{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([Button.inline("🏠 Bosh sahifa", "adm:home")])
    await render(event, text, buttons)


async def cb_admin(event, parts):
    uid = event.sender_id
    act = parts[1] if len(parts) > 1 else "home"
    if act == "home":
        admin_state.pop(uid, None)
        await admin_home(event)
    elif act == "list":
        await admin_list(event, int(parts[2]))
    elif act == "rm":
        target, page = int(parts[2]), parts[3]
        row = db._q("SELECT * FROM users WHERE id=?", (target,))
        label = user_label(row[0]) if row else str(target)
        await render(event, f"❓ <b>{esc(label)}</b> ruxsatini o'chirasizmi?",
                     [[Button.inline("✅ Ha, o'chirish", f"adm:rmy:{target}:{page}"),
                       Button.inline("↩️ Yo'q", f"adm:list:{page}")]])
    elif act == "rmy":
        target = int(parts[2])
        db.remove_user(target)
        await event.answer("O'chirildi ✅")
        await admin_list(event, int(parts[3]))
    elif act == "add":
        admin_state[uid] = "add"
        await render(event,
                     "➕ <b>Foydalanuvchi qo'shish</b>\n\nQuyidagilardan birini yuboring:\n"
                     "• Telegram ID (bir nechta bo'lsa — bo'sh joy bilan)\n• @username\n"
                     "• Foydalanuvchidan forward qilingan xabar\n\nBekor qilish: /cancel",
                     [[Button.inline("↩️ Bekor qilish", "adm:home")]])
    elif act == "stats":
        s = db.stats()
        await render(event,
                     f"📊 <b>Statistika</b>\n\n👥 Foydalanuvchilar: <b>{s['users']}</b>\n"
                     f"🎞 Bugungi ishlar: <b>{s['jobs_today']}</b>\n📦 Jami ishlar: <b>{s['jobs_total']}</b>\n"
                     f"🌐 Tarjimalar: <b>{s['translations']}</b>\n⚙️ Hozir faol: <b>{len(jobs)}</b>\n"
                     f"🤖 Gemini: <b>{'yoqilgan' if translator.enabled else 'o`chiq'}</b>",
                     [[Button.inline("🏠 Bosh sahifa", "adm:home")]])
    elif act == "bc":
        admin_state[uid] = "bc"
        await render(event, "📢 <b>Xabar yuborish</b>\n\nBarcha foydalanuvchilarga yuboriladigan matnni yozing.\n"
                            "Bekor qilish: /cancel", [[Button.inline("↩️ Bekor qilish", "adm:home")]])
    elif act == "bcgo":
        text = pending_bc.pop(uid, None)
        if not text:
            await event.answer("Xabar topilmadi", alert=True)
            return
        await event.answer("Yuborilmoqda…")
        ok = bad = 0
        for target in set(db.all_user_ids()) | cfg.ADMIN_IDS:
            try:
                await client.send_message(target, text)
                ok += 1
            except Exception:
                bad += 1
            await asyncio.sleep(0.05)
        await render(event, f"✅ Yuborildi: {ok}\n❌ Yetib bormadi: {bad}", [[Button.inline("🏠 Bosh sahifa", "adm:home")]])


async def resolve_targets(event, text):
    found, errs = [], []
    fwd = event.message.fwd_from
    if fwd:
        peer = getattr(fwd, "from_id", None)
        if peer is not None and hasattr(peer, "user_id"):
            found.append((peer.user_id, None, getattr(fwd, "from_name", None)))
        else:
            errs.append("Forward qilingan xabarda foydalanuvchi yashirin — ID yoki @username yuboring")
    for tok in ([] if fwd else re.split(r"[,\s]+", text)):
        if not tok:
            continue
        tok = re.sub(r"^https?://t\.me/", "@", tok)
        if tok.lstrip("-").isdigit():
            found.append((int(tok), None, None))
        elif re.fullmatch(r"@?[A-Za-z]\w{3,31}", tok):
            try:
                ent = await client.get_entity(tok if tok.startswith("@") else "@" + tok)
                found.append((ent.id, getattr(ent, "username", None), getattr(ent, "first_name", None)))
            except Exception:
                errs.append(f"{tok} topilmadi (ID bilan qo'shing)")
        else:
            errs.append(f"{tok} tushunarsiz")
    return found, errs


async def admin_input(event, state, text):
    uid = event.sender_id
    if state == "add":
        found, errs = await resolve_targets(event, text)
        lines = []
        for tid, un, fn in found:
            new = db.add_user(tid, un, fn, uid)
            lines.append(f"{'✅ Qo`shildi' if new else 'ℹ️ Allaqachon bor'}: <code>{tid}</code> {esc(fn or '')} {('@' + un) if un else ''}")
        lines += [f"⚠️ {esc(e)}" for e in errs]
        if not lines:
            lines = ["⚠️ Hech narsa topilmadi"]
        admin_state.pop(uid, None)
        await event.respond("\n".join(lines), parse_mode="html",
                            buttons=[[Button.inline("➕ Yana qo'shish", "adm:add"), Button.inline("🏠 Panel", "adm:home")]])
    elif state == "bc":
        pending_bc[uid] = text
        admin_state.pop(uid, None)
        await event.respond(f"📢 <b>Ko'rinishi:</b>\n\n{esc(text)}\n\n<b>{db.count_users()}</b> ta foydalanuvchiga yuborilsinmi?",
                            parse_mode="html",
                            buttons=[[Button.inline("✅ Yuborish", "adm:bcgo"), Button.inline("❌ Bekor", "adm:home")]])


async def cb_request(event):
    uid = event.sender_id
    if allowed(uid):
        await event.answer("Sizda allaqachon ruxsat bor ✅", alert=True)
        return
    if time.time() - last_request.get(uid, 0) < 600:
        await event.answer("So'rov yuborilgan. Admin javobini kuting ⏳", alert=True)
        return
    last_request[uid] = time.time()
    s = await event.get_sender()
    name = esc(getattr(s, "first_name", "") or "")
    un = f"@{s.username}" if getattr(s, "username", None) else "—"
    sent = 0
    for aid in cfg.ADMIN_IDS:
        try:
            await client.send_message(
                aid, f"🙋 <b>Ruxsat so'rovi</b>\n\nIsm: {name}\nUsername: {esc(un)}\nID: <code>{uid}</code>",
                parse_mode="html",
                buttons=[[Button.inline("✅ Ruxsat berish", f"ok:{uid}"), Button.inline("🚫 Rad etish", f"no:{uid}")]])
            sent += 1
        except Exception:
            pass
    await event.answer("So'rov adminga yuborildi ✅" if sent else "Adminga yetkazib bo'lmadi", alert=True)


async def cb_decision(event, parts):
    target = int(parts[1])
    if parts[0] == "ok":
        s = None
        try:
            s = await client.get_entity(target)
        except Exception:
            pass
        db.add_user(target, getattr(s, "username", None), getattr(s, "first_name", None), event.sender_id)
        await event.edit(f"✅ <code>{target}</code> ga ruxsat berildi.", parse_mode="html")
        try:
            await client.send_message(target, "🎉 Sizga ruxsat berildi! /start ni bosing.")
        except Exception:
            pass
    else:
        await event.edit(f"🚫 <code>{target}</code> rad etildi.", parse_mode="html")
        try:
            await client.send_message(target, "❌ Afsuski, so'rovingiz rad etildi.")
        except Exception:
            pass


# ---------------- asosiy handlerlar ----------------
async def on_message(event):
    if not event.is_private or event.out:
        return
    uid = event.sender_id
    text = (event.raw_text or "").strip()
    cmd = text.split()[0][1:].split("@")[0].lower() if text.startswith("/") else None

    if cmd == "id":
        await event.respond(f"🆔 Sizning ID: <code>{uid}</code>", parse_mode="html")
        return
    if not allowed(uid):
        await deny(event)
        return

    if is_admin(uid):
        await set_admin_commands(uid)
    sender = await event.get_sender()
    db.touch(uid, getattr(sender, "username", None), getattr(sender, "first_name", None))
    name = getattr(sender, "first_name", None) or "do'st"

    if cmd in ("start", "help"):
        admin_state.pop(uid, None)
        await send_start(event, name)
        return
    if cmd == "admin":
        if is_admin(uid):
            await admin_home(event)
        return
    if cmd == "cancel":
        admin_state.pop(uid, None)
        pending_bc.pop(uid, None)
        await event.respond("↩️ Bekor qilindi.")
        return

    state = admin_state.get(uid)
    if state and is_admin(uid) and text and not text.startswith("/"):
        await admin_input(event, state, text)
        return
    if state == "add" and event.message.fwd_from:
        await admin_input(event, state, text)
        return

    f = event.message.file
    if f:
        mime = (f.mime_type or "").lower()
        ext = (f.ext or "").lower()
        if mime.startswith("video/") or mime == "application/x-matroska" or ext in {
                ".mkv", ".mp4", ".avi", ".mov", ".webm", ".ts", ".m2ts", ".m4v", ".wmv", ".flv"}:
            await handle_media(event)
            return
        await event.respond("📎 Bu video emas. MKV/MP4 kabi video fayl yuboring.")
        return
    await event.respond("🎞 Menga video fayl yuboring (MKV tavsiya etiladi) — subtitrini ajratib beraman.")


async def on_callback(event):
    uid = event.sender_id
    try:
        parts = event.data.decode().split(":")
        cmd = parts[0]
        if cmd == "req":
            await cb_request(event)
        elif cmd in ("adm", "ok", "no"):
            if not is_admin(uid):
                await event.answer("Faqat admin uchun", alert=True)
            elif cmd == "adm":
                if len(parts) > 1 and parts[1] == "new":
                    admin_state.pop(uid, None)
                    await event.answer()
                    await event.respond("⚙️ <b>Admin panel</b>\n\nBotdan foydalanuvchilarni boshqaring.",
                                        buttons=admin_home_buttons(), parse_mode="html")
                else:
                    await cb_admin(event, parts)
            else:
                await cb_decision(event, parts)
        elif not allowed(uid):
            await event.answer("Ruxsat yo'q", alert=True)
        else:
            await cb_user(event, parts)
    except errors.MessageNotModifiedError:
        pass
    except Exception:
        log.exception("Callback xatosi")
        try:
            await event.answer("Xatolik yuz berdi", alert=True)
        except Exception:
            pass


# ---------------- bot profili (buyruqlar, tavsif) ----------------
ABOUT = "🎞 Videodan SRT subtitrlarini ajratib beruvchi yopiq bot"
DESCRIPTION = (
    "🎞 MKV/MP4 videodan subtitrlarni .srt fayl qilib ajratib beraman.\n\n"
    "• 2 GB gacha video\n• Bir nechta subtitr trekidan tanlash\n"
    "• Gemini AI orqali tarjima (🇺🇿 🇷🇺 🇬🇧)\n\n"
    "🔒 Bot yopiq: foydalanish uchun admin ruxsati kerak. Boshlash uchun /start ni bosing."
)
USER_CMDS = [
    types.BotCommand("start", "Botni ishga tushirish"),
    types.BotCommand("help", "Yordam"),
    types.BotCommand("id", "Mening Telegram ID'im"),
]
ADMIN_CMDS = USER_CMDS + [
    types.BotCommand("admin", "Admin panel"),
    types.BotCommand("cancel", "Amalni bekor qilish"),
]
admin_cmds_set: set[int] = set()


async def set_admin_commands(uid: int):
    """Adminga /admin buyrug'ini menyuda ko'rsatadi (boshqalar ko'rmaydi)."""
    if uid in admin_cmds_set:
        return
    try:
        peer = await client.get_input_entity(uid)
        await client(functions.bots.SetBotCommandsRequest(
            scope=types.BotCommandScopePeer(peer=peer), lang_code="", commands=ADMIN_CMDS))
        admin_cmds_set.add(uid)
    except Exception as e:
        log.debug("Admin buyruqlarini o'rnatib bo'lmadi (%s): %s", uid, e)


async def setup_profile():
    try:
        await client(functions.bots.SetBotCommandsRequest(
            scope=types.BotCommandScopeDefault(), lang_code="", commands=USER_CMDS))
        log.info("Buyruqlar menyusi o'rnatildi")
    except Exception as e:
        log.warning("Buyruqlarni o'rnatib bo'lmadi: %s", e)
    try:
        await client(functions.bots.SetBotInfoRequest(lang_code="", about=ABOUT, description=DESCRIPTION))
        log.info("Bot tavsifi o'rnatildi")
    except Exception as e:
        log.warning("Tavsifni o'rnatib bo'lmadi (BotFather orqali qo'ying): %s", e)
    for aid in cfg.ADMIN_IDS:
        await set_admin_commands(aid)


async def start_health_server():
    """Render/Koyeb kabi hostinglar Web Service uchun ochiq port talab qiladi."""
    port = os.getenv("PORT")
    if not port:
        return
    from aiohttp import web

    async def ok(_):
        return web.Response(text="OK")

    app = web.Application()
    app.router.add_get("/", ok)
    app.router.add_get("/health", ok)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(port)).start()
    log.info("Health-server %s portda ishlayapti", port)


async def main():
    global client, db, translator, sem
    cfg.validate()
    await start_health_server()
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise SystemExit(f"{tool} topilmadi. Uni o'rnating (README ga qarang).")
    shutil.rmtree(cfg.TMP_DIR, ignore_errors=True)
    cfg.TMP_DIR.mkdir(exist_ok=True)

    db = Database(cfg.DATA_DIR / "bot.db")
    for seed in cfg.ALLOWED_IDS:  # hosting diski o'chib ketsa ham ro'yxat tiklanadi
        db.add_user(seed, added_by=0)
    translator = GeminiTranslator(cfg.GEMINI_API_KEY, cfg.GEMINI_MODEL)
    sem = asyncio.Semaphore(cfg.MAX_PARALLEL)
    client = TelegramClient(str(cfg.DATA_DIR / "session"), cfg.API_ID, cfg.API_HASH)
    client.add_event_handler(on_message, events.NewMessage(incoming=True))
    client.add_event_handler(on_callback, events.CallbackQuery())

    await client.start(bot_token=cfg.BOT_TOKEN)
    me = await client.get_me()
    log.info("Bot ishga tushdi: @%s | adminlar: %s | Gemini: %s",
             me.username, sorted(cfg.ADMIN_IDS), "ON" if translator.enabled else "OFF")
    await setup_profile()
    asyncio.create_task(janitor())
    await client.run_until_disconnected()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass