# Job Hunt

Локальный ежедневный дайджест вакансий на чистом **Python 3.11+** без единой внешней зависимости (`pip install` не нужен).

Собирает вакансии с ATS-бордов компаний, зарубежных и RU/СНГ-площадок, проверяет актуальность ссылок, оценивает совпадение с твоим резюме через ИИ в защищённом режиме, присылает дайджест в Telegram с inline-кнопками для трекинга откликов и умеет писать черновики сопроводительных писем.

## Что умеет

- **Сбор из 15+ источников:**
  - Публичные API: Greenhouse, Lever, Ashby (100+ компаний в шаблоне), Remotive, Remote OK, Himalayas, We Work Remotely, HN Who's Hiring.
  - RU/СНГ и открытые страницы: HH.ru, Хабр Карьера, Getmatch, Djinni, Remote Rocketship, публичные Telegram-каналы (`t.me/s/`), карьерные страницы Яндекса и Хантфлоу (плюс опциональные Wellfound и LinkedIn).
- **Проверка живости и географии:** открывает страницы вакансий, отсеивает 404/архивные позиции и несовместимую географию/часовые пояса до отправки в ИИ.
- **ИИ-скоринг под твой профиль:** выбирает топ вакансий с учётом квот по ролям, разбивает на разделы (`🟢 Откликнуться сегодня`, `🟡 Перспективные`, `🔵 Для тренировки`, `🌍 Уточнить географию`) и дедуплицирует уже показанные.
- **Любой ИИ-провайдер:** Claude Code CLI (`claude`), Antigravity CLI (`agy`), Codex CLI (`codex`), любой OpenAI-compatible API (OpenAI, OpenRouter, DeepSeek, локальная Ollama) или Anthropic API.
- **Telegram-бот с кнопками и трекер конверсии:** отмечай прямо в чате «Интересно / Откликнулся / Интервью / Оффер / Отказ / Пропустить» и запрашивай черновик сопроводительного письма одной кнопкой. Все данные хранятся локально в `data/tracker.jsonl`.

## Быстрый старт (5 минут)

Требуется только **Python 3.11+** и один из ИИ-провайдеров (CLI или API-ключ).

