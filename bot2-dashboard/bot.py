"""
Bot №2 — Office Dashboard
Кожну хвилину вичитує всі накопичені статуси з черги RabbitMQ
та формує зведений «Офісний пульс» — дайджест активності команди.

Логіка:
  1. При старті — одразу надсилає звіт (якщо є повідомлення).
  2. Далі — кожну хвилину (за замовчуванням, налаштовується CHECK_INTERVAL).
  3. Якщо черга порожня — надсилає лаконічне «Черга порожня».
  4. Кожен запис містить: ім'я, статус, час, нотатку (якщо є).
"""

import os
import json
import logging
import asyncio
from datetime import datetime, timezone, timedelta
from collections import defaultdict

import pika
from telegram import Bot
from telegram.constants import ParseMode

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [BOT2] %(levelname)s — %(message)s",
)
log = logging.getLogger(__name__)

# ── Config ────────────────────────────────────────────────────────────────────

RMQHOST  = os.environ["RABBITMQ_HOST"]
RMQPORT  = int(os.environ.get("RABBITMQ_PORT", 5672))
RMQUSER  = os.environ["RABBITMQ_USER"]
RMQPASS  = os.environ["RABBITMQ_PASS"]
QUEUE    = os.environ["RABBITMQ_QUEUE"]

BOT2_TOKEN      = os.environ["BOT2_TOKEN"]
DASHBOARD_CHAT  = os.environ["DASHBOARD_CHAT_ID"]

# Інтервал перевірки черги у секундах (60 = 1 хв)
CHECK_INTERVAL = int(os.environ.get("CHECK_INTERVAL", 60))


# ── RabbitMQ helpers ──────────────────────────────────────────────────────────

def drain_queue() -> list[dict]:
    """
    Повністю вичитує чергу (basic_get у циклі) та повертає список payload-ів.
    Повідомлення підтверджуються (ack) лише якщо парсинг успішний.
    """
    creds  = pika.PlainCredentials(RMQUSER, RMQPASS)
    params = pika.ConnectionParameters(
        host=RMQHOST, port=RMQPORT, credentials=creds, heartbeat=30
    )
    messages = []
    try:
        conn = pika.BlockingConnection(params)
        ch   = conn.channel()
        ch.queue_declare(queue=QUEUE, durable=True)

        while True:
            method, _props, body = ch.basic_get(queue=QUEUE, auto_ack=False)
            if method is None:
                break  # черга порожня
            try:
                data = json.loads(body.decode())
                messages.append(data)
                ch.basic_ack(delivery_tag=method.delivery_tag)
            except json.JSONDecodeError as e:
                log.warning("Не вдалося розпарсити повідомлення: %s", e)
                ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)

        conn.close()
    except pika.exceptions.AMQPConnectionError as e:
        log.error("RabbitMQ недоступний: %s", e)

    return messages


# ── Report builder ────────────────────────────────────────────────────────────

def format_ts(iso: str) -> str:
    """ISO → 'HH:MM' у Kyiv time (+03:00)."""
    try:
        dt = datetime.fromisoformat(iso).astimezone(timezone(timedelta(hours=3)))
        return dt.strftime("%H:%M")
    except Exception:
        return "??"


ACTION_ORDER = ["working", "meeting", "break", "done", "status"]


def build_report(messages: list[dict]) -> str:
    """Формує текст зведення для відправки в Telegram."""
    if not messages:
        return (
            "📭 *Офісний пульс*\n"
            "─────────────────\n"
            "Черга порожня — нових статусів немає."
        )

    now_str = datetime.now(timezone(timedelta(hours=3))).strftime("%d.%m %H:%M")

    # Групуємо по action для підсумку
    groups: dict[str, list] = defaultdict(list)
    for m in messages:
        groups[m.get("action", "status")].append(m)

    lines = [
        f"📊 *Офісний пульс* | {now_str}",
        f"{'─' * 28}",
        f"Нових статусів: *{len(messages)}*",
        "",
    ]

    for action in ACTION_ORDER:
        if action not in groups:
            continue
        for m in groups[action]:
            name  = m.get("full_name") or m.get("username") or f"ID:{m.get('user_id')}"
            emoji = m.get("emoji", "📢")
            label = m.get("label", action)
            ts    = format_ts(m.get("ts", ""))
            note  = m.get("note", "").strip()

            entry = f"{emoji} *{name}* — {label} `[{ts}]`"
            if note:
                entry += f'\n    └ _{note}_'
            lines.append(entry)

    # Підсумковий рядок
    lines += ["", f"{'─' * 28}"]
    summary_parts = []
    label_map = {k: v["label"] for k, v in {
        "working": {"label": "працюють"},
        "meeting": {"label": "на нараді"},
        "break":   {"label": "на перерві"},
        "done":    {"label": "завершили"},
        "status":  {"label": "оновили статус"},
    }.items()}
    for action, items in groups.items():
        summary_parts.append(f"{len(items)} {label_map.get(action, action)}")
    lines.append("👥 " + ", ".join(summary_parts))

    return "\n".join(lines)


# ── Main loop ─────────────────────────────────────────────────────────────────

async def check_and_report(bot: Bot):
    """Вичитує чергу та надсилає звіт."""
    log.info("Перевірка черги…")
    messages = await asyncio.get_event_loop().run_in_executor(None, drain_queue)
    log.info("Отримано %d повідомлень.", len(messages))

    report = build_report(messages)
    try:
        await bot.send_message(
            chat_id=DASHBOARD_CHAT,
            text=report,
            parse_mode=ParseMode.MARKDOWN,
        )
        log.info("Звіт надіслано в чат %s", DASHBOARD_CHAT)
    except Exception as e:
        log.error("Не вдалося надіслати повідомлення: %s", e)


async def main():
    bot = Bot(token=BOT2_TOKEN)

    log.info(
        "Bot №2 (Dashboard) запущено. Інтервал перевірки: %d сек.", CHECK_INTERVAL
    )

    # Перша перевірка — одразу при старті
    await check_and_report(bot)

    # Далі — циклічно кожні CHECK_INTERVAL секунд
    while True:
        await asyncio.sleep(CHECK_INTERVAL)
        await check_and_report(bot)


if __name__ == "__main__":
    asyncio.run(main())
