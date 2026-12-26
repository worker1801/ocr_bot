import os
import io
import asyncio
import aiohttp
from datetime import date, datetime
from PIL import Image
from dotenv import load_dotenv
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
OCR_SPACE_API_KEY = os.getenv("OCR_SPACE_API_KEY")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

OCR_SPACE_URL = "https://api.ocr.space/parse/image"

# ===== ЛИМИТЫ =====
DAILY_LIMIT = 10
# {user_id: {"date": date, "count": int}}
user_limits = {}

# Анти-спам: не чаще 1 запроса в 20 секунд
LAST_REQUEST = {}
COOLDOWN_SECONDS = 20


def check_limit(user_id: int) -> tuple[bool, int]:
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


def check_cooldown(user_id: int) -> tuple[bool, int]:
    """Возвращает (можно_ли_слать, сколько_секунд_ждать)"""
    now = datetime.now()
    last = LAST_REQUEST.get(user_id)
    if last:
        diff = (now - last).total_seconds()
        if diff < COOLDOWN_SECONDS:
            return False, int(COOLDOWN_SECONDS - diff)
    LAST_REQUEST[user_id] = now
    return True, 0


# ===== ОБРАБОТКА ФОТО =====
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
                raise Exception("Лимит запросов исчерпан, попробуй позже")
            if resp.status != 200:
                error_text = await resp.text()
                raise Exception(f"OCR.space error {resp.status}: {error_text}")
            data = await resp.json()

    if data.get("IsErroredOnProcessing"):
        raise Exception(f"OCR.space: {data.get('ErrorMessage')}")

    parsed = data.get("ParsedResults", [])
    if not parsed:
        return ""
    return parsed[0].get("ParsedText", "").strip()


# ===== КОМАНДЫ =====
@dp.message(Command("start"))
async def start(message: types.Message):
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📸 Как пользоваться", callback_data="howto"),
            InlineKeyboardButton(text="❓ Помощь", callback_data="help"),
        ],
        [
            InlineKeyboardButton(text="ℹ️ О боте", callback_data="about"),
        ],
    ])
    await message.answer(
        "Привет! Я распознаю рукописный текст с фото конспектов.\n\n"
        "Просто отправь фото — и я верну текст. Нажми на кнопку ниже, если нужна подсказка. Временный нюанс: бот может отвечать на ваше первое сообщение около 20 секунд.",
        reply_markup=keyboard,
    )


@dp.callback_query(F.data == "howto")
async def cb_howto(callback: types.CallbackQuery):
    await callback.message.answer(
        "Как пользоваться:\n"
        "1. Сфоткай конспект (чётко, при хорошем свете)\n"
        "2. Пришли фото боту\n"
        "3. Подожди 5–15 секунд\n"
        "4. Получи распознанный текст\n\n"
        "Чем чётче фото и разборчивее почерк — тем лучше результат.\n"
        "Лимит: 10 фото в день."
    )
    await callback.answer()


@dp.callback_query(F.data == "help")
async def cb_help(callback: types.CallbackQuery):
    await callback.message.answer(
        "Если текст не распознался или распознался плохо:\n"
        "• Сделай фото ещё раз при ярком свете\n"
        "• Держи камеру ровно, без наклона\n"
        "• Старайся, чтобы буквы были крупными\n\n"
        "Лимит: 7 фото в день на пользователя.\n"
        "Если бот пишет «лимит исчерпан» — попробуй завтра."
    )
    await callback.answer()


@dp.callback_query(F.data == "about")
async def cb_about(callback: types.CallbackQuery):
    await callback.message.answer(
        "Бот для распознавания рукописных конспектов.\n"
        "Сделан для студентов. Бесплатно.\n\n"
        "Связь: @exchanggw"
    )
    await callback.answer()


# ===== ФОТО =====
@dp.message(F.photo)
async def handle_photo(message: types.Message):
    user_id = message.from_user.id

    # Проверка анти-спама
    ok, wait = check_cooldown(user_id)
    if not ok:
        await message.answer(f"⏳ Слишком часто. Подожди {wait} сек.")
        return

    # Проверка дневного лимита
    allowed, remaining = check_limit(user_id)
    if not allowed:
        await message.answer(
            "🚫 Ты исчерпал лимит на сегодня (10 фото).\n"
            "Попробуй завтра — лимит обновится в полночь."
        )
        return

    photo = message.photo[-1]
    await message.answer(f"Распознаю, подожди... (осталось сегодня: {remaining - 1})")

    try:
        file_bytes = await bot.download(photo)
        image_bytes = file_bytes.read()
        image_bytes = compress_image(image_bytes)
        text = await recognize_handwriting(image_bytes)

        if not text:
            await message.answer("Текст не распознан. Попробуй более чёткое фото.")
            return

        if len(text) > 4000:
            text = text[:4000] + "\n\n... (текст обрезан)"

        await message.answer(f"Распознанный текст:\n\n{text}")
        increment_limit(user_id)

    except Exception as e:
        await message.answer(f"Ошибка распознавания: {e}")


# ===== ОСТАЛЬНЫЕ СООБЩЕНИЯ =====
@dp.message()
async def unknown_message(message: types.Message):
    await message.answer(
        "Я понимаю только фото 📸\n"
        "Пришли фото конспекта — и я распознаю текст."
    )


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
