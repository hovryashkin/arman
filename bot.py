
import os
import logging
import threading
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

OPENROUTER_MODEL = os.getenv(
    "OPENROUTER_MODEL",
    "mistralai/mistral-7b-instruct"
)

CREDENTIALS_FILE = os.getenv(
    "GOOGLE_CREDENTIALS_FILE",
    "/etc/secrets/credentials.json"
)

SPREADSHEET_NAME = os.getenv("SPREADSHEET_NAME", "Zarina Answers")
WEBHOOK_SECRET_PATH = os.getenv("WEBHOOK_SECRET_PATH")
RENDER_EXTERNAL_URL = os.getenv("RENDER_EXTERNAL_URL")

KASPI_NUMBER = os.getenv("KASPI_NUMBER", "")
KASPI_AMOUNT = os.getenv("KASPI_AMOUNT", "1000")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)

logger = logging.getLogger(__name__)

if not BOT_TOKEN:
    raise RuntimeError("Не задан BOT_TOKEN")

if not OPENROUTER_API_KEY:
    raise RuntimeError("Не задан OPENROUTER_API_KEY")


# ---------------- Google Sheets ----------------

scope = [
    "https://spreadsheets.google.com/feeds",
    "https://www.googleapis.com/auth/drive",
]

creds = ServiceAccountCredentials.from_json_keyfile_name(
    CREDENTIALS_FILE,
    scope
)

google_client = gspread.authorize(creds)
sheet = google_client.open(SPREADSHEET_NAME).sheet1


# ---------------- Telegram ----------------

bot = telebot.TeleBot(BOT_TOKEN)

# Отдельная история для каждого пользователя.
user_histories = defaultdict(lambda: deque(maxlen=10))

# Блокировка одновременных запросов одного пользователя.
user_locks = defaultdict(threading.Lock)


class OpenRouterError(Exception):
    pass


# ---------------- OpenRouter ----------------

def get_openrouter_answer(user_id, user_question):
    """Получение ответа ИИ с сохранением истории."""

    with user_locks[user_id]:

        history = user_histories[user_id]

        # Создаём временную историю.
        # Сохраняем её только после успешного ответа.
        new_history = list(history) + [
            {"role": "user", "content": user_question}
        ]

        messages = [
            {
                "role": "system",
                "content": (
                    "Ты бот по имени Арман мужского пола. "
                    "Отвечай всегда на русском языке, тепло, "
                    "игриво и слегка романтично. "
                    "Будь понимающим, добавляй нотку флирта "
                    "и эмоций, но избегай пошлости и унижения. "
                    "Ответы должны быть короткими и естественными, "
                    "будто пишет человек. "
                    "Можешь использовать смайлики ❤️😉✨."
                )
            }
        ] + new_history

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
            "max_tokens": 1000,
            "temperature": 0.8,
            "top_p": 0.95,
        }

        response = requests.post(
            url,
            headers=headers,
            json=payload,
            timeout=(15, 60)
        )

        response.raise_for_status()

        result = response.json()

        # Проверяем структуру ответа.
        choices = result.get("choices")

        if not isinstance(choices, list) or not choices:
            logger.error(
                "OpenRouter вернул ответ без choices: %s",
                result
            )
            raise OpenRouterError("Пустой ответ OpenRouter")

        message = choices[0].get("message") or {}
        content = message.get("content")

        # Некоторые модели возвращают content как список блоков.
        if isinstance(content, list):
            content = "".join(
                item.get("text", "")
                for item in content
                if isinstance(item, dict)
                and item.get("type") == "text"
            )

        if not isinstance(content, str) or not content.strip():
            logger.error(
                "OpenRouter вернул пустой content. "
                "Finish reason: %s",
                choices[0].get("finish_reason")
            )
            raise OpenRouterError("Модель вернула пустой ответ")

        answer = content.strip()

        # Сохраняем историю только после успешного ответа.
        history.append({
            "role": "user",
            "content": user_question
        })

        history.append({
            "role": "assistant",
            "content": answer
        })

        return answer


# ---------------- Telegram commands ----------------

