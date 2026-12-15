import asyncio
import json
import logging

import aiohttp

log = logging.getLogger("srtbot.gemini")

LANG_NAMES = {
    "uz": "Uzbek (Latin script, natural spoken O'zbek tili)",
    "ru": "Russian",
    "en": "English",
}

SYSTEM = (
    "You are a professional subtitle translator. You receive a JSON array of subtitle lines. "
    "Translate every item into the target language, keeping meaning, tone and names. "
    "Keep line breaks (\\n) and formatting tags like <i> unchanged. Do not merge, split, add or drop items. "
    "Return ONLY a JSON array of strings with exactly the same number of items in the same order."
)

SAFETY = [{"category": c, "threshold": "BLOCK_NONE"} for c in (
    "HARM_CATEGORY_HARASSMENT", "HARM_CATEGORY_HATE_SPEECH",
    "HARM_CATEGORY_SEXUALLY_EXPLICIT", "HARM_CATEGORY_DANGEROUS_CONTENT")]


class GeminiError(Exception):
    def __init__(self, msg, fatal=False):
        super().__init__(msg)
        self.fatal = fatal


class GeminiTranslator:
    def __init__(self, api_key: str, model: str):
        self.api_key = api_key
        self.model = model

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    async def translate(self, texts: list[str], lang: str, progress=None) -> tuple[list[str], int]:
        """(tarjima, tarjima qilinmay qolgan qatorlar soni)"""
        lang_name = LANG_NAMES.get(lang, lang)
        chunks, cur, size = [], [], 0
        for t in texts:
            if cur and (len(cur) >= 60 or size + len(t) > 5000):
                chunks.append(cur)
                cur, size = [], 0
            cur.append(t)
            size += len(t)
        if cur:
            chunks.append(cur)

        result: list[str] = []
        failed = [0]
        timeout = aiohttp.ClientTimeout(total=120)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for i, chunk in enumerate(chunks, 1):
                result += await self._chunk(session, chunk, lang_name, failed)
                if progress:
                    await progress(i, len(chunks))
        return result, failed[0]

    async def _chunk(self, session, items, lang_name, failed) -> list[str]:
        for attempt in range(4):
            try:
                out = await self._call(session, items, lang_name)
                if len(out) == len(items):
                    return out
                log.warning("Gemini qator soni mos kelmadi: %s != %s", len(out), len(items))
            except GeminiError as e:
                if e.fatal:
                    raise
                log.warning("Gemini xato (urinish %s): %s", attempt + 1, e)
                await asyncio.sleep(2 ** attempt)
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                log.warning("Tarmoq xatosi: %s", e)
                await asyncio.sleep(2 ** attempt)
        if len(items) > 1:
            mid = len(items) // 2
            return (await self._chunk(session, items[:mid], lang_name, failed)
                    + await self._chunk(session, items[mid:], lang_name, failed))
        failed[0] += 1
        return items

    async def _call(self, session, items, lang_name) -> list[str]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        payload = {
            "systemInstruction": {"parts": [{"text": SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text":
                f"Target language: {lang_name}\nItems: {len(items)}\n" + json.dumps(items, ensure_ascii=False)}]}],
            "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
            "safetySettings": SAFETY,
        }
        async with session.post(url, json=payload, headers={"x-goog-api-key": self.api_key}) as r:
            body = await r.text()
            if r.status in (400, 401, 403, 404):
                raise GeminiError(f"Gemini API xatosi {r.status}: kalit yoki model nomini tekshiring", fatal=True)
            if r.status != 200:
                raise GeminiError(f"HTTP {r.status}")
        try:
            data = json.loads(body)
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            arr = json.loads(text)
        except (KeyError, IndexError, ValueError):
            raise GeminiError("Javobni o'qib bo'lmadi")
        if not isinstance(arr, list):
            raise GeminiError("Javob massiv emas")
        return [str(x) for x in arr]
