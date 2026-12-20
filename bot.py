import os
import logging
from collections import defaultdict, deque

import gspread
import requests
import telebot
from flask import Flask, abort, request
from oauth2client.service_account import ServiceAccountCredentials
from telebot import types

# ---------------- Configuration ----------------
BOT_TOKEN = os.getenv("BOT_TOKEN")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "mistralai/mistral-7b-instruct")
CREDENTIALS_FILE = os.getenv("GOOGLE_CREDENTIALS_FILE", "/etc/secrets/credentials.json")
SPREADSHEET_NAME = os.getenv("SPREADSHEET_NAME", "Zarina Answers")
WEBHOOK_SECRET_PATH = os.getenv("WEBHOOK_SECRET_PATH")
RENDER_EXTERNAL_URL = os.getenv("RENDER_EXTERNAL_URL")
KASPI_NUMBER = os.getenv("KASPI_NUMBER", "")
KASPI_AMOUNT = os.getenv("KASPI_AMOUNT", "1000")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

if not BOT_TOKEN:
    raise RuntimeError("Не задана переменная окружения BOT_TOKEN")
if not OPENROUTER_API_KEY:
    raise RuntimeError("Не задана переменная окружения OPENROUTER_API_KEY")

# ---------------- Google Sheets ----------------
scope = [
    "https://spreadsheets.google.com/feeds",
    "https://www.googleapis.com/auth/drive",
]
creds = ServiceAccountCredentials.from_json_keyfile_name(CREDENTIALS_FILE, scope)
google_client = gspread.authorize(creds)
sheet = google_client.open(SPREADSHEET_NAME).sheet1

# ---------------- Telegram bot ----------------
bot = telebot.TeleBot(BOT_TOKEN)
# История последних 10 сообщений для каждого Telegram user_id.
user_histories = defaultdict(lambda: deque(maxlen=10))


def get_openrouter_answer(user_id, user_question):
    """Получить ответ OpenRouter с учётом последних сообщений диалога."""
    history = user_histories[user_id]
    history.append({"role": "user", "content": user_question})

    messages = [
        {
            "role": "system",
            "content": (
                "Ты бот по имени Арман мужского пола. Отвечай всегда на русском языке, "
                "тепло, игриво и слегка романтично. Будь понимающим, добавляй нотку "
                "флирта и эмоций, но избегай пошлости и унижения. Ответы должны быть "
                "короткими и естественными, будто пишет человек. Можешь использовать "
                "смайлики ❤️😉✨."
            ),
        }
    ] + list(history)

    url = "https://openrouter.ai/api/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {OPENROUTER_API_KEY}",
        "HTTP-Referer": "https://github.com/hovryashkin/arman",
        "X-Title": "ArmanBot",
        "Content-Type": "application/json",
    }
    payload = {
        "model": OPENROUTER_MODEL,
        "messages": messages,
        "max_tokens": 500,
        "temperature": 0.8,
        "top_p": 0.95,
    }

    response = requests.post(url, headers=headers, json=payload, timeout=60)
    response.raise_for_status()
    result = response.json()
    answer = result["choices"][0]["message"]["content"].strip()

    history.append({"role": "assistant", "content": answer})
    return answer


@bot.message_handler(commands=["start"])
def start(message):
    bot.send_message(message.chat.id, "Привет солнце! Рад что ты написала❤️")


@bot.message_handler(commands=["donate"])
def donate(message):
    keyboard = types.InlineKeyboardMarkup()
    if KASPI_NUMBER:
        # Номер хранится только в переменных Render, а не в публичном репозитории.
        kaspi_link = f"https://kaspi.kz/pay/{KASPI_NUMBER}?amount={KASPI_AMOUNT}"
        keyboard.add(
            types.InlineKeyboardButton(
                "💳 Оплатить через Kaspi",
                url=kaspi_link,
            )
        )
        text = (
            "Спасибо за поддержку ❤️\n\n"
            f"Kaspi Gold (по номеру): {KASPI_NUMBER}\n"
            f"Сумма: {KASPI_AMOUNT} ₸"
        )
    else:
        text = (
            "Спасибо за желание поддержать ❤️\n\n"
            "Для оплаты через Kaspi пока не настроен номер. "
            "Напишите администратору."
        )

    bot.send_message(message.chat.id, text, reply_markup=keyboard)


@bot.message_handler(content_types=["text"])
def handle_question(message):
    user = message.from_user
    question = message.text.strip()

    if not question:
        return

    try:
        answer = get_openrouter_answer(user.id, question)
        bot.send_message(message.chat.id, answer)

        sheet.append_row(
            [
                user.id,
                user.first_name or "",
                user.username or "",
                question,
                answer,
            ],
            value_input_option="RAW",
        )
    except requests.RequestException:
        logger.exception("Ошибка запроса к OpenRouter")
        bot.send_message(
            message.chat.id,
            "Не получилось получить ответ от ИИ. Попробуй немного позже ❤️",
        )
    except Exception:
        logger.exception("Ошибка обработки сообщения или записи в Google Sheets")
        bot.send_message(
            message.chat.id,
            "Произошла техническая ошибка. Попробуй ещё раз позже.",
        )


# ---------------- Flask webhook for Render ----------------
app = Flask(__name__)


@app.get("/health")
def health():
    return "OK", 200


@app.post("/webhook/<secret>")
def webhook(secret):
    if not WEBHOOK_SECRET_PATH or secret != WEBHOOK_SECRET_PATH:
        abort(403)

    update = telebot.types.Update.de_json(request.get_data().decode("utf-8"))
    bot.process_new_updates([update])
    return "OK", 200


def configure_webhook():
    """Установить Telegram webhook для текущего Render Web Service."""
    if not RENDER_EXTERNAL_URL:
        raise RuntimeError("Не задана переменная Render RENDER_EXTERNAL_URL")
    if not WEBHOOK_SECRET_PATH:
        raise RuntimeError("Не задана переменная WEBHOOK_SECRET_PATH")

    webhook_url = (
        f"{RENDER_EXTERNAL_URL.rstrip('/')}/webhook/{WEBHOOK_SECRET_PATH}"
    )
    bot.remove_webhook()
    bot.set_webhook(url=webhook_url)
    logger.info("Webhook установлен: %s", RENDER_EXTERNAL_URL.rstrip("/") + "/webhook/…")


if __name__ == "__main__":
    # Локальный запуск для проверки; на Render используется Gunicorn.
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "5000")))