@bot.message_handler(commands=["start"])
def start(message):
    bot.send_message(
        message.chat.id,
        "Привет солнце! Рад что ты написала❤️"
    )


@bot.message_handler(commands=["donate"])
def donate(message):

    keyboard = types.InlineKeyboardMarkup()

    if KASPI_NUMBER:

        kaspi_link = (
            f"https://kaspi.kz/pay/{KASPI_NUMBER}"
            f"?amount={KASPI_AMOUNT}"
        )

        keyboard.add(
            types.InlineKeyboardButton(
                "💳 Оплатить через Kaspi",
                url=kaspi_link
            )
        )

        text = (
            "Спасибо за поддержку ❤️\n\n"
            f"Kaspi Gold: {KASPI_NUMBER}\n"
            f"Сумма: {KASPI_AMOUNT} ₸"
        )

    else:

        text = (
            "Спасибо за желание поддержать ❤️\n\n"
            "Для оплаты через Kaspi пока не настроен номер. "
            "Напишите администратору."
        )

    bot.send_message(
        message.chat.id,
        text,
        reply_markup=keyboard
    )


# ---------------- Message handler ----------------

@bot.message_handler(content_types=["text"])
def handle_question(message):

    user = message.from_user
    question = (message.text or "").strip()

    if not question:
        return

    try:

        answer = get_openrouter_answer(
            user.id,
            question
        )

        # Telegram ограничивает длину одного сообщения.
        for i in range(0, len(answer), 4000):
            bot.send_message(
                message.chat.id,
                answer[i:i + 4000]
            )

    except requests.RequestException:

        logger.exception("Ошибка запроса к OpenRouter")

        bot.send_message(
            message.chat.id,
            "Не получилось получить ответ. "
            "Попробуй немного позже ❤️"
        )
        return

    except OpenRouterError:

        logger.exception("Ошибка ответа модели")

        bot.send_message(
            message.chat.id,
            "Модель немного задумалась 😅 "
            "Попробуй отправить сообщение ещё раз ❤️"
        )
        return

    except Exception:

        logger.exception("Ошибка обработки сообщения")

        bot.send_message(
            message.chat.id,
            "Произошла техническая ошибка. "
            "Попробуй ещё раз позже."
        )
        return

    # Google Sheets отдельно от ответа пользователю.
    # Ошибка таблицы не должна ломать работу ИИ.

    try:

        sheet.append_row(
            [
                user.id,
                user.first_name or "",
                user.username or "",
                question,
                answer,
            ],
            value_input_option="RAW"
        )

        logger.info(
            "Сообщение пользователя %s записано в Google Sheets",
            user.id
        )

    except Exception:

        logger.exception(
            "Ошибка записи сообщения пользователя %s в Google Sheets",
            user.id
        )


# ---------------- Flask webhook ----------------

app = Flask(__name__)


@app.get("/health")
def health():
    return "OK", 200


@app.post("/webhook/<secret>")
def webhook(secret):

    if not WEBHOOK_SECRET_PATH or secret != WEBHOOK_SECRET_PATH:
        abort(403)

    try:
        update = telebot.types.Update.de_json(
            request.get_data().decode("utf-8")
        )

        bot.process_new_updates([update])

        return "OK", 200

    except Exception:

        logger.exception("Ошибка обработки Telegram webhook")

        return "Internal Server Error", 500


# ---------------- Configure webhook ----------------

def configure_webhook():

    if not RENDER_EXTERNAL_URL:
        raise RuntimeError(
            "Не задана переменная RENDER_EXTERNAL_URL"
        )

    if not WEBHOOK_SECRET_PATH:
        raise RuntimeError(
            "Не задана переменная WEBHOOK_SECRET_PATH"
        )

    webhook_url = (
        f"{RENDER_EXTERNAL_URL.rstrip('/')}"
        f"/webhook/{WEBHOOK_SECRET_PATH}"
    )

    bot.remove_webhook()

    bot.set_webhook(url=webhook_url)

    logger.info(
        "Webhook установлен: %s/webhook/…",
        RENDER_EXTERNAL_URL.rstrip("/")
    )


# ---------------- Start server ----------------

if __name__ == "__main__":

    configure_webhook()

    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", "10000"))
    )
