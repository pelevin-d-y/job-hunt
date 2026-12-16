#!/usr/bin/env python3
"""Единая точка входа Job Hunt (чистый Python 3.11+, без внешних зависимостей)."""
from __future__ import annotations

import sys

if sys.version_info < (3, 11):
    raise SystemExit(
        f"Требуется Python 3.11+, сейчас запущен {sys.version.split()[0]} ({sys.executable}).\n"
        "Варианты запуска:\n"
        "  • через uv (сам скачает Python 3.12): uv run jobhunt.py ...\n"
        "  • через Homebrew на macOS:            brew install python && python3 jobhunt.py ...\n"
        "  • явно указать версию:                python3.12 jobhunt.py ..."
    )

import argparse
import shutil
from datetime import datetime, timezone
from pathlib import Path

from src import collect, config, letter, score, setup_tools, tg, track


def run_pipeline(*, preview: bool = False, from_files: bool = False):
    cfg = config.load_config()
    send_tg = not preview and tg.is_configured(strict=True)
    ddir = config.data_dir()

    print(datetime.now(timezone.utc).isoformat(), "Старт сборки дайджеста", flush=True)
    try:
        if not (preview and from_files):
            collect.run_collect(use_seen=True, cfg=cfg)
        score.run_score(preview=preview, cfg=cfg)
    except Exception as e:
        if send_tg:
            try:
                tg.send_text(f"⚠️ Не удалось собрать дайджест: {e}", html_mode=False)
            except Exception as tg_err:
                print("Не удалось отправить уведомление об ошибке в Telegram:", tg_err, file=sys.stderr)
        raise

    if preview:
        print(f"Режим --preview: дайджест сохранён в {ddir / 'digest.md'}. Отправка и отметка seen пропущены.")
    else:
        archive_dir = ddir / "archive"
        archive_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S.000Z")
        digest_archive = archive_dir / f"{stamp}.md"
        selected_archive = archive_dir / f"{stamp}.json"
        shutil.copyfile(ddir / "digest.md", digest_archive)
        shutil.copyfile(ddir / "selected.json", selected_archive)
        if send_tg:
            tg.send_digest(ddir / "digest.md", archive_id=stamp)
        else:
            print(f"Telegram не настроен. Локальный дайджест сохранён в {digest_archive}")
        collect.mark_seen()

    print(datetime.now(timezone.utc).isoformat(), "Готово", flush=True)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="jobhunt.py",
        description="Локальный сборщик и ИИ-скоринг вакансий с доставкой в Telegram и трекером откликов.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Создать стартовые конфиги из шаблонов или пресета")
    p_init.add_argument(
        "--preset",
        choices=tuple(setup_tools.PRESETS.keys()),
        default="frontend",
        help="Стартовый пресет фильтров и профиля (по умолчанию frontend)",
    )
    p_init.add_argument("--list-presets", action="store_true", help="Показать список доступных пресетов")
    p_init.add_argument("--force", action="store_true", help="Перезаписать существующие конфиги")

    p_doc = sub.add_parser("doctor", help="Проверить окружение, конфиги, ИИ-провайдер и Telegram")
    p_doc.add_argument("--offline", action="store_true", help="Не делать сетевой запрос к Telegram")

    p_run = sub.add_parser("run", help="Полный прогон: сбор → ИИ-скоринг → архив/Telegram → mark seen")
    p_run.add_argument("--preview", action="store_true", help="Пробный запуск без отправки, архива и отметки seen")
    p_run.add_argument("--from-files", action="store_true", help="Вместе с --preview использовать последний сбор без сети")

    p_col = sub.add_parser("collect", help="Только сбор вакансий")
    p_col.add_argument("--all", action="store_true", help="Игнорировать seen.json")
    p_col.add_argument("--mark", action="store_true", help="Отметить selected.json в seen.json")

    p_sc = sub.add_parser("score", help="Только ИИ-скоринг последнего сбора")
    p_sc.add_argument("--preview", action="store_true", help="Не обновлять очередь queue.json")

    p_tg = sub.add_parser("tg", help="Команды Telegram-бота")
    tg_sub = p_tg.add_subparsers(dest="tg_cmd", required=True)
    tg_send = tg_sub.add_parser("send", help="Отправить дайджест в Telegram")
    tg_send.add_argument("file", nargs="?", help="Путь к файлу (по умолчанию data/digest.md)")
    tg_send.add_argument("--archive", help="Имя архива для inline-кнопок")
    tg_sub.add_parser("chat-id", help="Узнать TELEGRAM_CHAT_ID после /start боту")
    tg_btn = tg_sub.add_parser("buttons", help="Отправить inline-меню для старого архива")
    tg_btn.add_argument("archive", help="Имя архива без расширения (например 2026-12-15T10-00-00.000Z)")
    tg_sub.add_parser("listen", help="Запустить обработчик нажатий кнопок Telegram")

    p_let = sub.add_parser("letter", help="Сгенерировать черновик сопроводительного письма")
    p_let.add_argument("ref", help="ID вакансии из дайджеста, URL или '-' для чтения описания из stdin")
    p_let.add_argument(
        "--size",
        choices=tuple(letter.SIZE_RULES.keys()),
        default="normal",
        help="Объём письма: short (200–400), normal (500–1000, по умолчанию), long (1000–1500 симв.)",
    )
    p_let.add_argument("--no-clip", action="store_true", help="Не копировать письмо в буфер обмена")

    p_tr = sub.add_parser("track", help="Отметить статус вакансии или показать статистику конверсии")
    p_tr.add_argument("key", nargs="?", help="ID или URL вакансии")
    p_tr.add_argument("status", nargs="?", choices=track.STATES, help="Статус вакансии")
    p_tr.add_argument("reason", nargs="?", default="", help="Комментарий или причина пропуска")
    p_tr.add_argument("--days", type=int, default=30, help="Окно статистики в днях (по умолчанию 30)")

    p_sch = sub.add_parser("schedule", help="Сгенерировать конфиг автозапуска (launchd / cron / systemd)")
    p_sch.add_argument("--hour", type=int, default=10, help="Час запуска (0–23)")
    p_sch.add_argument("--minute", type=int, default=0, help="Минута запуска (0–59)")
    p_sch.add_argument("--format", choices=("auto", "launchd", "cron", "systemd"), default="auto")

    return p


