"""Утилиты первичной настройки: init, doctor и генератор автозапуска (launchd / cron / systemd)."""
import os
import platform
import shutil
import sys
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from src import ai, config, tg

CLI_BINARIES = {"claude": "claude", "antigravity": "agy", "codex": "codex"}

PRESETS = {
    "frontend": (
        "Frontend / Full-stack (React, TypeScript, Node.js)",
        "config/config.example.toml",
        "config/profile.example.md",
    ),
    "backend": (
        "Backend (Python, Go, Java, Node.js)",
        "config/presets/backend.toml",
        "config/presets/backend.profile.md",
    ),
    "devops": (
        "DevOps / SRE / Platform Engineer",
        "config/presets/devops.toml",
        "config/presets/devops.profile.md",
    ),
    "qa": (
        "QA Automation / SDET",
        "config/presets/qa.toml",
        "config/presets/qa.profile.md",
    ),
}


def list_presets():
    print("Доступные пресеты (`python3 jobhunt.py init --preset <имя>`):\n")
    for name, (desc, _, _) in PRESETS.items():
        mark = " (по умолчанию)" if name == "frontend" else ""
        print(f"  {name:<10} — {desc}{mark}")


def init_project(*, preset: str = "frontend", force: bool = False):
    if preset not in PRESETS:
        raise SystemExit(
            f"Неизвестный пресет «{preset}». Доступны: {', '.join(PRESETS)} "
            "(посмотреть описание: python3 jobhunt.py init --list-presets)"
        )
    desc, cfg_rel, profile_rel = PRESETS[preset]
    cdir = config.config_dir()
    cdir.mkdir(parents=True, exist_ok=True)
    pairs = [
        (config.ROOT / ".env.example", config.env_path(), True),
        (config.ROOT / cfg_rel, cdir / "config.toml", False),
        (config.ROOT / "config" / "companies.example.json", cdir / "companies.json", False),
        (config.ROOT / profile_rel, cdir / "profile.md", False),
        (config.ROOT / "config" / "resume.example.md", cdir / "resume.md", False),
    ]
    created, skipped = [], []
    for src, dst, private in pairs:
        if dst.exists() and not force:
            skipped.append(dst)
            continue
        shutil.copyfile(src, dst)
        if private and os.name == "posix":
            os.chmod(dst, 0o600)
        created.append(dst)

    print(f"Пресет: {preset} — {desc}")
    for p in created:
        print(f"✓ Создан: {p}")
    for p in skipped:
        print(f"· Пропущен (уже существует): {p}")

    print("\nДальнейшие шаги:")
    print("  1. Заполни config/resume.md (свои факты) и проверь config/profile.md.")
    print("  2. Проверь config/config.toml (стек, регион, источники, ИИ-провайдер) и .env.")
    print("  3. Запусти проверку: python3 jobhunt.py doctor")
    print("  4. Сделай пробный локальный прогон: python3 jobhunt.py run --preview")


def doctor(*, offline: bool = False) -> int:
    ok = True

    def report(level: str, msg: str):
        nonlocal ok
        icons = {"ok": "✓", "warn": "!", "err": "✗"}
        print(f"[{icons[level]}] {msg}")
        if level == "err":
            ok = False

    if sys.version_info >= (3, 11):
        report("ok", f"Python {platform.python_version()}")
    else:
        report("err", f"Нужен Python 3.11+, сейчас {platform.python_version()}")

    cdir = config.config_dir()
    for name in ("config.toml", "profile.md", "resume.md", "companies.json"):
        p = cdir / name
        if p.exists():
            report("ok", f"Найден {p}")
        else:
            report("err" if name != "companies.json" else "warn", f"Отсутствует {p} (запусти `python3 jobhunt.py init`)")

    cfg = None
    try:
        cfg = config.load_config(allow_example=True)
        enabled = [k for k, v in (cfg.get("sources") or {}).items() if isinstance(v, bool) and v]
        report("ok", f"Конфиг валиден · активных источников: {len(enabled)}")
    except Exception as e:
        report("err", f"Ошибка в config.toml: {e}")

    if cfg:
        provider, model, _ = ai.resolve_ai_settings(cfg)
        shown_model = model or ai.DEFAULT_MODELS.get(provider, "default")
        if provider not in ai.SUPPORTED_PROVIDERS:
            report("err", f"Неизвестный AI_PROVIDER={provider}")
        elif provider in CLI_BINARIES:
            binary = CLI_BINARIES[provider]
            path = shutil.which(binary)
            if path:
                report("ok", f"ИИ-провайдер: {provider} ({shown_model}) · найден {path}")
            else:
                report("err", f"ИИ-провайдер {provider}: утилита «{binary}» не найдена в PATH")
        elif provider == "openai":
            base = (os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1").strip()
            has_key = bool((os.getenv("OPENAI_API_KEY") or "").strip())
            if has_key or "api.openai.com" not in base:
                report("ok", f"ИИ-провайдер: openai ({shown_model}, {base})")
            else:
                report("err", "ИИ-провайдер openai: не задан OPENAI_API_KEY в .env (если у тебя подписка ChatGPT Plus/Pro — поставь AI_PROVIDER=codex)")
        elif provider == "anthropic":
            if (os.getenv("ANTHROPIC_API_KEY") or "").strip():
                report("ok", f"ИИ-провайдер: anthropic ({shown_model})")
            else:
                report("err", "ИИ-провайдер anthropic: не задан ANTHROPIC_API_KEY в .env (если у тебя подписка Claude Pro/Max — поставь AI_PROVIDER=claude)")

    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    chat = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if not token and not chat:
        report("warn", "Telegram не настроен — дайджест будет сохраняться локально в data/archive/")
    elif not token or not chat:
        report("err", "Telegram настроен частично: нужны обе переменные TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID")
    elif offline:
        report("ok", "Telegram-переменные заданы (сетевая проверка пропущена из-за --offline)")
    else:
        try:
            me = tg.api("getMe", timeout=15)
            report("ok", f"Telegram-бот активен: @{me.get('username')} · chat_id={chat} (для работы кнопок нужен запущенный `tg listen`)")
        except Exception as e:
            report("err", f"Ошибка проверки Telegram-бота: {e}")

    return 0 if ok else 1


def _render_plist(label: str, args: list[str], workdir: Path, log_path: Path, path_env: str, calendar: tuple[int, int] | None = None, keep_alive: bool = False) -> str:
    arg_lines = "\n".join(f"\t\t<string>{xml_escape(a)}</string>" for a in args)
    extra = ""
    if calendar is not None:
        h, m = calendar
        extra = (
            "\t<key>StartCalendarInterval</key>\n"
            f"\t<dict><key>Hour</key><integer>{h}</integer><key>Minute</key><integer>{m}</integer></dict>\n"
        )
    if keep_alive:
        extra += "\t<key>KeepAlive</key><true/>\n\t<key>ThrottleInterval</key><integer>20</integer>\n"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n'
        "<dict>\n"
        f"\t<key>Label</key><string>{xml_escape(label)}</string>\n"
        "\t<key>ProgramArguments</key>\n"
        "\t<array>\n"
        f"{arg_lines}\n"
        "\t</array>\n"
        f"\t<key>WorkingDirectory</key><string>{xml_escape(str(workdir))}</string>\n"
        "\t<key>EnvironmentVariables</key>\n"
        "\t<dict>\n"
        f"\t\t<key>PATH</key><string>{xml_escape(path_env)}</string>\n"
        "\t\t<key>LANG</key><string>en_US.UTF-8</string>\n"
        "\t</dict>\n"
        f"{extra}"
        f"\t<key>StandardOutPath</key><string>{xml_escape(str(log_path))}</string>\n"
        f"\t<key>StandardErrorPath</key><string>{xml_escape(str(log_path))}</string>\n"
        "</dict>\n"
        "</plist>\n"
    )


