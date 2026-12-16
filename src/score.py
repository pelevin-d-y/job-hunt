"""Скоринг вакансий через ИИ в ограниченном режиме, отбор по квотам и рендер HTML-дайджеста."""
import hashlib
import html
import json
import re
from datetime import date
from urllib.parse import urlsplit

from src import ai, config
from src.collect import norm_key

GROUPS = {
    "today": "🟢 Откликнуться сегодня",
    "later": "🟡 Перспективные",
    "practice": "🔵 Для тренировки",
    "geo": "🌍 Уточнить географию",
}


def build_prompt(cfg: dict) -> str:
    digest_cfg = cfg.get("digest") or {}
    roles = list((digest_cfg.get("roles") or {"FE": {"label": "Frontend", "quota": 15}}).keys())
    levels = list(digest_cfg.get("levels") or ["senior", "middle+", "middle"])
    langs = list(digest_cfg.get("resume_langs") or ["RU", "EN"])

    template = config.load_prompt("score.md")
    replacements = {
        "{roles_list}": ", ".join(roles),
        "{levels_list}": ", ".join(levels),
        "{langs_list}": ", ".join(langs),
        "{example_role}": roles[0],
        "{example_level}": levels[0],
        "{example_lang}": langs[0],
    }
    rules = template
    for placeholder, value in replacements.items():
        rules = rules.replace(placeholder, value)
    profile = config.load_text_file("profile.md")
    resume = config.load_text_file("resume.md")
    return "\n\n".join([rules, profile, resume, "Вакансии JSON\n"])


def _strip_code_fence(text: str) -> str:
    s = text.strip()
    m = re.match(r"^```(?:json)?\s*\n?(.*?)\n?```$", s, re.S | re.I)
    return m.group(1).strip() if m else s


def parse(text: str, jobs: list[dict], cfg: dict | None = None) -> list[dict]:
    cfg = cfg or config.load_config(allow_example=True)
    digest_cfg = cfg.get("digest") or {}
    valid_roles = set((digest_cfg.get("roles") or {}).keys()) or {"FE", "FS", "OTHER"}
    valid_levels = set(digest_cfg.get("levels") or ["senior", "middle+", "middle"])
    valid_langs = set(digest_cfg.get("resume_langs") or ["RU", "EN"])
    practice_level = (digest_cfg.get("practice_level") or "").strip()

    raw = json.loads(_strip_code_fence(text))
    if not isinstance(raw, dict) or set(raw) != {str(i) for i in range(len(jobs))}:
        raise ValueError("incomplete scores")

    results = []
    for i, j in enumerate(jobs):
        r = raw[str(i)]
        if r is None:
            continue
        if not (
            isinstance(r, dict)
            and type(r.get("score")) is int
            and 5 <= r["score"] <= 10
            and r.get("role") in valid_roles
            and r.get("level") in valid_levels
            and r.get("lang") in valid_langs
            and r.get("geo") in ("yes", "unclear")
            and all(isinstance(r.get(k), str) for k in ("fit", "risks", "apply"))
            and r["fit"].strip()
            and isinstance(r.get("pay", ""), str)
        ):
            raise ValueError(f"bad score for {i}")
        if urlsplit(j["url"]).scheme not in ("http", "https") or re.search(r"\s", j["url"]):
            continue
        row = {
            k: j[k]
            for k in ("key", "company", "title", "source", "url", "posted", "remote_evidence", "alive_check")
        }
        row["desc"] = j.get("desc", "")
        row.update({k: r[k] for k in ("score", "role", "level", "lang", "fit", "risks", "apply")})
        row["salary"] = j["salary"] or r.get("pay") or "не указана"
        row["id"] = hashlib.sha256(j["key"].encode()).hexdigest()[:10]
        if "unclear" in (j.get("remote_verdict"), r["geo"]):
            row["group"] = "geo"
        elif practice_level and r["level"] == practice_level:
            row["group"] = "practice"
        else:
            row["group"] = "today" if r["score"] >= 8 else "later"
        results.append(row)
    return results


def score_jobs(jobs: list[dict], cfg: dict | None = None) -> list[dict]:
    cfg = cfg or config.load_config()
    if not jobs:
        return []
    provider, model, timeout = ai.resolve_ai_settings(cfg)
    batch_size = int((cfg.get("ai") or {}).get("batch_size", 30))
    rules = build_prompt(cfg)
    rows = []
    for start in range(0, len(jobs), batch_size):
        batch = jobs[start : start + batch_size]
        data = [
            {k: v for k, v in j.items() if k not in ("key", "url", "apply_url", "alive_check")}
            for j in batch
        ]
        for attempt in range(2):
            response = ai.ask(
                provider,
                model,
                rules + json.dumps(dict(enumerate(data)), ensure_ascii=False),
                timeout=timeout,
            )
            try:
                rows.extend(parse(response, batch, cfg))
                break
            except ValueError:
                if attempt:
                    raise
        print(f"Оценено {start + len(batch)}/{len(jobs)}", flush=True)
    return rows