def main(argv: list[str] | None = None) -> int:
    config.load_env()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.cmd == "init":
        if args.list_presets:
            setup_tools.list_presets()
        else:
            setup_tools.init_project(preset=args.preset, force=args.force)
        return 0
    if args.cmd == "doctor":
        return setup_tools.doctor(offline=args.offline)
    if args.cmd == "run":
        run_pipeline(preview=args.preview, from_files=args.from_files)
        return 0
    if args.cmd == "collect":
        if args.mark:
            collect.mark_seen()
        else:
            collect.run_collect(use_seen=not args.all)
        return 0
    if args.cmd == "score":
        score.run_score(preview=args.preview)
        return 0
    if args.cmd == "tg":
        if args.tg_cmd == "send":
            tg.send_digest(Path(args.file) if args.file else None, archive_id=args.archive)
        elif args.tg_cmd == "chat-id":
            tg.print_chat_ids()
        elif args.tg_cmd == "buttons":
            tg.send_buttons(args.archive)
        elif args.tg_cmd == "listen":
            tg.listen()
        return 0
    if args.cmd == "letter":
        letter.run_letter(args.ref, size=args.size, to_clipboard=not args.no_clip)
        return 0
    if args.cmd == "track":
        if args.key and args.status:
            track.record(args.key, args.status, args.reason)
        elif args.key or args.days < 1:
            parser.error("Для track нужны ID и статус либо --days с положительным числом")
        else:
            track.summary(track.events(), args.days)
        return 0
    if args.cmd == "schedule":
        setup_tools.generate_schedule(hour=args.hour, minute=args.minute, fmt=args.format)
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
