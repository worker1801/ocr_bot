import os
import io
import json
import base64
import asyncio
import sqlite3
import html
import aiohttp
from datetime import date, datetime
from urllib.parse import quote
from PIL import Image
from dotenv import load_dotenv
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, BufferedInputFile, ReactionTypeEmoji

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
OCR_SPACE_API_KEY = os.getenv("OCR_SPACE_API_KEY")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

ADMIN_ID = 7388518036

BANNER_URL = "AgACAgIAAxkBAAOPazAKkHCTiAqnG2q37gnMF3QrkU0AAowoaxtj_IBJiSRTCoXyXscBAAMCAAN5AAM9BA"

BOT_LINK = "https://t.me/notescribe_bot"

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

OCR_SPACE_URL = "https://api.ocr.space/parse/image"
GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/"
    "models/gemini-3.5-flash-lite:generateContent"
)

# ===== БАЗА ДАННЫХ =====
DB_PATH = "reviews.db"


def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            rating INTEGER NOT NULL,
            text TEXT,
            created_at TEXT NOT NULL,
            approved INTEGER DEFAULT 0
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            text TEXT NOT NULL,
            kind TEXT DEFAULT 'ocr',
            created_at TEXT NOT NULL
        )
    """)
    conn.commit()
    conn.close()


def save_review(user_id: int, rating: int, text: str):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO reviews (user_id, rating, text, created_at) VALUES (?, ?, ?, ?)",
        (user_id, rating, text, datetime.now().isoformat()),
    )
    review_id = cur.lastrowid
    conn.commit()
    conn.close()
    return review_id


def has_review(user_id: int) -> bool:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM reviews WHERE user_id = ? LIMIT 1", (user_id,))
    row = cur.fetchone()
    conn.close()
    return row is not None


def approve_review(review_id: int):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("UPDATE reviews SET approved = 1 WHERE id = ?", (review_id,))
    conn.commit()
    conn.close()


def delete_review(review_id: int):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("DELETE FROM reviews WHERE id = ?", (review_id,))
    conn.commit()
    conn.close()


def get_approved_reviews(limit: int = 10):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "SELECT rating, text, created_at FROM reviews WHERE approved = 1 ORDER BY id DESC LIMIT ?",
        (limit,),
    )
    rows = cur.fetchall()
    conn.close()
    return rows


def get_reviews_stats():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT rating, approved FROM reviews")
    rows = cur.fetchall()
    conn.close()

    total = len(rows)
    approved = sum(1 for r, a in rows if a)
    pending = total - approved

    if total == 0:
        return {"total": 0, "approved": 0, "pending": 0, "avg": 0, "dist": {}}

    avg = sum(r for r, a in rows) / total
    dist = {}
    for r, a in rows:
        dist[r] = dist.get(r, 0) + 1

    return {
        "total": total,
        "approved": approved,
        "pending": pending,
        "avg": round(avg, 2),
        "dist": dist,
    }


def save_history(user_id: int, text: str, kind: str = "ocr"):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO history (user_id, text, kind, created_at) VALUES (?, ?, ?, ?)",
        (user_id, text, kind, datetime.now().isoformat()),
    )
    conn.commit()
    conn.close()


def get_history(user_id: int, limit: int = 5):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "SELECT id, text, kind, created_at FROM history WHERE user_id = ? ORDER BY id DESC LIMIT ?",
        (user_id, limit),
    )
    rows = cur.fetchall()
    conn.close()
    return rows


def get_history_item(item_id: int, user_id: int):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "SELECT id, text, kind, created_at FROM history WHERE id = ? AND user_id = ?",
        (item_id, user_id),
    )
    row = cur.fetchone()
    conn.close()
    return row


def delete_history(user_id: int):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("DELETE FROM history WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()


init_db()

# ===== ЛИМИТЫ =====
DAILY_LIMIT = 7
user_limits = {}
LAST_REQUEST = {}
COOLDOWN_SECONDS = 20
MAX_QUESTION_LEN = 1500

# ===== РЕЖИМЫ И ПОСЛЕДНИЙ ТЕКСТ =====
user_mode = {}
last_text = {}
last_result = {}

# ===== ТЕСТЫ =====
quiz_state = {}

# ===== ОТЗЫВЫ =====
review_state = {}

# ===== ВОПРОСЫ ПО КОНСПЕКТУ =====
asking_question = {}

# ===== РЕШЕНИЕ ТЕСТА =====
solving_test = {}

# ===== ФОРМУЛЫ =====
formulas_mode = {}

# ===== PDF =====
waiting_pdf = {}

# ===== ВЫБОР КОЛ-ВА ВОПРОСОВ =====
choosing_quiz_count = {}

# ===== СТАТИСТИКА =====
stats = {
    "total_photos": 0,
    "total_users": set(),
    "today_photos": 0,
    "today_users": set(),
    "today_date": date.today(),
}


def reset_daily_stats():
    today = date.today()
    if stats["today_date"] != today:
        stats["today_photos"] = 0
        stats["today_users"] = set()
        stats["today_date"] = today


def add_stats(user_id: int):
    reset_daily_stats()
    stats["total_photos"] += 1
    stats["total_users"].add(user_id)
    stats["today_photos"] += 1
    stats["today_users"].add(user_id)


def check_limit(user_id: int):
    today = date.today()
    data = user_limits.get(user_id)
    if not data or data["date"] != today:
        user_limits[user_id] = {"date": today, "count": 0}
        return True, DAILY_LIMIT
    remaining = DAILY_LIMIT - data["count"]
    return (remaining > 0), remaining


def increment_limit(user_id: int):
    today = date.today()
    data = user_limits.get(user_id)
    if not data or data["date"] != today:
        user_limits[user_id] = {"date": today, "count": 1}
    else:
        data["count"] += 1


def check_cooldown(user_id: int):
    now = datetime.now()
    last = LAST_REQUEST.get(user_id)
    if last:
        diff = (now - last).total_seconds()
        if diff < COOLDOWN_SECONDS:
            return False, int(COOLDOWN_SECONDS - diff)
    LAST_REQUEST[user_id] = now
    return True, 0


# ===== УТИЛИТЫ «ЖИВОСТИ» =====
async def typing(chat_id: int):
    try:
        await bot.send_chat_action(chat_id, "typing")
    except Exception:
        pass


async def react_ok(message: types.Message):
    try:
        await bot.set_message_reaction(
            message.chat.id,
            message.message_id,
            [ReactionTypeEmoji(emoji="✅")],
        )
    except Exception:
        pass


async def react_wait(message: types.Message):
    try:
        await bot.set_message_reaction(
            message.chat.id,
            message.message_id,
            [ReactionTypeEmoji(emoji="⏳")],
        )
    except Exception:
        pass


# ===== ОПОВЕЩЕНИЕ АДМИНУ =====
async def notify_admin(text: str):
    try:
        await bot.send_message(ADMIN_ID, f"⚠️ {text}")
    except Exception as e:
        print(f"Не удалось отправить уведомление: {e}")


# ===== OCR =====
def compress_image(image_bytes: bytes, max_size: int = 950_000) -> bytes:
    if len(image_bytes) <= max_size:
        return image_bytes
    img = Image.open(io.BytesIO(image_bytes))
    if img.mode != "RGB":
        img = img.convert("RGB")
    for quality in (90, 75, 60, 40):
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        if buf.tell() <= max_size:
            return buf.getvalue()
    img.thumbnail((1600, 1600))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=60)
    return buf.getvalue()


async def recognize_handwriting(image_bytes: bytes) -> str:
    headers = {"apikey": OCR_SPACE_API_KEY}
    form = aiohttp.FormData()
    form.add_field("file", image_bytes, filename="note.jpg", content_type="image/jpeg")
    form.add_field("language", "rus")
    form.add_field("OCREngine", "3")
    form.add_field("scale", "true")

    async with aiohttp.ClientSession() as session:
        async with session.post(OCR_SPACE_URL, data=form, headers=headers) as resp:
            if resp.status == 429:
                await notify_admin("OCR.space: лимит запросов исчерпан (429)")
                raise Exception("Лимит OCR исчерпан, попробуй позже")
            if resp.status != 200:
                error_text = await resp.text()
                await notify_admin(f"OCR.space error {resp.status}: {error_text[:300]}")
                raise Exception(f"OCR.space error {resp.status}: {error_text}")
            data = await resp.json()

    if data.get("IsErroredOnProcessing"):
        err = data.get("ErrorMessage")
        await notify_admin(f"OCR.space: {err}")
        raise Exception(f"OCR.space: {err}")

    parsed = data.get("ParsedResults", [])
    if not parsed:
        return ""
    return parsed[0].get("ParsedText", "").strip()


async def recognize_pdf(pdf_bytes: bytes) -> str:
    headers = {"apikey": OCR_SPACE_API_KEY}
    form = aiohttp.FormData()
    form.add_field("file", pdf_bytes, filename="document.pdf", content_type="application/pdf")
    form.add_field("language", "rus")
    form.add_field("OCREngine", "3")
    form.add_field("scale", "true")

    async with aiohttp.ClientSession() as session:
        async with session.post(OCR_SPACE_URL, data=form, headers=headers) as resp:
            if resp.status == 429:
                await notify_admin("OCR.space PDF: лимит запросов исчерпан (429)")
                raise Exception("Лимит OCR исчерпан, попробуй позже")
            if resp.status != 200:
                error_text = await resp.text()
                await notify_admin(f"OCR.space PDF error {resp.status}: {error_text[:300]}")
                raise Exception(f"OCR.space PDF error {resp.status}: {error_text}")
            data = await resp.json()

    if data.get("IsErroredOnProcessing"):
        err = data.get("ErrorMessage")
        await notify_admin(f"OCR.space PDF: {err}")
        raise Exception(f"OCR.space PDF: {err}")

    parsed = data.get("ParsedResults", [])
    if not parsed:
        return ""
    return parsed[0].get("ParsedText", "").strip()


# ===== GEMINI (текст) =====
async def ask_gemini(prompt: str, temperature: float = 0.3) -> str:
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": temperature},
    }

    async with aiohttp.ClientSession() as session:
        async with session.post(
            f"{GEMINI_URL}?key={GEMINI_API_KEY}", json=payload
        ) as resp:
            if resp.status == 429:
                await notify_admin("Gemini: лимит запросов исчерпан (429)")
                raise Exception("Лимит Gemini исчерпан, попробуй позже")
            if resp.status != 200:
                error_text = await resp.text()
                await notify_admin(f"Gemini error {resp.status}: {error_text[:300]}")
                raise Exception(f"Gemini error {resp.status}: {error_text}")
            data = await resp.json()

    try:
        return data["candidates"][0]["content"]["parts"][0]["text"].strip()
    except (KeyError, IndexError):
        await notify_admin("Gemini вернул пустой ответ")
        return ""


# ===== GEMINI VISION =====
async def solve_test(image_bytes: bytes) -> str:
    b64 = base64.b64encode(image_bytes).decode()

    payload = {
        "contents": [{
            "parts": [
                {
                    "text": (
                        "На изображении — тест или вопросы. Реши их.\n"
                        "Ответь на русском языке в формате:\n"
                        "1. <буква правильного ответа> — <краткое пояснение>\n"
                        "2. <буква> — <пояснение>\n"
                        "...\n\n"
                        "Если в вопросе нужно вписать ответ текстом — напиши ответ.\n"
                        "Если не видно условие — скажи об этом.\n"
                        "Не используй markdown, только HTML-теги <b> для номеров вопросов."
                    )
                },
                {
                    "inline_data": {
                        "mime_type": "image/jpeg",
                        "data": b64,
                    }
                }
            ]
        }],
        "generationConfig": {"temperature": 0.2},
    }

    async with aiohttp.ClientSession() as session:
        async with session.post(
            f"{GEMINI_URL}?key={GEMINI_API_KEY}", json=payload
        ) as resp:
            if resp.status == 429:
                await notify_admin("Gemini Vision: лимит исчерпан (429)")
                raise Exception("Лимит Gemini исчерпан, попробуй позже")
            if resp.status != 200:
                error_text = await resp.text()
                await notify_admin(f"Gemini Vision error {resp.status}: {error_text[:300]}")
                raise Exception(f"Gemini error {resp.status}: {error_text}")
            data = await resp.json()

    try:
        return data["candidates"][0]["content"]["parts"][0]["text"].strip()
    except (KeyError, IndexError):
        await notify_admin("Gemini Vision вернул пустой ответ")
        return ""


async def recognize_formulas(image_bytes: bytes) -> str:
    b64 = base64.b64encode(image_bytes).decode()

    payload = {
        "contents": [{
            "parts": [
                {
                    "text": (
                        "На изображении — математические формулы, уравнения или выражения. "
                        "Распознай их и запиши в формате LaTeX.\n"
                        "Каждую отдельную формулу или систему оборачивай в $$...$$\n"
                        "Не пиши пояснений, только формулы в $$...$$.\n"
                        "Если есть текст — сохрани его тоже, но формулы обязательно в $$...$$."
                    )
                },
                {
                    "inline_data": {
                        "mime_type": "image/jpeg",
                        "data": b64,
                    }
                }
            ]
        }],
        "generationConfig": {"temperature": 0.1},
    }

    async with aiohttp.ClientSession() as session:
        async with session.post(
            f"{GEMINI_URL}?key={GEMINI_API_KEY}", json=payload
        ) as resp:
            if resp.status == 429:
                await notify_admin("Gemini Vision (формулы): лимит исчерпан (429)")
                raise Exception("Лимит Gemini исчерпан, попробуй позже")
            if resp.status != 200:
                error_text = await resp.text()
                await notify_admin(f"Gemini Vision (формулы) error {resp.status}: {error_text[:300]}")
                raise Exception(f"Gemini error {resp.status}: {error_text}")
            data = await resp.json()

    try:
        return data["candidates"][0]["content"]["parts"][0]["text"].strip()
    except (KeyError, IndexError):
        await notify_admin("Gemini Vision (формулы) вернул пустой ответ")
        return ""


def latex_to_image_url(latex: str) -> str:
    encoded = quote(latex.strip(), safe="")
    return f"https://latex.codecogs.com/png.latex?{encoded}"


async def summarize_text(text: str, style: str = "short") -> str:
    if style == "short":
        prompt = (
            "Сделай короткий краткий конспект этого текста на русском языке (3-5 пунктов).\n"
            "Используй ТОЛЬКО HTML-теги: <b>...</b> для заголовков.\n"
            "НЕ используй markdown: никаких #, *, **.\n"
            "Пиши тезисно, без воды.\n\n"
            f"Текст:\n{text}"
        )
    elif style == "detailed":
        prompt = (
            "Сделай подробный и понятный конспект этого текста на русском языке.\n"
            "Используй ТОЛЬКО HTML-теги: <b>...</b> для заголовков, <i>...</i> для пояснений.\n"
            "НЕ используй markdown: никаких #, *, **.\n"
            "Структура: вступление, 4-8 блоков с эмодзи-заголовками, вывод.\n"
            "Пиши простым языком, без воды.\n\n"
            f"Текст:\n{text}"
        )
    else:
        prompt = (
            "Выдели из этого текста ВСЕ формулы, уравнения и математические выражения.\n"
            "Запиши их в формате LaTeX: $...$ для строчных, $$...$$ для блочных.\n"
            "Если формул нет — напиши «В тексте нет формул».\n\n"
            f"Текст:\n{text}"
        )
    return await ask_gemini(prompt, temperature=0.3)


async def answer_question(context: str, question: str) -> str:
    prompt = (
        "Ты — помощник студента. Ответь на вопрос, опираясь ТОЛЬКО на приведённый ниже текст. "
        "Если в тексте нет ответа — честно скажи «В этом конспекте нет ответа на этот вопрос».\n"
        "Отвечай кратко, понятно, на русском языке. Можно использовать HTML-теги <b>, <i>.\n\n"
        f"Текст конспекта:\n{context}\n\n"
        f"Вопрос: {question}"
    )
    return await ask_gemini(prompt, temperature=0.4)


async def generate_quiz(text: str, num_questions: int = 5) -> list:
    prompt = (
        f"Составь тест из {num_questions} вопросов по этому тексту на русском языке. "
        "К каждому вопросу дай 4 варианта ответа, ровно один правильный. "
        "Вопросы должны проверять понимание ключевых мыслей и фактов.\n\n"
        "Ответь СТРОГО в формате JSON, без пояснений и без markdown:\n"
        '{"questions": [{"question": "текст вопроса", '
        '"options": ["A", "B", "C", "D"], "correct": 0}]}\n\n'
        "где correct — индекс правильного варианта (0, 1, 2 или 3).\n\n"
        f"Текст:\n{text}"
    )
    raw = await ask_gemini(prompt, temperature=0.5)

    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1:
        raise Exception("Gemini вернул не JSON")

    data = json.loads(raw[start:end + 1])
    questions = data.get("questions", [])
    if not questions:
        raise Exception("Gemini не вернул вопросы")
    return questions


# ===== ПРОГРЕСС-БАР =====
def progress_bar(current: int, total: int, length: int = 10) -> str:
    filled = int(length * current / total)
    return "▓" * filled + "░" * (length - filled)


# ===== КНОПКИ =====
def start_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📸 Распознать текст", callback_data="mode_ocr"),
            InlineKeyboardButton(text="📝 Краткий конспект", callback_data="mode_summary"),
        ],
        [
            InlineKeyboardButton(text="🧠 Решить тест", callback_data="solve_test"),
            InlineKeyboardButton(text="🧮 Формулы", callback_data="formulas_mode"),
        ],
        [
            InlineKeyboardButton(text="📄 Загрузить PDF", callback_data="pdf_mode"),
            InlineKeyboardButton(text="📚 История", callback_data="history_show"),
        ],
        [
            InlineKeyboardButton(text="📖 Как пользоваться", callback_data="howto"),
            InlineKeyboardButton(text="❓ Помощь", callback_data="help"),
        ],
        [
            InlineKeyboardButton(text="⭐ Оставить отзыв", callback_data="review_start"),
            InlineKeyboardButton(text="💬 Отзывы", callback_data="reviews_show"),
        ],
        [
            InlineKeyboardButton(text="ℹ️ О боте", callback_data="about"),
        ],
    ])


def mode_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📸 Распознать текст", callback_data="mode_ocr"),
            InlineKeyboardButton(text="📝 Краткий конспект", callback_data="mode_summary"),
        ],
        [
            InlineKeyboardButton(text="🧠 Решить тест", callback_data="solve_test"),
            InlineKeyboardButton(text="🧮 Формулы", callback_data="formulas_mode"),
        ],
        [
            InlineKeyboardButton(text="📄 Загрузить PDF", callback_data="pdf_mode"),
            InlineKeyboardButton(text="📚 История", callback_data="history_show"),
        ],
        [
            InlineKeyboardButton(text="🔙 В меню", callback_data="start_menu"),
        ],
    ])


def summary_style_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📌 Коротко (3-5 пунктов)", callback_data="summary_short"),
        ],
        [
            InlineKeyboardButton(text="📖 Подробно", callback_data="summary_detailed"),
        ],
        [
            InlineKeyboardButton(text="🧮 Только формулы", callback_data="summary_formulas"),
        ],
        [
            InlineKeyboardButton(text="🔙 В меню", callback_data="start_menu"),
        ],
    ])


def quiz_count_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="3 вопроса", callback_data="quiz_count_3"),
            InlineKeyboardButton(text="5 вопросов", callback_data="quiz_count_5"),
        ],
        [
            InlineKeyboardButton(text="10 вопросов", callback_data="quiz_count_10"),
        ],
        [
            InlineKeyboardButton(text="🔙 Отмена", callback_data="start_menu"),
        ],
    ])


def after_result_keyboard(with_summary_button: bool):
    rows = []
    if with_summary_button:
        rows.append([
            InlineKeyboardButton(text="📝 Сделать краткий конспект", callback_data="make_summary"),
        ])
    rows.append([
        InlineKeyboardButton(text="🧠 Составить тест", callback_data="make_quiz"),
        InlineKeyboardButton(text="💬 Спросить по конспекту", callback_data="ask_question"),
    ])
    rows.append([
        InlineKeyboardButton(text="📋 Скопировать", callback_data="copy_text"),
        InlineKeyboardButton(text="📄 Скачать .txt", callback_data="download_txt"),
    ])
    rows.append([
        InlineKeyboardButton(
            text="📤 Поделиться",
            url=f"https://t.me/share/url?url={BOT_LINK}&text=Попробуй%20этого%20бота%20—%20распознаёт%20рукописные%20конспекты",
        ),
        InlineKeyboardButton(text="📸 Распознать ещё", callback_data="again"),
    ])
    rows.append([
        InlineKeyboardButton(text="📖 Как пользоваться", callback_data="howto"),
        InlineKeyboardButton(text="❓ Помощь", callback_data="help"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def quiz_keyboard(options: list, question_idx: int, total: int):
    rows = []
    for i, option in enumerate(options):
        short = option[:30] + ("…" if len(option) > 30 else "")
        rows.append([
            InlineKeyboardButton(
                text=f"{i + 1}. {short}",
                callback_data=f"quiz_{question_idx}_{i}",
            )
        ])
    rows.append([
        InlineKeyboardButton(text="🔁 Пересоздать тест", callback_data="remake_quiz"),
        InlineKeyboardButton(text="⏹ Прервать", callback_data="stop_quiz"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def quiz_finish_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🔁 Пересоздать тест", callback_data="remake_quiz"),
            InlineKeyboardButton(text="📸 Распознать ещё", callback_data="again"),
        ],
        [
            InlineKeyboardButton(
                text="📤 Поделиться",
                url=f"https://t.me/share/url?url={BOT_LINK}&text=Попробуй%20этого%20бота%20—%20распознаёт%20рукописные%20конспекты",
            ),
        ],
    ])


def rating_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="1 ⭐", callback_data="rate_1"),
            InlineKeyboardButton(text="2 ⭐", callback_data="rate_2"),
            InlineKeyboardButton(text="3 ⭐", callback_data="rate_3"),
            InlineKeyboardButton(text="4 ⭐", callback_data="rate_4"),
            InlineKeyboardButton(text="5 ⭐", callback_data="rate_5"),
        ],
    ])


def review_moderation_keyboard(review_id: int):
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Опубликовать", callback_data=f"rev_approve_{review_id}"),
            InlineKeyboardButton(text="❌ Удалить", callback_data=f"rev_delete_{review_id}"),
        ],
    ])


def skip_text_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="Пропустить", callback_data="review_skip_text"),
        ],
    ])


def history_keyboard(items: list):
    rows = []
    for item_id, text, kind, created_at in items:
        short = text.strip().replace("\n", " ")[:40]
        if len(text) > 40:
            short += "…"
        kind_icon = "📸" if kind == "ocr" else ("📝" if kind == "summary" else "📄")
        rows.append([
            InlineKeyboardButton(
                text=f"{kind_icon} {short}",
                callback_data=f"hist_open_{item_id}",
            )
        ])
    rows.append([
        InlineKeyboardButton(text="🗑 Очистить историю", callback_data="hist_clear"),
    ])
    rows.append([
        InlineKeyboardButton(text="🔙 В меню", callback_data="start_menu"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ===== ОТПРАВКА ТЕКСТА =====
async def send_text_result(message: types.Message, text: str, prefix: str, with_summary_button: bool, parse_html: bool = False):
    if len(text) > 3500:
        file = BufferedInputFile(text.encode("utf-8"), filename="конспект.txt")
        await message.answer_document(
            file,
            caption=f"{prefix} (текст длинный, отправлен файлом)",
            reply_markup=after_result_keyboard(with_summary_button),
        )
        return

    keyboard = after_result_keyboard(with_summary_button)
    if parse_html:
        try:
            await message.answer(
                f"{prefix}\n\n{text}\n\n━━━━━━━━━━━━━━━━",
                parse_mode="HTML",
                reply_markup=keyboard,
            )
            return
        except Exception:
            pass

    await message.answer(
        f"{prefix}\n\n{text}\n\n━━━━━━━━━━━━━━━━",
        reply_markup=keyboard,
    )


# ===== КОМАНДЫ =====
@dp.message(Command("start"))
async def start(message: types.Message):
    user_mode[message.from_user.id] = "ocr"
    await typing(message.chat.id)
    try:
        await message.answer_photo(
            photo=BANNER_URL,
            caption=(
                "👋 <b>Привет! Я Писарь.</b>\n\n"
                "Я умею:\n"
                "📸 Распознавать рукописный текст с фото\n"
                "📝 Делать краткий конспект (коротко / подробно / формулы)\n"
                "🧠 Составлять тесты и решать их\n"
                "🧮 Распознавать формулы в LaTeX (картинкой)\n"
                "📄 Читать PDF (до 3 страниц)\n"
                "💬 Отвечать на вопросы по конспекту\n"
                "📚 Хранить историю конспектов\n\n"
                "━━━━━━━━━━━━━━━━\n"
                "Выбери режим и пришли фото:"
            ),
            parse_mode="HTML",
            reply_markup=start_keyboard(),
        )
    except Exception as e:
        print(f"Ошибка отправки баннера: {e}")
        await message.answer(
            "👋 <b>Привет! Я Писарь.</b>\n\n"
            "Выбери режим и пришли фото:",
            parse_mode="HTML",
            reply_markup=start_keyboard(),
        )


@dp.message(Command("mode"))
async def cmd_mode(message: types.Message):
    await typing(message.chat.id)
    await message.answer(
        "Выбери режим или действие:",
        reply_markup=mode_keyboard(),
    )


@dp.message(Command("history"))
async def cmd_history(message: types.Message):
    await typing(message.chat.id)
    items = get_history(message.from_user.id, 5)
    if not items:
        await message.answer("📚 История пуста. Пришли фото конспекта — и я сохраню его.")
        return
    await message.answer(
        "📚 <b>Последние конспекты:</b>\n\nВыбери, чтобы открыть:",
        parse_mode="HTML",
        reply_markup=history_keyboard(items),
    )


@dp.message(Command("stats"))
async def cmd_stats(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        await message.answer("Команда только для администратора.")
        return
    reset_daily_stats()

    rs = get_reviews_stats()
    dist_lines = "\n".join(
        f"{'⭐' * r}: {c}" for r, c in sorted(rs["dist"].items(), reverse=True)
    ) or "нет оценок"

    await message.answer(
        f"📊 <b>Статистика</b>\n\n"
        f"<b>Пользователи и фото</b>\n"
        f"Всего фото: {stats['total_photos']}\n"
        f"Уникальных пользователей: {len(stats['total_users'])}\n\n"
        f"<b>Сегодня</b>\n"
        f"Фото: {stats['today_photos']}\n"
        f"Пользователей: {len(stats['today_users'])}\n\n"
        f"<b>Отзывы</b>\n"
        f"Всего: {rs['total']}\n"
        f"Опубликовано: {rs['approved']}\n"
        f"На модерации: {rs['pending']}\n"
        f"Средний балл: {rs['avg']} ⭐\n\n"
        f"<b>Распределение</b>\n{dist_lines}",
        parse_mode="HTML",
    )


@dp.message(Command("review"))
async def cmd_review(message: types.Message):
    if has_review(message.from_user.id):
        await message.answer(
            "Ты уже оставлял отзыв. Спасибо! 😊\n"
            "Один пользователь — один отзыв."
        )
        return
    await message.answer(
        "⭐ Оцени бота от 1 до 5:",
        reply_markup=rating_keyboard(),
    )


@dp.message(Command("reviews"))
async def cmd_reviews(message: types.Message):
    rows = get_approved_reviews(10)
    if not rows:
        await message.answer("Пока нет отзывов.")
        return
    text = "💬 <b>Последние отзывы:</b>\n\n"
    for rating, review_text, created_at in rows:
        stars = "⭐" * rating
        date_str = created_at[:10]
        if review_text:
            text += f"{stars} — {review_text}\n<i>{date_str}</i>\n\n"
        else:
            text += f"{stars} — без текста\n<i>{date_str}</i>\n\n"
    if len(text) > 4000:
        text = text[:4000] + "\n... (обрезано)"
    await message.answer(text, parse_mode="HTML")


# ===== СТАРТОВОЕ МЕНЮ (callback) =====
@dp.callback_query(F.data == "start_menu")
async def cb_start_menu(callback: types.CallbackQuery):
    await callback.message.answer(
        "Выбери режим или действие:",
        reply_markup=start_keyboard(),
    )
    await callback.answer()


# ===== ИСТОРИЯ =====
@dp.callback_query(F.data == "history_show")
async def cb_history_show(callback: types.CallbackQuery):
    items = get_history(callback.from_user.id, 5)
    if not items:
        await callback.message.answer("📚 История пуста. Пришли фото конспекта — и я сохраню его.")
        await callback.answer()
        return
    await callback.message.answer(
        "📚 <b>Последние конспекты:</b>\n\nВыбери, чтобы открыть:",
        parse_mode="HTML",
        reply_markup=history_keyboard(items),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("hist_open_"))
async def cb_history_open(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    try:
        item_id = int(callback.data.split("_")[2])
    except (ValueError, IndexError):
        await callback.answer()
        return

    row = get_history_item(item_id, user_id)
    if not row:
        await callback.message.answer("Элемент истории не найден.")
        await callback.answer()
        return

    _, text, kind, created_at = row
    last_text[user_id] = text
    last_result[user_id] = text

    date_str = created_at[:16].replace("T", " ")
    await callback.message.answer(
        f"📚 <b>Конспект от {date_str}</b>\n\n{text[:3000]}" + ("..." if len(text) > 3000 else ""),
        parse_mode="HTML",
        reply_markup=after_result_keyboard(with_summary_button=(kind == "ocr")),
    )
    await callback.answer()


@dp.callback_query(F.data == "hist_clear")
async def cb_history_clear(callback: types.CallbackQuery):
    delete_history(callback.from_user.id)
    await callback.message.answer("🗑 История очищена.")
    await callback.answer()
# ===== ОТЗЫВЫ (callback) =====
@dp.callback_query(F.data == "review_start")
async def cb_review_start(callback: types.CallbackQuery):
    if has_review(callback.from_user.id):
        await callback.message.answer(
            "Ты уже оставлял отзыв. Спасибо! 😊\n"
            "Один пользователь — один отзыв."
        )
        await callback.answer()
        return
    await callback.message.answer(
        "⭐ Оцени бота от 1 до 5:",
        reply_markup=rating_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data == "reviews_show")
async def cb_reviews_show(callback: types.CallbackQuery):
    rows = get_approved_reviews(10)
    if not rows:
        await callback.message.answer("Пока нет отзывов. Будь первым!")
        await callback.answer()
        return
    text = "💬 <b>Последние отзывы:</b>\n\n"
    for rating, review_text, created_at in rows:
        stars = "⭐" * rating
        date_str = created_at[:10]
        if review_text:
            text += f"{stars} — {review_text}\n<i>{date_str}</i>\n\n"
        else:
            text += f"{stars} — без текста\n<i>{date_str}</i>\n\n"
    if len(text) > 4000:
        text = text[:4000] + "\n... (обрезано)"
    await callback.message.answer(text, parse_mode="HTML")
    await callback.answer()


@dp.callback_query(F.data.startswith("rate_"))
async def cb_rate(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    if has_review(user_id):
        await callback.answer("Ты уже оставлял отзыв.")
        return

    try:
        rating = int(callback.data.split("_")[1])
    except (ValueError, IndexError):
        await callback.answer()
        return

    review_state[user_id] = {"rating": rating, "waiting_text": True}
    await callback.message.answer(
        f"Ты поставил {rating} ⭐.\n\n"
        "Теперь напиши пару слов о боте (или нажми «Пропустить»):",
        reply_markup=skip_text_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data == "review_skip_text")
async def cb_review_skip(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    state = review_state.get(user_id)
    if not state:
        await callback.answer("Сессия отзыва истекла.")
        return

    if has_review(user_id):
        review_state.pop(user_id, None)
        await callback.message.answer("Ты уже оставлял отзыв. Спасибо!")
        await callback.answer()
        return

    rating = state["rating"]
    review_id = save_review(user_id, rating, "")
    review_state.pop(user_id, None)

    await callback.message.answer("Спасибо за отзыв! Он отправлен на модерацию.")
    await callback.answer()

    await send_review_to_admin(review_id, user_id, rating, "")


async def send_review_to_admin(review_id: int, user_id: int, rating: int, text: str):
    stars = "⭐" * rating
    try:
        await bot.send_message(
            ADMIN_ID,
            f"⭐ <b>Новый отзыв</b>\n\n"
            f"Оценка: {stars}\n"
            f"Текст: {text or '(без текста)'}\n"
            f"ID: {review_id}\n"
            f"От: {user_id}",
            parse_mode="HTML",
            reply_markup=review_moderation_keyboard(review_id),
        )
    except Exception as e:
        print(f"Не удалось отправить отзыв админу: {e}")


@dp.callback_query(F.data.startswith("rev_approve_"))
async def cb_rev_approve(callback: types.CallbackQuery):
    try:
        review_id = int(callback.data.split("_")[2])
    except (ValueError, IndexError):
        await callback.answer()
        return
    approve_review(review_id)
    await callback.message.edit_text(
        callback.message.text + "\n\n✅ <b>Опубликован</b>",
        parse_mode="HTML",
    )
    await callback.answer("Опубликовано")


@dp.callback_query(F.data.startswith("rev_delete_"))
async def cb_rev_delete(callback: types.CallbackQuery):
    try:
        review_id = int(callback.data.split("_")[2])
    except (ValueError, IndexError):
        await callback.answer()
        return
    delete_review(review_id)
    await callback.message.edit_text(
        callback.message.text + "\n\n❌ <b>Удалён</b>",
        parse_mode="HTML",
    )
    await callback.answer("Удалено")


# ===== ОСТАЛЬНЫЕ CALLBACK =====
@dp.callback_query(F.data == "mode_ocr")
async def cb_mode_ocr(callback: types.CallbackQuery):
    user_mode[callback.from_user.id] = "ocr"
    await callback.message.answer("Режим: 📸 Распознать текст. Пришли фото.")
    await callback.answer()


@dp.callback_query(F.data == "mode_summary")
async def cb_mode_summary(callback: types.CallbackQuery):
    user_mode[callback.from_user.id] = "summary"
    await callback.message.answer("Режим: 📝 Краткий конспект. Пришли фото.")
    await callback.answer()


@dp.callback_query(F.data == "howto")
async def cb_howto(callback: types.CallbackQuery):
    await callback.message.answer(
        "Как пользоваться:\n"
        "1. Выбери режим (📸 или 📝)\n"
        "2. Сфоткай конспект\n"
        "3. Пришли фото\n"
        "4. Подожди 5–15 секунд\n\n"
        "Новое:\n"
        "• 🧮 Формулы — фото с формулами → картинка\n"
        "• 📄 PDF — пришли PDF (до 3 страниц)\n"
        "• 📚 История — последние конспекты\n"
        "• Умный конспект — выбери стиль (коротко/подробно/формулы)\n"
        "• Выбор количества вопросов в тесте\n\n"
        "Команды:\n"
        "• /mode — сменить режим\n"
        "• /history — история конспектов\n"
        "• /start — главное меню\n"
        "• /review — оставить отзыв (1 раз)\n"
        "• /reviews — посмотреть отзывы\n\n"
        "Лимит: 7 фото в день."
    )
    await callback.answer()


@dp.callback_query(F.data == "help")
async def cb_help(callback: types.CallbackQuery):
    await callback.message.answer(
        "Если текст распознался плохо:\n"
        "• Сделай фото при ярком свете\n"
        "• Держи камеру ровно\n"
        "• Буквы должны быть крупными\n\n"
        "Лимит: 7 фото в день.\n"
        "PDF: до 3 страниц на файл.\n"
        "Вопрос по конспекту: до 1500 символов.\n"
        "Отзыв: 1 раз на пользователя.\n"
        "Если бот пишет «лимит исчерпан» — попробуй завтра."
    )
    await callback.answer()


@dp.callback_query(F.data == "about")
async def cb_about(callback: types.CallbackQuery):
    await callback.message.answer(
        "Бот для распознавания рукописных конспектов.\n"
        "Сделал первокурсник для студентов. Бесплатно.\n\n"
        "Связь: @elvazzo"
    )
    await callback.answer()


@dp.callback_query(F.data == "again")
async def cb_again(callback: types.CallbackQuery):
    await callback.message.answer("Пришли следующее фото 📸")
    await callback.answer()


@dp.callback_query(F.data == "copy_text")
async def cb_copy_text(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    text = last_result.get(user_id) or last_text.get(user_id)

    if not text:
        await callback.message.answer("Нет последнего текста. Пришли фото.")
        await callback.answer()
        return

    if len(text) > 3500:
        file = BufferedInputFile(text.encode("utf-8"), filename="конспект.txt")
        await callback.message.answer_document(
            file,
            caption="📋 Текст файлом (удобно копировать)",
        )
    else:
        safe_text = html.escape(text)
        await callback.message.answer(
            f"📋 <b>Нажми на блок, чтобы скопировать:</b>\n\n<pre>{safe_text}</pre>",
            parse_mode="HTML",
        )
    await callback.answer()


@dp.callback_query(F.data == "download_txt")
async def cb_download_txt(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    text = last_result.get(user_id) or last_text.get(user_id)

    if not text:
        await callback.message.answer("Нет последнего текста. Пришли фото.")
        await callback.answer()
        return

    file = BufferedInputFile(text.encode("utf-8"), filename="конспект.txt")
    await callback.message.answer_document(
        file,
        caption="📄 Твой конспект в файле .txt",
    )
    await callback.answer()


@dp.callback_query(F.data == "make_summary")
async def cb_make_summary(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    text = last_text.get(user_id)

    if not text:
        await callback.message.answer("Нет последнего распознанного текста. Пришли фото.")
        await callback.answer()
        return

    await callback.message.answer(
        "Выбери стиль конспекта:",
        reply_markup=summary_style_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("summary_"))
async def cb_summary_style(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    text = last_text.get(user_id)

    if not text:
        await callback.message.answer("Нет последнего текста. Пришли фото.")
        await callback.answer()
        return

    style = callback.data.split("_")[1]

    if style == "short":
        progress = await callback.message.answer("⏳ Делаю короткий конспект...")
    elif style == "detailed":
        progress = await callback.message.answer("⏳ Делаю подробный конспект...")
    else:
        progress = await callback.message.answer("⏳ Выделяю формулы...")

    await callback.answer()

    try:
        summary = await summarize_text(text, style)
        await progress.delete()

        if not summary:
            await callback.message.answer("Не удалось сделать конспект. Попробуй ещё раз.")
            return

        last_result[user_id] = summary
        save_history(user_id, summary, f"summary_{style}")

        prefix = "📝 Краткий конспект:" if style != "formulas" else "🧮 Формулы:"
        await send_text_result(
            callback.message,
            summary,
            prefix,
            with_summary_button=False,
            parse_html=(style != "formulas"),
        )
    except Exception as e:
        await progress.edit_text(f"❌ Ошибка: {e}")


# ===== ВОПРОС ПО КОНСПЕКТУ =====
@dp.callback_query(F.data == "ask_question")
async def cb_ask_question(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    text = last_text.get(user_id)

    if not text:
        await callback.message.answer("Нет последнего текста. Пришли фото конспекта.")
        await callback.answer()
        return

    asking_question[user_id] = True
    await callback.message.answer(
        "💬 Напиши свой вопрос по этому конспекту (до 1500 символов).\n"
        "Например: «Что такое X?» или «Объясни проще»."
    )
    await callback.answer()


# ===== РЕШЕНИЕ ТЕСТА =====
@dp.callback_query(F.data == "solve_test")
async def cb_solve_test(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    solving_test[user_id] = True
    await callback.message.answer(
        "🧠 Пришли фото с тестом или вопросами — я решу."
    )
    await callback.answer()


# ===== ФОРМУЛЫ =====
@dp.callback_query(F.data == "formulas_mode")
async def cb_formulas_mode(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    formulas_mode[user_id] = True
    await callback.message.answer(
        "🧮 Пришли фото с формулами — распознаю и пришлю картинкой."
    )
    await callback.answer()


# ===== PDF =====
@dp.callback_query(F.data == "pdf_mode")
async def cb_pdf_mode(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    waiting_pdf[user_id] = True
    await callback.message.answer(
        "📄 Пришли PDF-файл (до 3 страниц).\n"
        "Я распознаю текст и пришлю результат."
    )
    await callback.answer()


# ===== ТЕСТ =====
@dp.callback_query(F.data == "make_quiz")
async def cb_make_quiz(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    text = last_text.get(user_id)

    if not text:
        await callback.message.answer("Нет последнего текста. Пришли фото конспекта.")
        await callback.answer()
        return

    choosing_quiz_count[user_id] = True
    await callback.message.answer(
        "Сколько вопросов в тесте?",
        reply_markup=quiz_count_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("quiz_count_"))
async def cb_quiz_count(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    try:
        count = int(callback.data.split("_")[2])
    except (ValueError, IndexError):
        await callback.answer()
        return

    choosing_quiz_count.pop(user_id, None)
    text = last_text.get(user_id)

    if not text:
        await callback.message.answer("Нет текста. Пришли фото конспекта.")
        await callback.answer()
        return

    progress = await callback.message.answer(f"⏳ Составляю тест из {count} вопросов...")
    await callback.answer()

    try:
        questions = await generate_quiz(text, num_questions=count)
        await progress.delete()
        quiz_state[user_id] = {
            "questions": questions,
            "index": 0,
            "correct": 0,
        }
        await send_question(callback.message, user_id)
    except Exception as e:
        await progress.edit_text(f"❌ Не удалось составить тест: {e}")


@dp.callback_query(F.data == "remake_quiz")
async def cb_remake_quiz(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    text = last_text.get(user_id)

    if not text:
        await callback.message.answer("Нет текста для теста. Пришли фото конспекта.")
        await callback.answer()
        return

    choosing_quiz_count[user_id] = True
    await callback.message.answer(
        "Сколько вопросов в новом тесте?",
        reply_markup=quiz_count_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data == "stop_quiz")
async def cb_stop_quiz(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    state = quiz_state.pop(user_id, None)
    await callback.answer()
    if not state:
        await callback.message.answer("Тест уже неактивен.")
        return
    total = len(state["questions"])
    correct = state["correct"]
    answered = state["index"]
    await callback.message.answer(
        f"⏹ Тест прерван.\n\n"
        f"Отвечено: {answered} из {total}\n"
        f"Правильных: {correct}"
    )


async def send_question(message: types.Message, user_id: int):
    state = quiz_state.get(user_id)
    if not state:
        return
    idx = state["index"]
    total = len(state["questions"])
    if idx >= total:
        return
    q = state["questions"][idx]
    bar = progress_bar(idx, total)
    percent = int(idx * 100 / total)
    await message.answer(
        f"🧠 Вопрос {idx + 1} из {total}\n"
        f"{bar} {percent}%\n\n"
        f"{q['question']}",
        reply_markup=quiz_keyboard(q["options"], idx, total),
    )


@dp.callback_query(F.data.startswith("quiz_"))
async def cb_quiz_answer(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    state = quiz_state.get(user_id)
    if not state:
        await callback.answer("Тест уже неактивен. Нажми «Составить тест» заново.")
        return

    try:
        _, idx_str, ans_str = callback.data.split("_")
        idx = int(idx_str)
        ans = int(ans_str)
    except (ValueError, IndexError):
        await callback.answer()
        return

    if idx != state["index"]:
        await callback.answer("Это вопрос из прошлого. Ответь на текущий.")
        return

    q = state["questions"][idx]
    correct_idx = q["correct"]
    if ans == correct_idx:
        state["correct"] += 1
        feedback = "✅ Верно!"
    else:
        feedback = f"❌ Неверно. Правильный ответ: {q['options'][correct_idx]}"

    await callback.message.answer(feedback)
    await callback.answer()

    state["index"] += 1

    if state["index"] >= len(state["questions"]):
        total = len(state["questions"])
        correct = state["correct"]
        await callback.message.answer(
            f"🏁 Тест завершён!\n\n"
            f"Правильных ответов: {correct} из {total}",
            reply_markup=quiz_finish_keyboard(),
        )
        quiz_state.pop(user_id, None)
    else:
        await send_question(callback.message, user_id)


# ===== ФОТО =====
@dp.message(F.photo)
async def handle_photo(message: types.Message):
    user_id = message.from_user.id

    # 1. Решение теста
    if solving_test.get(user_id):
        solving_test.pop(user_id, None)
        await react_wait(message)
        photo = message.photo[-1]
        await typing(message.chat.id)
        progress = await message.answer("🧠 Решаю тест...")

        try:
            file_bytes = await bot.download(photo)
            image_bytes = compress_image(file_bytes.read())
            answer = await solve_test(image_bytes)
            await progress.delete()
            await react_ok(message)

            if not answer:
                await message.answer("Не удалось решить тест. Попробуй фото чётче.")
                return

            keyboard = InlineKeyboardMarkup(inline_keyboard=[
                [
                    InlineKeyboardButton(text="🔁 Решить ещё", callback_data="solve_test"),
                    InlineKeyboardButton(text="📸 Распознать текст", callback_data="mode_ocr"),
                ],
                [
                    InlineKeyboardButton(text="📝 Краткий конспект", callback_data="mode_summary"),
                    InlineKeyboardButton(text="📸 Распознать ещё", callback_data="again"),
                ],
            ])

            try:
                await message.answer(
                    f"🧠 <b>Ответы:</b>\n\n{answer}\n\n━━━━━━━━━━━━━━━━",
                    parse_mode="HTML",
                    reply_markup=keyboard,
                )
            except Exception:
                await message.answer(
                    f"🧠 Ответы:\n\n{answer}",
                    reply_markup=keyboard,
                )
        except Exception as e:
            await progress.edit_text(f"❌ Ошибка: {e}")
        return

    # 2. Формулы
    if formulas_mode.get(user_id):
        formulas_mode.pop(user_id, None)
        await react_wait(message)
        photo = message.photo[-1]
        await typing(message.chat.id)
        progress = await message.answer("🧮 Распознаю формулы...")

        try:
            file_bytes = await bot.download(photo)
            image_bytes = compress_image(file_bytes.read())
            formulas = await recognize_formulas(image_bytes)
            await progress.delete()
            await react_ok(message)

            keyboard = InlineKeyboardMarkup(inline_keyboard=[
                [
                    InlineKeyboardButton(text="🧮 Ещё формулы", callback_data="formulas_mode"),
                    InlineKeyboardButton(text="📸 Распознать текст", callback_data="mode_ocr"),
                ],
            ])

            parts = formulas.split("$$")
            latex_list = []
            for i in range(1, len(parts), 2):
                latex = parts[i].strip()
                if latex:
                    latex_list.append(latex)

            images_sent = 0
            if latex_list:
                for idx, latex in enumerate(latex_list[:10]):
                    url = latex_to_image_url(latex)
                    try:
                        await message.answer_photo(
                            photo=url,
                            caption=f"🧮 Формула {idx + 1}" if len(latex_list) > 1 else None,
                        )
                        images_sent += 1
                    except Exception:
                        pass

            if images_sent > 0:
                await message.answer(
                    f"🧮 Готово! Отправил {images_sent} формул.",
                    reply_markup=keyboard,
                )
            else:
                await message.answer(
                    f"🧮 <b>Формулы (LaTeX):</b>\n\n<pre>{html.escape(formulas)}</pre>",
                    parse_mode="HTML",
                    reply_markup=keyboard,
                )
        except Exception as e:
            await progress.edit_text(f"❌ Ошибка: {e}")
        return

    # 3. Обычная логика OCR
    ok, wait = check_cooldown(user_id)
    if not ok:
        await message.answer(f"⏳ Слишком часто. Подожди {wait} сек.")
        return

    allowed, remaining = check_limit(user_id)
    if not allowed:
        await message.answer(
            "🚫 Ты исчерпал лимит на сегодня (7 фото).\n"
            "Попробуй завтра — лимит обновится в полночь."
        )
        return

    mode = user_mode.get(user_id, "ocr")
    photo = message.photo[-1]

    await react_wait(message)
    await typing(message.chat.id)

    progress = await message.answer(
        f"⏳ Скачиваю фото... (осталось: {remaining - 1})"
    )

    try:
        file_bytes = await bot.download(photo)
        await progress.edit_text("🔍 Распознаю текст...")

        image_bytes = compress_image(file_bytes.read())
        text = await recognize_handwriting(image_bytes)

        if not text:
            await progress.edit_text("❌ Текст не распознан. Попробуй более чёткое фото.")
            return

        last_text[user_id] = text
        last_result[user_id] = text
        add_stats(user_id)
        save_history(user_id, text, "ocr")

        if mode == "summary":
            await progress.edit_text("📝 Делаю краткий конспект...")
            summary = await summarize_text(text, "detailed")
            await progress.delete()

            if not summary:
                await message.answer("Не удалось сделать конспект. Попробуй ещё раз.")
                return

            last_result[user_id] = summary
            save_history(user_id, summary, "summary_detailed")
            await send_text_result(
                message,
                summary,
                "📝 Краткий конспект:",
                with_summary_button=False,
                parse_html=True,
            )
        else:
            await progress.delete()
            await send_text_result(
                message,
                text,
                "Распознанный текст:",
                with_summary_button=True,
            )

        await react_ok(message)
        increment_limit(user_id)

    except Exception as e:
        try:
            await progress.edit_text(f"❌ Ошибка: {e}")
        except Exception:
            await message.answer(f"Ошибка: {e}")


# ===== PDF =====
@dp.message(F.document)
async def handle_document(message: types.Message):
    user_id = message.from_user.id
    document = message.document

    if document.mime_type != "application/pdf":
        await message.answer("Я понимаю только PDF-файлы 📄")
        return

    if not waiting_pdf.get(user_id):
        await message.answer(
            "Чтобы загрузить PDF, нажми /mode → 📄 Загрузить PDF."
        )
        return

    waiting_pdf.pop(user_id, None)

    ok, wait = check_cooldown(user_id)
    if not ok:
        await message.answer(f"⏳ Слишком часто. Подожди {wait} сек.")
        return

    allowed, remaining = check_limit(user_id)
    if not allowed:
        await message.answer(
            "🚫 Ты исчерпал лимит на сегодня (7 фото).\n"
            "Попробуй завтра — лимит обновится в полночь."
        )
        return

    await react_wait(message)
    await typing(message.chat.id)
    progress = await message.answer("📄 Скачиваю PDF...")

    try:
        file_bytes = await bot.download(document)
        pdf_bytes = file_bytes.read()

        await progress.edit_text("🔍 Распознаю PDF (до 3 страниц)...")

        text = await recognize_pdf(pdf_bytes)

        if not text:
            await progress.edit_text("❌ Не удалось распознать PDF.")
            return

        last_text[user_id] = text
        last_result[user_id] = text
        add_stats(user_id)
        save_history(user_id, text, "pdf")

        await progress.delete()
        await send_text_result(
            message,
            text,
            "📄 Распознанный PDF:",
            with_summary_button=True,
        )
        await react_ok(message)

        increment_limit(user_id)

    except Exception as e:
        try:
            await progress.edit_text(f"❌ Ошибка: {e}")
        except Exception:
            await message.answer(f"Ошибка: {e}")


# ===== ТЕКСТОВЫЕ СООБЩЕНИЯ =====
@dp.message()
async def handle_text(message: types.Message):
    user_id = message.from_user.id

    if asking_question.get(user_id):
        question = message.text.strip() if message.text else ""

        if not question:
            await message.answer("Напиши вопрос текстом.")
            return

        if len(question) > MAX_QUESTION_LEN:
            await message.answer(
                f"❌ Вопрос слишком длинный ({len(question)} символов).\n"
                f"Максимум — {MAX_QUESTION_LEN} символов. Сократи и попробуй снова."
            )
            return

        context = last_text.get(user_id, "")
        if not context:
            asking_question.pop(user_id, None)
            await message.answer("Конспект потерялся. Пришли фото заново.")
            return

        asking_question.pop(user_id, None)
        await typing(message.chat.id)
        progress = await message.answer("🧠 Думаю над ответом...")

        try:
            answer = await answer_question(context, question)
            await progress.delete()

            if not answer:
                await message.answer("Не удалось получить ответ. Попробуй ещё раз.")
                return

            keyboard = InlineKeyboardMarkup(inline_keyboard=[
                [
                    InlineKeyboardButton(text="💬 Задать ещё вопрос", callback_data="ask_question"),
                    InlineKeyboardButton(text="🧠 Составить тест", callback_data="make_quiz"),
                ],
                [
                    InlineKeyboardButton(text="📋 Скопировать", callback_data="copy_text"),
                    InlineKeyboardButton(text="📸 Распознать ещё", callback_data="again"),
                ],
            ])

            try:
                await message.answer(
                    f"💬 <b>Ответ:</b>\n\n{answer}\n\n━━━━━━━━━━━━━━━━",
                    parse_mode="HTML",
                    reply_markup=keyboard,
                )
            except Exception:
                await message.answer(
                    f"💬 Ответ:\n\n{answer}",
                    reply_markup=keyboard,
                )
        except Exception as e:
            await progress.edit_text(f"❌ Ошибка: {e}")
        return

    state = review_state.get(user_id)
    if state and state.get("waiting_text"):
        if has_review(user_id):
            review_state.pop(user_id, None)
            await message.answer("Ты уже оставлял отзыв. Спасибо!")
            return

        rating = state["rating"]
        text = message.text.strip() if message.text else ""
        review_state.pop(user_id, None)

        review_id = save_review(user_id, rating, text)
        await message.answer("Спасибо за отзыв! Он отправлен на модерацию.")
        await send_review_to_admin(review_id, user_id, rating, text)
        return

    await message.answer(
        "Я понимаю только фото 📸 и PDF 📄\n"
        "Выбери режим через /mode или /start и пришли фото."
    )


# ===== ВЕБ-СЕРВЕР ДЛЯ RENDER =====
from aiohttp import web


async def start_web_server():
    async def health(request):
        return web.Response(text="Bot is running")

    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/health", health)

    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    print(f"Web server started on port {port}")


async def main():
    await start_web_server()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