> Если на машине стоит старый системный Python (например, `3.9` на macOS):
> - `uv`, `mise`, `pyenv` и `asdf` сами подхватят версию из `.python-version` (`3.12`);
> - через [uv](https://docs.astral.sh/uv/) можно запускать вообще без установки Python: `uv run jobhunt.py init` (подставляй `uv run` вместо `python3`);
> - либо установи свежий Python: `brew install python` (macOS) / `apt install python3.12` (Linux).

### 1. Создай стартовые конфиги (выбери пресет)

```sh
python3 jobhunt.py init                     # Frontend / Full-stack (по умолчанию)
python3 jobhunt.py init --preset backend    # Backend (Python / Go / Java / Node.js)
python3 jobhunt.py init --preset devops     # DevOps / SRE / Platform
python3 jobhunt.py init --preset qa         # QA Automation / SDET
python3 jobhunt.py init --list-presets      # Показать все пресеты
```

Команда скопирует выбранный пресет и шаблоны в рабочие файлы (они уже добавлены в `.gitignore`, так что твои личные данные не попадут в git):
- `config/resume.md` — твои факты, опыт, цели и пробелы;
- `config/profile.md` — приоритеты и критерии оценки вакансий;
- `config/config.toml` — стек, фильтры по названию и географии, включённые источники, роли и лимиты дайджеста;
- `config/companies.json` — список ATS-бордов (Greenhouse / Lever / Ashby);
- `.env` — токены Telegram и ключи ИИ.

### 2. Заполни профиль и проверь окружение

Отредактируй `config/resume.md`, `config/profile.md` и `config/config.toml` под свой стек и локацию, затем запусти самопроверку:

```sh
python3 jobhunt.py doctor
```

### 3. Сделай пробный локальный запуск (без Telegram)

```sh
python3 jobhunt.py run --preview
```

Результат появится в `data/digest.md` (без отправки в Telegram и без пометки вакансий как просмотренных).
Чтобы пересчитать скоринг на том же сборе (например, после правки `profile.md` или смены модели) без повторных запросов к площадкам:

```sh
python3 jobhunt.py run --preview --from-files
```

## Настройка ИИ-провайдера

Провайдер и модель задаются в `config/config.toml` (`[ai]`) или в `.env` (переменные окружения имеют приоритет).

**По обычной подписке (без API-ключа):**

| `AI_PROVIDER` | Как работает | Модель по умолчанию | Что нужно |
|---|---|---|---|
| `claude` | Claude Code CLI (`claude -p`) | `sonnet` | Подписка Claude Pro/Max + `claude login` |
| `codex` | OpenAI Codex CLI (`codex exec`) | по умолчанию из Codex | Подписка ChatGPT Plus/Pro + `codex login` |
| `antigravity` | Antigravity CLI (`agy`) | `gemini-4-neon-medium` | Установленный и авторизованный `agy` |

**По API-ключу (отдельная оплата за токены или локальная модель):**

| `AI_PROVIDER` | Как работает | Модель по умолчанию | Что нужно |
|---|---|---|---|
| `openai` | HTTP API (OpenAI / OpenRouter / Ollama) | `gpt-4o-mini` | `OPENAI_API_KEY` (+ опционально `OPENAI_BASE_URL`) |
| `anthropic` | HTTP API Anthropic | `claude-sonnet-4-20250514` | `ANTHROPIC_API_KEY` |

> Важно: подписка ChatGPT Plus/Pro **не даёт** `OPENAI_API_KEY`. Для работы по подписке OpenAI ставь `AI_PROVIDER=codex` (а не `openai`) и авторизуйся через `codex login`. То же самое для Claude: по подписке используй `AI_PROVIDER=claude`, а не `anthropic`.

Пример разового прогона с другой моделью:

```sh
AI_PROVIDER=openai AI_MODEL=gpt-4o python3 jobhunt.py run --preview --from-files
```

Пример для локальной Ollama (бесплатно, без API-ключа):

```dotenv
AI_PROVIDER=openai
AI_MODEL=qwen2.5:14b
OPENAI_BASE_URL=http://localhost:11434/v1
```

## Подключение Telegram-бота (опционально)

Без настроек Telegram скрипт спокойно работает локально и сохраняет архив дайджестов в `data/archive/`.

Для доставки в Telegram:
1. Создай бота через [@BotFather](https://t.me/BotFather) (`/newbot`) и добавь токен в `.env` → `TELEGRAM_BOT_TOKEN`.
2. Напиши своему боту `/start`.
3. Получи `chat_id` и скопируй его в `.env`:
   ```sh
   python3 jobhunt.py tg chat-id
   ```
4. Проверь доставку:
   ```sh
   python3 jobhunt.py run
   ```
5. **Обязательно для работы кнопок:** запусти обработчик нажатий в отдельном терминале (или поставь в автозапуск через `python3 jobhunt.py schedule`):
   ```sh
   python3 jobhunt.py tg listen
   ```

> [!IMPORTANT]
> **Почему кнопки в Telegram «висят» (крутится загрузка)?**
> Inline-кнопки под дайджестом (переход по вакансиям, отметка статусов, генерация писем) обрабатываются локально. Пока `python3 jobhunt.py tg listen` **не запущен**, Telegram будет бесконечно ждать ответа от бота. Запусти `tg listen` в отдельном окне терминала или настрой фоновый автозапуск через `python3 jobhunt.py schedule`.

> Не запускай `tg chat-id` и второй `tg listen` одновременно — Telegram API вернёт `409 Conflict`.

## Сопроводительные письма и трекер из терминала

```sh
# Сгенерировать письмо по ID из дайджеста или URL (автоматически копируется в буфер обмена)
python3 jobhunt.py letter a1b2c3d4e5                # обычное: 500–1000 символов (по умолчанию)
python3 jobhunt.py letter a1b2c3d4e5 --size short   # короткое: 200–400 символов (массовые отклики)
python3 jobhunt.py letter a1b2c3d4e5 --size long    # подробное: 1000–1500 символов (ключевая вакансия)

# Письмо для любой внешней вакансии через stdin
pbpaste | python3 jobhunt.py letter -        # macOS
xclip -o | python3 jobhunt.py letter -       # Linux

# Отметить статус вакансии вручную
python3 jobhunt.py track a1b2c3d4e5 интерес
python3 jobhunt.py track a1b2c3d4e5 отклик
python3 jobhunt.py track a1b2c3d4e5 интервью
python3 jobhunt.py track a1b2c3d4e5 отказ "Нужен английский C1"
python3 jobhunt.py track a1b2c3d4e5 пропуск "Обязательный офис"

# Показать статистику конверсии за 30 дней и открытые позиции
python3 jobhunt.py track --days 30
```

## Автозапуск по расписанию

Скрипт умеет сам сгенерировать готовые конфиги под твою ОС и текущие пути:

```sh
# macOS (генерирует launchd/com.jobhunt.*.plist с твоим Python и путями)
python3 jobhunt.py schedule --hour 10 --minute 0

# Linux cron (ежедневный дайджест)
python3 jobhunt.py schedule --format cron --hour 10 --minute 0

# Linux systemd --user (фоновый обработчик кнопок Telegram)
python3 jobhunt.py schedule --format systemd
```

## Как устроен проект

```
├── jobhunt.py               # Единая CLI точка входа
├── config/                  # Личные настройки (в git только *.example.* и presets/)
│   ├── config.example.toml  # Фильтры, география, источники, роли, квоты, ИИ (frontend)
│   ├── companies.example.json
│   ├── profile.example.md
│   ├── resume.example.md
│   └── presets/             # Готовые пресеты: backend, devops, qa
├── prompts/                 # Редактируемые системные промпты
│   ├── score.md
│   └── letter.md
├── src/                     # Код (чистый Python stdlib)
│   ├── config.py            # Чтение .env и config.toml
│   ├── feeds.py             # Парсеры площадок
│   ├── collect.py           # Фильтрация, дедупликация, проверка живости
│   ├── ai.py                # Провайдеры ИИ (CLI + HTTP API)
│   ├── score.py             # Скоринг, валидация ответа, рендер HTML
│   ├── tg.py                # Telegram Bot API и long-polling кнопок
│   ├── buttons.py           # Inline-клавиатуры архива
│   ├── letter.py            # Генератор сопроводительных писем
│   ├── track.py             # Трекер tracker.jsonl и конверсия
│   └── setup_tools.py       # init, doctor, schedule
├── data/                    # Рабочие файлы и архивы (в .gitignore)
└── tests/                   # Юнит-тесты без сети
```

## Безопасность

Тексты вакансий считаются **недоверенными данными** (в них может встретиться prompt injection):
- CLI-провайдеры запускаются без инструментов (`claude --tools ""`, `agy --sandbox` с запретом файлов/команд/сети/MCP, `codex --sandbox read-only`) и без передачи переменных `TELEGRAM_*` в окружение.
- Ответ модели проходит строгую валидацию JSON-схемы; URL вакансий никогда не берутся из ответа модели — подставляются только исходные проверенные ссылки.
- Весь текст перед отправкой в Telegram HTML-экранируется.
- Бот принимает нажатия кнопок только из твоего личного чата (`TELEGRAM_CHAT_ID`) и не отправляет никаких откликов работодателям.

## Важно про источники и ToS

Проект предназначен исключительно для **личного поиска работы**. Часть источников работает через официальные публичные API (Greenhouse, Lever, Ashby, Remotive, Remote OK, Himalayas, WWR, HN), а часть читает открытые веб-страницы (HH, Хабр Карьера, Getmatch, Djinni, Telegram `t.me/s/`, Wellfound, LinkedIn).

- HTML-источники могут время от времени менять вёрстку или ограничивать частоту запросов (CAPTCHA / 403) — сбой одного источника не останавливает сбор остальных и попадает в блок `⚠️ Сбои источников`.
- При появлении CAPTCHA на HH.ru проверка страниц останавливается автоматически (обход CAPTCHA не используется).
- Любой источник можно отключить в `[sources]` файла `config/config.toml`.

## Тесты

```sh
python3 -m unittest discover -s tests -v
```

## Лицензия

[MIT](LICENSE)
