"""
Bot №1 — Office Reporter
Приймає статуси від користувачів та надсилає їх у чергу RabbitMQ.

Команди:
  /working  — "Починаю роботу"
  /meeting  — "Йду на нараду"
  /break    — "Йду на перерву"
  /done     — "Завершую роботу"
  /status   — Поточний опис (довільний текст після команди)
"""

import os
import json
import logging
import asyncio
from datetime import datetime, timezone

import pika
from telegram import Update, BotCommand
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [BOT1] %(levelname)s — %(message)s",
)
log = logging.getLogger(__name__)

# ── RabbitMQ helpers ──────────────────────────────────────────────────────────

RMQHOST = os.environ["RABBITMQ_HOST"]
RMQPORT = int(os.environ.get("RABBITMQ_PORT", 5672))
RMQUSER = os.environ["RABBITMQ_USER"]
RMQPASS = os.environ["RABBITMQ_PASS"]
QUEUE   = os.environ["RABBITMQ_QUEUE"]


def get_channel():
    """Повертає (connection, channel) із оголошеною чергою."""
    creds = pika.PlainCredentials(RMQUSER, RMQPASS)
    params = pika.ConnectionParameters(
        host=RMQHOST, port=RMQPORT, credentials=creds, heartbeat=30
    )
    conn = pika.BlockingConnection(params)
    ch   = conn.channel()
    ch.queue_declare(queue=QUEUE, durable=True)
    return conn, ch


def publish_status(payload: dict) -> None:
    """Публікує JSON-повідомлення в чергу та закриває з'єднання."""
    conn, ch = get_channel()
    try:
        ch.basic_publish(
            exchange="",
            routing_key=QUEUE,
            body=json.dumps(payload, ensure_ascii=False),
            properties=pika.BasicProperties(delivery_mode=2),  # persistent
        )
        log.info("Published: %s", payload)
    finally:
        conn.close()


# ── Status definitions ────────────────────────────────────────────────────────

STATUS_META = {
    "working": {"emoji": "💼", "label": "Починає роботу"},
    "meeting": {"emoji": "🤝", "label": "Іде на нараду"},
    "break":   {"emoji": "☕", "label": "Іде на перерву"},
    "done":    {"emoji": "✅", "label": "Завершує роботу"},
    "status":  {"emoji": "📢", "label": "Оновлює статус"},
}


def build_payload(update: Update, action: str, extra_text: str = "") -> dict:
    user = update.effective_user
    name = user.full_name or user.username or str(user.id)
    meta = STATUS_META[action]
    return {
        "user_id":   user.id,
        "username":  user.username or "",
        "full_name": name,
        "action":    action,
        "emoji":     meta["emoji"],
        "label":     meta["label"],
        "note":      extra_text.strip(),
        "ts":        datetime.now(timezone.utc).isoformat(),
    }


# ── Handlers ──────────────────────────────────────────────────────────────────

async def handle_action(update: Update, ctx: ContextTypes.DEFAULT_TYPE, action: str):
    """Загальний обробник для всіх команд статусу."""
    extra = " ".join(ctx.args) if ctx.args else ""
    payload = build_payload(update, action, extra)

    # Публікуємо у фоновому потоці, щоб не блокувати event loop
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(None, publish_status, payload)

    meta = STATUS_META[action]
    note_part = f'\n📝 "{extra}"' if extra else ""
    await update.message.reply_text(
        f"{meta['emoji']} Ваш статус *«{meta['label']}»* надіслано до черги!{note_part}\n"
        f"_Бот No2 сповістить команду найближчим часом._",
        parse_mode="Markdown",
    )


async def cmd_working(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await handle_action(update, ctx, "working")

async def cmd_meeting(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await handle_action(update, ctx, "meeting")

async def cmd_break(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await handle_action(update, ctx, "break")

async def cmd_done(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await handle_action(update, ctx, "done")

async def cmd_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not ctx.args:
        await update.message.reply_text(
            "⚠️ Вкажіть текст статусу після команди.\n"
            "Приклад: `/status Тестую новий модуль`",
            parse_mode="Markdown",
        )
        return
    await handle_action(update, ctx, "status")


async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 *Office Reporter* — бот для трансляції вашого статусу в команду.\n\n"
        "Доступні команди:\n"
        "💼 /working — Починаю роботу\n"
        "🤝 /meeting — Іду на нараду\n"
        "☕ /break — Іду на перерву\n"
        "✅ /done — Завершую роботу\n"
        "📢 /status <текст> — Довільний статус\n\n"
        "_Всі статуси потрапляють у чергу і бот No2 сповіщає команду._",
        parse_mode="Markdown",
    )


async def post_init(app: Application):
    await app.bot.set_my_commands([
        BotCommand("start",   "Довідка"),
        BotCommand("working", "💼 Починаю роботу"),
        BotCommand("meeting", "🤝 Іду на нараду"),
        BotCommand("break",   "☕ Іду на перерву"),
        BotCommand("done",    "✅ Завершую роботу"),
        BotCommand("status",  "📢 Довільний статус"),
    ])
    log.info("Bot №1 commands registered.")


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    token = os.environ["BOT1_TOKEN"]
    app = (
        Application.builder()
        .token(token)
        .post_init(post_init)
        .build()
    )

    app.add_handler(CommandHandler("start",   cmd_start))
    app.add_handler(CommandHandler("working", cmd_working))
    app.add_handler(CommandHandler("meeting", cmd_meeting))
    app.add_handler(CommandHandler("break",   cmd_break))
    app.add_handler(CommandHandler("done",    cmd_done))
    app.add_handler(CommandHandler("status",  cmd_status))

    log.info("Bot №1 (Reporter) started. Polling…")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
