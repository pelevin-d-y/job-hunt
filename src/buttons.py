"""Inline-клавиатуры Telegram для архива дайджестов и отметки статусов."""
import json
import re

from src import config, track

LABELS = {
    "save": ("интерес", "⭐ Интересно"),
    "apply": ("отклик", "📨 Откликнулся"),
    "meet": ("интервью", "🗓 Интервью"),
    "offer": ("оффер", "🎉 Оффер"),
    "no": ("отказ", "❌ Отказ"),
    "skip": ("пропуск", "⏭ Пропустить"),
}
REASONS = {
    "pay": "Зарплата",
    "stack": "Стек",
    "place": "География",
    "english": "Язык",
    "grade": "Уровень",
    "other": "Другое",
}
PAGE = 5

CALLBACK_RE = re.compile(r"(\d{4}-\d\d-\d\d(?:-preview|T\d\d-\d\d-\d\d(?:\.\d{3})?Z)):(\d{1,3}):([a-z]+)")


def load(data: str):
    m = CALLBACK_RE.fullmatch(data)
    if not m:
        raise ValueError("Invalid button callback_data")
    name, index, action = m.groups()
    archive_file = config.data_dir() / "archive" / f"{name}.json"
    return name, int(index), action, json.loads(archive_file.read_text(encoding="utf-8"))


def menu(data: str) -> dict:
    name, i, action, jobs = load(data)
    if not jobs:
        return {}
    job = jobs[i]
    latest = {e["id"]: e for e in track.events()}
    current = latest.get(job["id"], {})
    start = i // PAGE * PAGE

    def button(text: str, mode: str, pos: int = i):
        return {"text": text, "callback_data": f"{name}:{pos}:{mode}"}

    back = [button("← К вакансиям", "list")]
    link = [{"text": f"↗ {job['company']} · {job['title']}"[:60], "url": job["url"]}]
    toast = ""
    if action == "open":
        choices = [
            button(("✓ " if current.get("status") == status else "") + label, code)
            for code, (status, label) in LABELS.items()
        ]
        rows = [
            link,
            choices[:2],
            choices[2:4],
            choices[4:],
            [
                button("✉️ Короткое", "lshort"),
                button("✉️ Обычное", "letter"),
                button("✉️ Подробное", "llong"),
            ],
            back,
        ]
    elif action == "skip":
        options = [button(label, code) for code, label in REASONS.items()]
        rows = [link, options[:2], options[2:4], options[4:], [button("← Назад", "open")]]
        toast = "Почему пропускаешь?"
    else:
        if action != "list":
            reason = REASONS.get(action, "")
            status, label = LABELS["skip" if reason else action]
            if (current.get("status"), current.get("reason")) != (status, reason):
                track.save(job, status, reason)
                latest[job["id"]] = {"status": status}
            saved = f"Пропуск · {reason}" if reason else label
            toast = f"{job['company']} · {saved}"[:150]
        rows = []
        for n, item in enumerate(jobs[start : start + PAGE], start):
            status = latest.get(item["id"], {}).get("status")
            tag = f"✓ {status} · " if status else ""
            title = f"{n + 1}. {tag}{item['company']} · {item['title']}"
            rows.append([button(title if len(title) <= 42 else title[:41].rstrip() + "…", "open", n)])
        if len(jobs) > PAGE:
            rows.append([
                button(f"· {n // PAGE + 1} ·" if n == start else str(n // PAGE + 1), "list", n)
                for n in range(0, len(jobs), PAGE)
            ])
    return {"reply_markup": {"inline_keyboard": rows}, "toast": toast}
