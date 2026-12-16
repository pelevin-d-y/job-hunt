"""Telegram Bot API на чистом Python (stdlib): доставка дайджеста и long-polling кнопок."""
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from src import buttons, config, letter


def _token() -> str:
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token:
        raise SystemExit("TELEGRAM_BOT_TOKEN не задан в .env")
    return token


def _chat_id() -> str:
    chat = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if not chat:
        raise SystemExit("TELEGRAM_CHAT_ID не задан в .env (получи через: python3 jobhunt.py tg chat-id)")
    return chat


def is_configured(*, strict: bool = False) -> bool:
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    chat = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if token and chat:
        return True
    if strict and (token or chat):
        raise SystemExit(
            "Неполная настройка Telegram: задай обе переменные TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID в .env"
        )
    return False


def api(method: str, body: dict | None = None, *, token: str | None = None, timeout: int = 45):
    tok = token or _token()
    data = json.dumps(body or {}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{tok}/{method}",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            res = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read(2000).decode("utf-8", "replace")
        try:
            err = json.loads(raw)
            desc = err.get("description") or raw
        except json.JSONDecodeError:
            desc = raw
        raise RuntimeError(f"{method} (HTTP {e.code}): {desc}") from e
    if not res.get("ok"):
        raise RuntimeError(f"{method}: {res.get('description')}")
    return res["result"]


def print_chat_ids():
    try:
        updates = api("getUpdates", {"allowed_updates": ["message", "callback_query"]})
    except RuntimeError as e:
        if "409" in str(e) or "Conflict" in str(e):
            raise SystemExit(
                "Конфликт getUpdates: сейчас запущен фоновый `tg listen`. Останови его на время получения chat-id."
            ) from e
        raise
    seen: dict[int, str] = {}
    for u in updates:
        chat = (u.get("message") or u.get("my_chat_member") or {}).get("chat")
        if chat:
            seen[chat["id"]] = chat.get("username") or chat.get("first_name") or chat.get("title") or ""
    if not seen:
        print("Сообщений пока нет: отправь /start своему боту в Telegram и запусти команду снова.")
        return
    for cid, name in seen.items():
        print(f"TELEGRAM_CHAT_ID={cid}   # {name}")


def split_chunks(text: str, limit: int = 4000) -> list[str]:
    chunks: list[str] = []
    cur = ""
    for block in text.split("\n\n"):
        if cur and len(cur) + len(block) + 2 > limit:
            chunks.append(cur.strip())
            cur = ""
        cur += block + "\n\n"
    if cur.strip():
        chunks.append(cur.strip())
    return chunks


def send_text(text: str, *, keyboard: dict | None = None, html_mode: bool = True) -> int:
    chat = _chat_id()
    chunks = split_chunks(text)
    for idx, chunk in enumerate(chunks):
        msg = {
            "chat_id": chat,
            "text": chunk,
            "link_preview_options": {"is_disabled": True},
        }
        if keyboard and idx == len(chunks) - 1:
            msg["reply_markup"] = keyboard
        if html_mode:
            try:
                api("sendMessage", msg | {"parse_mode": "HTML"})
                continue
            except RuntimeError as e:
                if "can't parse entities" not in str(e):
                    raise
                print(f"{e} → отправляю как обычный текст", file=sys.stderr)
        api("sendMessage", msg)
    print(f"Отправлено сообщений в Telegram: {len(chunks)}")
    if keyboard:
        print("ℹ️  Для работы inline-кнопок должен быть запущен обработчик: python3 jobhunt.py tg listen (или автозапуск через schedule)")
    return len(chunks)


def send_digest(digest_file: Path | None = None, archive_id: str | None = None):
    ddir = config.data_dir()
    path = Path(digest_file) if digest_file else (ddir / "digest.md")
    if not path.exists():
        raise SystemExit(f"Файл не найден: {path}")
    text = path.read_text(encoding="utf-8")

    selected_path = ddir / "selected.json"
    if not archive_id and path.resolve() == (ddir / "digest.md").resolve() and selected_path.exists():
        selected_raw = selected_path.read_text(encoding="utf-8")
        selected_jobs = json.loads(selected_raw)
        if selected_jobs and all(f"#{j['id']}" in text for j in selected_jobs):
            archive_dir = ddir / "archive"
            archive_dir.mkdir(parents=True, exist_ok=True)
            archive_id = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S.000Z")
            (archive_dir / f"{archive_id}.json").write_text(selected_raw, encoding="utf-8")

    keyboard = buttons.menu(f"{archive_id}:0:list").get("reply_markup") if archive_id else None
    return send_text(text, keyboard=keyboard, html_mode=True)


def send_buttons(archive_id: str):
    keyboard = buttons.menu(f"{archive_id}:0:list").get("reply_markup")
    if not keyboard:
        raise SystemExit(f"В архиве {archive_id} нет вакансий для кнопок.")
    day = ".".join(reversed(archive_id[:10].split("-")))
    text = (
        f"<b>📌 Вакансии · {day}</b>\n\n"
        "Выбери вакансию, затем отметь статус. «Откликнулся» только сохраняет запись в твоём локальном трекере — "
        "работодатель ничего не получит."
    )
    return send_text(text, keyboard=keyboard, html_mode=True)


def _send_letter_async(callback_data: str, size: str = "normal"):
    chat = _chat_id()
    try:
        j = letter.find(callback_data)
        body = letter.draft(j, size=size)
        header = f"✉️ {j['company']} · {j['title']}\n\n" if j.get("company") else ""
        text = (header + body).strip()[:4000]
    except Exception as e:
        print(datetime.now(timezone.utc).isoformat(), "Letter failed:", e, file=sys.stderr, flush=True)
        text = f"⚠️ Не удалось написать письмо: {e}"
    try:
        api("sendMessage", {"chat_id": chat, "text": text, "link_preview_options": {"is_disabled": True}})
        print(datetime.now(timezone.utc).isoformat(), "Letter sent", flush=True)
    except Exception as e:
        print(datetime.now(timezone.utc).isoformat(), "Letter send failed:", e, file=sys.stderr, flush=True)


def handle_press(query: dict):
    chat = _chat_id()
    msg_chat = (query.get("message") or {}).get("chat") or {}
    sender = query.get("from") or {}
    data = query.get("data") or ""
    if msg_chat.get("type") != "private" or str(msg_chat.get("id")) != chat or str(sender.get("id")) != chat or not data:
        return
    cb_id = query["id"]
    size = letter.parse_callback_size(data)
    if size:
        try:
            api(
                "answerCallbackQuery",
                {"callback_query_id": cb_id, "text": "Пишу письмо. Пришлю отдельным сообщением через 1–2 минуты."},
                timeout=8,
            )
        except Exception as e:
            print(datetime.now(timezone.utc).isoformat(), "answerCallbackQuery failed:", e, file=sys.stderr, flush=True)
        threading.Thread(target=_send_letter_async, args=(data, size), daemon=True).start()
        return

    try:
        result = buttons.menu(data)
    except Exception as e:
        print(datetime.now(timezone.utc).isoformat(), "Menu error:", e, file=sys.stderr, flush=True)
        try:
            api(
                "answerCallbackQuery",
                {
                    "callback_query_id": cb_id,
                    "text": "Не удалось обновить статус. Проверь архив и лог бота.",
                    "show_alert": True,
                },
                timeout=8,
            )
        except Exception:
            pass
        return

    def _answer():
        try:
            api("answerCallbackQuery", {"callback_query_id": cb_id, "text": result.get("toast", "")}, timeout=8)
        except Exception as e:
            print(datetime.now(timezone.utc).isoformat(), "answerCallbackQuery failed:", e, file=sys.stderr, flush=True)

    # Отвечаем на toast параллельно, чтобы сетевая задержка не блокировала перерисовку кнопок.
    threading.Thread(target=_answer, daemon=True).start()
    edit_payload = {
        "chat_id": chat,
        "message_id": query["message"]["message_id"],
        "reply_markup": result["reply_markup"],
    }
    try:
        api("editMessageReplyMarkup", edit_payload, timeout=10)
        print(datetime.now(timezone.utc).isoformat(), "Job menu updated:", data, flush=True)
    except RuntimeError as e:
        if "message is not modified" not in str(e):
            raise
        # Telegram Desktop иногда не перерисовывает inline-клавиатуру после пропущенного апдейта:
        # принудительный сброс и повторная установка заставляют клиент обновить кнопки.
        print(datetime.now(timezone.utc).isoformat(), "Job menu resync (not modified):", data, flush=True)
        api("editMessageReplyMarkup", edit_payload | {"reply_markup": {"inline_keyboard": []}}, timeout=10)
        api("editMessageReplyMarkup", edit_payload, timeout=10)


def listen():
    _token()
    _chat_id()
    offset = None
    print(datetime.now(timezone.utc).isoformat(), "Listening for Telegram buttons...", flush=True)
    while True:
        try:
            payload = {"timeout": 10, "allowed_updates": ["callback_query"]}
            if offset is not None:
                payload["offset"] = offset
            updates = api("getUpdates", payload, timeout=15)
            for u in updates:
                offset = u["update_id"] + 1
                if u.get("callback_query"):
                    try:
                        handle_press(u["callback_query"])
                    except Exception as e:
                        print(datetime.now(timezone.utc).isoformat(), "Button update failed:", e, file=sys.stderr, flush=True)
        except KeyboardInterrupt:
            print("\nОстановлено.", flush=True)
            return
        except Exception as e:
            print(datetime.now(timezone.utc).isoformat(), "Polling failed:", e, file=sys.stderr, flush=True)
            time.sleep(2)