def select(rows: list[dict], cfg: dict | None = None) -> tuple[list[dict], int]:
    cfg = cfg or config.load_config(allow_example=True)
    digest_cfg = cfg.get("digest") or {}
    max_items = int(digest_cfg.get("max_items", 15))
    max_today = int(digest_cfg.get("max_today", 7))
    max_geo = int(digest_cfg.get("max_geo", 3))
    max_practice = int(digest_cfg.get("max_practice", 3))
    roles_cfg = digest_cfg.get("roles") or {"FE": {"quota": 9}, "FS": {"quota": 5}, "OTHER": {"quota": 1}}

    ordered = sorted(rows, key=lambda j: (j["score"], j["posted"]), reverse=True)
    unique = {}
    for j in ordered:
        key = norm_key(j)
        if key not in unique or (unique[key]["group"] == "geo" and j["group"] != "geo"):
            unique[key] = j
    candidates = list(unique.values())

    geo = [j for j in candidates if j["group"] == "geo"][:max_geo]
    practice = [j for j in candidates if j["group"] == "practice"][:max_practice]
    regular = [j for j in candidates if j["group"] in ("today", "later")]

    reserved = (geo[:1] if max_geo > 0 else []) + (practice[:1] if max_practice > 0 else [])
    pool = regular + practice[1:] + geo[1:]
    selected = reserved[:max_items]
    slots = {code: int(meta.get("quota", max_items)) for code, meta in roles_cfg.items()}
    for j in selected:
        slots[j["role"]] = slots.get(j["role"], 0) - 1

    for quota in (True, False):
        for j in pool:
            if len(selected) >= max_items:
                break
            if j in selected or (quota and slots.get(j["role"], 0) <= 0):
                continue
            selected.append(j)
            slots[j["role"]] = slots.get(j["role"], 0) - 1

    selected.sort(key=lambda j: (j["score"], j["posted"]), reverse=True)
    today = [j for j in selected if j["group"] == "today"]
    overflow = today[max_today:]
    selected = [j | {"group": "later"} if j in overflow else j for j in selected]
    group_order = list(GROUPS)
    return sorted(selected, key=lambda j: group_order.index(j["group"])), len(unique) - len(selected)


def clean(value, length: int = 240) -> str:
    text = " ".join(str(value).split())
    if len(text) > length:
        text = text[:length].rsplit(" ", 1)[0].rstrip(".,:;") + "…"
    return html.escape(text, quote=False)


def render(jobs: list[dict], remaining: int, report: dict, cfg: dict | None = None) -> str:
    cfg = cfg or config.load_config(allow_example=True)
    roles_cfg = (cfg.get("digest") or {}).get("roles") or {}
    stats = report["stats"]
    blocks = [
        f"<b>Вакансии · {date.today():%d.%m.%Y}</b>\n"
        f"Просмотрено {stats['total']} · отсев по названию {stats['title_rejected']}"
        f" · подтверждено {stats['new']} · география неясна {stats['unclear_remote']} · выбрано {len(jobs)}"
    ]
    if not jobs:
        blocks.append("Сегодня ничего нового.")
    group = None
    for j in jobs:
        prefix = f"<b>{GROUPS[j['group']]}</b>\n" if j["group"] != group else ""
        group = j["group"]
        title = clean(j["title"], 105)
        role_label = (roles_cfg.get(j["role"]) or {}).get("label") or j["role"]
        cv_level = j["level"].capitalize()
        geo = "Уточнить страну найма · " if group == "geo" else ""
        lines = [
            f"{prefix}<b>{j['score']}/10 · {clean(j['company'], 65)} — {title}</b>",
            f"💰 {clean(j['salary'], 120)} · {j['posted']} · {clean(j['source'])}",
            f"🌍 {geo}{clean(j['remote_evidence'])} · ✔ {clean(j['alive_check'])}",
            f"Совпадение — {clean(j['fit'])}",
        ]
        if j["risks"]:
            lines.append("Риски — " + clean(j["risks"]))
        lines.append(f"Резюме — {cv_level} {role_label} {j['lang']} · #{j['id']}")
        if j["apply"]:
            lines.append("При отклике — " + clean(j["apply"], 400))
        blocks.append("\n".join([*lines, html.escape(j["url"], quote=False)]))

    if remaining:
        blocks.append(f"Ещё {remaining} подходящих вакансий остаются на следующие запуски, пока они открыты и свежи.")
    if report.get("failed"):
        blocks.append("⚠️ Сбои источников — " + clean(", ".join(report["failed"]), 1600))
    rejects = list(dict.fromkeys(report.get("not_remote_on_page", []) + report.get("unverified", [])))
    if rejects:
        blocks.append(f"<i>Без подтверждения или с ограничениями — {clean(' · '.join(rejects[:3]), 550)}</i>")
    return "\n\n".join(blocks) + "\n"


def run_score(preview: bool = False, cfg: dict | None = None):
    cfg = cfg or config.load_config()
    ddir = config.data_dir()
    out_path = ddir / "jobs_new.json"
    unclear_path = ddir / "jobs_unclear.json"
    report_path = ddir / "collect_report.json"
    queue_path = ddir / "queue.json"

    if not out_path.exists() or not report_path.exists():
        raise SystemExit("Нет файлов сбора в data/. Сначала запусти: python3 jobhunt.py collect")

    jobs = json.loads(out_path.read_text(encoding="utf-8"))
    if unclear_path.exists():
        jobs += json.loads(unclear_path.read_text(encoding="utf-8"))
    report = json.loads(report_path.read_text(encoding="utf-8"))

    rows = score_jobs(jobs, cfg)
    selected, remaining = select(rows, cfg)
    if not preview:
        keys = {r["key"] for r in rows}
        queue = [j for j in jobs if j["source"] == "hh" and j["key"] in keys]
        tmp = queue_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(queue, ensure_ascii=False), encoding="utf-8")
        tmp.replace(queue_path)

    digest = render(selected, remaining, report, cfg)
    (ddir / "selected.json").write_text(json.dumps(selected, ensure_ascii=False, indent=1), encoding="utf-8")
    (ddir / "digest.md").write_text(digest, encoding="utf-8")
    print(f"В дайджесте {len(selected)}, осталось {remaining}")
    return selected, remaining
