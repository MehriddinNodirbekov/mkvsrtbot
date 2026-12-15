# 🎞 SRT Extractor Bot

Telegram bot: video (MKV/MP4…) ichidagi subtitrlarni **.srt** qilib ajratib beradi.
Faqat admin ruxsat bergan odamlar ishlata oladi. Ixtiyoriy: Gemini AI orqali tarjima.

## Imkoniyatlar
- 2 GB gacha video (MTProto/Telethon — oddiy Bot API dagi 20 MB limit yo'q)
- Bir nechta subtitr treki bo'lsa — tanlash menyusi yoki «Hammasini olish»
- Yuklash jarayoni progress-bar bilan
- ASS/SSA/SubRip/WebVTT/mov_text → SRT (UTF-8)
- Admin panel: foydalanuvchi qo'shish (ID, @username yoki forward), o'chirish, ro'yxat, statistika, ommaviy xabar
- Begona odam yozsa — «Ruxsat so'rash» tugmasi, admin bir tugma bilan tasdiqlaydi
- Gemini tarjima: 🇺🇿 / 🇷🇺 / 🇬🇧 (kalit bo'lmasa shu tugmalar chiqmaydi)
- Vaqtinchalik fayllar avtomatik tozalanadi, loglar `data/bot.log` da

## O'rnatish
1. **ffmpeg** o'rnating: `sudo apt install ffmpeg` (Windows: https://ffmpeg.org, PATH ga qo'shing)
2. `pip install -r requirements.txt`
3. `.env.example` ni `.env` ga nusxalab to'ldiring:
   - `API_ID`, `API_HASH` → https://my.telegram.org → API development tools
   - `BOT_TOKEN` → @BotFather
   - `ADMIN_IDS` → o'zingizning ID (botga `/id` yozing yoki @userinfobot)
   - `GEMINI_API_KEY` → ixtiyoriy
4. `python main.py`

Docker: `docker build -t srtbot . && docker run -d --restart=always --env-file .env -v $(pwd)/data:/app/data srtbot`

## Foydalanish
- Admin: `/admin` yoki /start dagi «⚙️ Admin panel» tugmasi
- Foydalanuvchi: videoni yuboradi → trekni tanlaydi → .srt oladi

## Eslatma
- Rasmli subtitrlar (PGS/VobSub, Blu-ray) SRT ga aylanmaydi (OCR kerak) — bot buni aytadi.
- Subtitr tekst formatida bo'lsa ham, video to'liq yuklab olinadi (subtitrlar fayl bo'ylab joylashgan).
- Logo: `assets/logo.png` ni o'zingiznikiga almashtirishingiz mumkin.
