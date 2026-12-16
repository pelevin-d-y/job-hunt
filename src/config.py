"""Конфигурация, пути и чтение .env (только стандартная библиотека Python 3.11+)."""
import json
import os
import tomllib
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def config_dir() -> Path:
    return Path(os.environ.get("JOBHUNT_CONFIG_DIR") or (ROOT / "config"))


def data_dir() -> Path:
    path = Path(os.environ.get("JOBHUNT_DATA_DIR") or (ROOT / "data"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def prompts_dir() -> Path:
    return Path(os.environ.get("JOBHUNT_PROMPTS_DIR") or (ROOT / "prompts"))


def env_path() -> Path:
    return Path(os.environ.get("JOBHUNT_ENV_FILE") or (ROOT / ".env"))


def load_env(path: Path | None = None) -> dict[str, str]:
    """Читает .env и добавляет отсутствующие переменные в os.environ.

    Переменные, уже заданные в окружении командной строки, имеют приоритет.
    """
    target = path or env_path()
    loaded: dict[str, str] = {}
    if not target.exists():
        return loaded
    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            loaded[key] = value
            os.environ.setdefault(key, value)
    return loaded


def _deep_merge(base: dict, override: dict) -> dict:
    result = deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = deepcopy(v)
    return result


def load_example_config() -> dict:
    example = ROOT / "config" / "config.example.toml"
    return tomllib.loads(example.read_text(encoding="utf-8"))


def load_config(*, allow_example: bool = False) -> dict:
    base = load_example_config()
    cfg_file = config_dir() / "config.toml"
    if not cfg_file.exists():
        if allow_example:
            return base
        raise SystemExit(
            f"Не найден файл настроек {cfg_file}.\n"
            "Создай стартовые конфиги командой: python3 jobhunt.py init"
        )
    user_cfg = tomllib.loads(cfg_file.read_text(encoding="utf-8"))
    merged = _deep_merge(base, user_cfg)
    # Если пользователь явно переопределил [digest.roles], не подмешиваем дефолтные роли из примера.
    if "digest" in user_cfg and "roles" in user_cfg["digest"]:
        merged["digest"]["roles"] = deepcopy(user_cfg["digest"]["roles"])
    return merged


def load_companies(*, allow_example: bool = False) -> dict[str, list[str]]:
    path = config_dir() / "companies.json"
    if not path.exists():
        if allow_example:
            path = ROOT / "config" / "companies.example.json"
        else:
            return {"greenhouse": [], "lever": [], "ashby": []}
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {
        "greenhouse": list(raw.get("greenhouse") or []),
        "lever": list(raw.get("lever") or []),
        "ashby": list(raw.get("ashby") or []),
    }


def load_text_file(filename: str) -> str:
    path = config_dir() / filename
    if not path.exists():
        raise SystemExit(
            f"Не найден файл {path}.\n"
            "Создай стартовые конфиги командой: python3 jobhunt.py init"
        )
    return path.read_text(encoding="utf-8").strip()


def load_prompt(filename: str) -> str:
    path = prompts_dir() / filename
    if not path.exists():
        raise SystemExit(f"Не найден шаблон промпта: {path}")
    return path.read_text(encoding="utf-8").strip()
