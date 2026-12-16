"""Локальный трекер статусов откликов (data/tracker.jsonl) и статистика конверсии."""
import json
from datetime import date, timedelta
from pathlib import Path

from src import config

STATES = ("интерес", "отклик", "интервью", "отказ", "оффер", "пропуск")


def log_path() -> Path:
    return config.data_dir() / "tracker.jsonl"


def save(j: dict, status: str, reason: str = ""):
    if status not in STATES:
        raise ValueError(f"Неизвестный статус: {status}")
    if status == "пропуск" and not reason.strip():
        raise SystemExit("Укажи причину пропуска.")
    event = {k: j[k] for k in ("id", "role", "level", "company", "title", "source", "url")}
    event.update(date=date.today().isoformat(), status=status, reason=reason)
    with log_path().open("a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


def find(key: str) -> dict:
    ddir = config.data_dir()
    archive_dir = ddir / "archive"
    paths = [ddir / "selected.json"]
    if archive_dir.exists():
        paths.extend(sorted(archive_dir.glob("*.json"), reverse=True))
    for path in paths:
        if path.exists():
            for j in json.loads(path.read_text(encoding="utf-8")):
                if key in (j["id"], j["url"]):
                    return j
    raise SystemExit("ID или URL не найден в дайджестах.")


def record(key: str, status: str, reason: str = ""):
    j = find(key.lstrip("#"))
    save(j, status, reason)
    print(j["company"], j["title"], "—", status)


def events() -> list[dict]:
    lp = log_path()
    if not lp.exists():
        return []
    return [json.loads(line) for line in lp.read_text(encoding="utf-8").splitlines() if line.strip()]


def summary(evts: list[dict], days: int = 30, cfg: dict | None = None):
    cfg = cfg or config.load_config(allow_example=True)
    since = (date.today() - timedelta(days=days - 1)).isoformat()
    history: dict[str, list[dict]] = {}
    for e in evts:
        history.setdefault(e["id"], []).append(e)

    configured_roles = list(((cfg.get("digest") or {}).get("roles") or {}).keys())
    extra_roles = [h[0]["role"] for h in history.values() if h[0]["role"] not in configured_roles]
    roles = list(dict.fromkeys(configured_roles + extra_roles)) or ["FE", "FS", "OTHER"]

    for role in roles:
        jobs = [h for h in history.values() if h[0]["role"] == role]
        applied = [h for h in jobs if any(e["status"] == "отклик" and e["date"] >= since for e in h)]
        interviews = sum(any(e["status"] in ("интервью", "оффер") for e in h) for h in applied)
        offers = sum(any(e["status"] == "оффер" for e in h) for h in applied)
        rate = f"{interviews / len(applied):.0%}" if applied else "—"
        print(f"{role} · отклики {len(applied)} · интервью {interviews} ({rate}) · офферы {offers}")

    for h in history.values():
        e = h[-1]
        if e["date"] >= since or e["status"] in ("интерес", "отклик", "интервью"):
            parts = [e["date"], e["id"], e["status"], e["company"], e["title"], e["reason"], e["url"]]
            print(" ".join(p for p in parts if p))