def _clean_path(py: str) -> str:
    raw = (os.environ.get("PATH") or "").split(os.pathsep)
    extras = [
        str(Path(py).parent),
        "/opt/homebrew/bin",
        str(Path.home() / ".local" / "bin"),
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    cleaned: list[str] = []
    for entry in [*extras, *raw]:
        if not entry or "agy-sessions" in entry or entry in cleaned:
            continue
        cleaned.append(entry)
    return os.pathsep.join(cleaned)


def generate_schedule(*, hour: int = 10, minute: int = 0, fmt: str = "auto"):
    root = config.ROOT
    py = sys.executable
    script = str(root / "jobhunt.py")
    if fmt == "auto":
        fmt = "launchd" if sys.platform == "darwin" else "cron"

    if fmt == "launchd":
        out_dir = root / "launchd"
        out_dir.mkdir(exist_ok=True)
        logs = Path.home() / "Library" / "Logs" / "jobhunt"
        path_env = _clean_path(py)
        digest_cmd = ["/usr/bin/caffeinate", "-i", py, script, "run"] if Path("/usr/bin/caffeinate").exists() else [py, script, "run"]
        digest_plist = out_dir / "com.jobhunt.digest.plist"
        buttons_plist = out_dir / "com.jobhunt.buttons.plist"
        digest_plist.write_text(
            _render_plist("com.jobhunt.digest", digest_cmd, root, logs / "digest.log", path_env, calendar=(hour, minute)),
            encoding="utf-8",
        )
        buttons_plist.write_text(
            _render_plist("com.jobhunt.buttons", [py, script, "tg", "listen"], root, logs / "buttons.log", path_env, keep_alive=True),
            encoding="utf-8",
        )
        print(f"✓ Сгенерированы файлы в {out_dir}/")
        print("\nДля установки в macOS launchd выполни:")
        print(f"  mkdir -p {logs} ~/Library/LaunchAgents")
        print(f"  cp {out_dir}/com.jobhunt.*.plist ~/Library/LaunchAgents/")
        print("  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jobhunt.digest.plist")
        print("  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jobhunt.buttons.plist")
        return

    if fmt == "cron":
        log_file = root / "data" / "digest.log"
        print("# Добавь строку в crontab (`crontab -e`):")
        print(f"{minute} {hour} * * * cd {root} && {py} {script} run >> {log_file} 2>&1")
        print("\n# Для фонового обработчика кнопок Telegram используй systemd (`python3 jobhunt.py schedule --format systemd`).")
        return

    if fmt == "systemd":
        print("# ~/.config/systemd/user/jobhunt-buttons.service")
        print("[Unit]")
        print("Description=Job Hunt Telegram Buttons Listener")
        print("After=network-online.target\n")
        print("[Service]")
        print(f"WorkingDirectory={root}")
        print(f"ExecStart={py} {script} tg listen")
        print("Restart=always")
        print("RestartSec=15\n")
        print("[Install]")
        print("WantedBy=default.target\n")
        print("# Включение:")
        print("# systemctl --user daemon-reload && systemctl --user enable --now jobhunt-buttons.service")
        return

    raise SystemExit(f"Неизвестный формат: {fmt}")
