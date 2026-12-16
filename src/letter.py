"""Генерация черновика сопроводительного письма по ID/URL вакансии или из stdin."""
import json
import shutil
import subprocess
import sys

from src import ai, buttons, config, track


def find(ref: str) -> dict:
    if ref == "-":
        return {"desc": sys.stdin.read()}
    if ref.endswith(":letter"):
        _, i, _, jobs = buttons.load(ref)
        return jobs[i]
    return track.find(ref.lstrip("#"))


def copy_to_clipboard(text: str) -> bool:
    """Кроссплатформенное копирование в буфер обмена (macOS / Linux / Windows)."""
    candidates = [
        ["pbcopy"],
        ["wl-copy"],
        ["xclip", "-selection", "clipboard"],
        ["xsel", "--clipboard", "--input"],
        ["clip"],
    ]
    for cmd in candidates:
        if shutil.which(cmd[0]):
            try:
                subprocess.run(cmd, input=text, text=True, check=True)
                return True
            except Exception:
                return False
    return False


def draft(j: dict, cfg: dict | None = None) -> str:
    cfg = cfg or config.load_config(allow_example=True)
    ddir = config.data_dir()
    if not j.get("desc"):
        latest = [
            x
            for p in (ddir / "jobs_new.json", ddir / "jobs_unclear.json")
            if p.exists()
            for x in json.loads(p.read_text(encoding="utf-8"))
        ]
        j = j | {"desc": next((x["desc"] for x in latest if x["key"] == j.get("key")), "")}
    data = {k: j[k] for k in ("company", "title", "level", "lang", "fit", "desc") if j.get(k)}
    if not data.get("desc") and not data.get("fit"):
        raise SystemExit("Нет описания вакансии. Передай текст через stdin: cat job.txt | python3 jobhunt.py letter -")

    rules = config.load_prompt("letter.md")
    resume = config.load_text_file("resume.md")
    provider, model, timeout = ai.resolve_ai_settings(cfg)
    prompt_text = f"{rules}\n\n{resume}\n\nВакансия JSON\n{json.dumps(data, ensure_ascii=False)}"
    text = ai.ask(provider, model, prompt_text, timeout=timeout).strip()
    if not text:
        raise RuntimeError("Модель вернула пустое письмо")
    return text


def run_letter(ref: str, *, to_clipboard: bool = True, cfg: dict | None = None) -> str:
    j = find(ref)
    text = draft(j, cfg=cfg)
    if to_clipboard and sys.stdout.isatty():
        if copy_to_clipboard(text):
            print("Письмо скопировано в буфер обмена", file=sys.stderr)
    header = f"✉️ {j['company']} · {j['title']}\n\n" if j.get("company") else ""
    output = header + text
    print(output)
    return output
