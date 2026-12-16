"""Единый интерфейс к ИИ-провайдерам: CLI (claude, antigravity, codex) и HTTP API (openai, anthropic)."""
import json
import os
import subprocess
import tempfile
import urllib.error
import urllib.request
from contextlib import nullcontext
from pathlib import Path

DEFAULT_MODELS = {
    "claude": "sonnet",
    "antigravity": "gemini-4-neon-medium",
    "codex": "",
    "openai": "gpt-4o-mini",
    "anthropic": "claude-sonnet-4-20250514",
}

SUPPORTED_PROVIDERS = tuple(DEFAULT_MODELS.keys())


def resolve_ai_settings(cfg: dict) -> tuple[str, str, int]:
    ai_cfg = cfg.get("ai") or {}
    provider = (os.getenv("AI_PROVIDER") or ai_cfg.get("provider") or "claude").strip().lower()
    model = (os.getenv("AI_MODEL") or ai_cfg.get("model") or "").strip()
    timeout = int(ai_cfg.get("timeout", 600))
    return provider, model, timeout


def _http_post_json(url: str, headers: dict[str, str], payload: dict, timeout: int) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read(1000).decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {e.code} от {url}: {err_body}") from e


def _ask_openai(model: str, text: str, timeout: int) -> str:
    base = (os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    api_key = (os.getenv("OPENAI_API_KEY") or "").strip()
    if not api_key and "api.openai.com" in base:
        raise RuntimeError("Не задан OPENAI_API_KEY в .env или переменных окружения")
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    data = _http_post_json(
        f"{base}/chat/completions",
        headers,
        {
            "model": model or DEFAULT_MODELS["openai"],
            "messages": [{"role": "user", "content": text}],
            "temperature": 0.2,
        },
        timeout,
    )
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("OpenAI-compatible API вернул пустой ответ")
    return (choices[0].get("message") or {}).get("content") or ""


def _ask_anthropic(model: str, text: str, timeout: int) -> str:
    api_key = (os.getenv("ANTHROPIC_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("Не задан ANTHROPIC_API_KEY в .env или переменных окружения")
    data = _http_post_json(
        "https://api.anthropic.com/v1/messages",
        {"x-api-key": api_key, "anthropic-version": "2023-06-01"},
        {
            "model": model or DEFAULT_MODELS["anthropic"],
            "max_tokens": 8192,
            "messages": [{"role": "user", "content": text}],
        },
        timeout,
    )
    parts = [b.get("text", "") for b in (data.get("content") or []) if b.get("type") == "text"]
    return "".join(parts)


def ask(provider: str, model: str | None, text: str, timeout: int = 600) -> str:
    provider = (provider or "claude").strip().lower()
    model = (model or "").strip()

    if provider == "openai":
        return _ask_openai(model, text, timeout)
    if provider == "anthropic":
        return _ask_anthropic(model, text, timeout)

    use_temp_cwd = False
    stdin_text = text

    if provider == "claude":
        cmd = [
            "claude",
            "-p",
            "--model",
            model or DEFAULT_MODELS["claude"],
            "--tools",
            "",
            "--strict-mcp-config",
            "--no-session-persistence",
        ]
    elif provider == "antigravity":
        use_temp_cwd = True
        deny = [
            "read_file(*)",
            "write_file(*)",
            "command(*)",
            "mcp(*)",
            "read_url(*)",
            "execute_url(*)",
            "download_url(*)",
        ]
        cmd = [
            "agy",
            "--model",
            model or DEFAULT_MODELS["antigravity"],
            "--sandbox",
            "--disable-slash-commands",
            "--settings",
            json.dumps({"permissions": {"deny": deny}}),
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
        ]
        stdin_text = json.dumps({"event": "user", "message": {"content": text}}, ensure_ascii=False) + "\n"
    elif provider == "codex":
        use_temp_cwd = True
        cmd = [
            "codex",
            "exec",
            "--sandbox",
            "read-only",
            "--skip-git-repo-check",
            "--ephemeral",
        ]
        if model:
            cmd += ["--model", model]
    else:
        raise ValueError(f"Неизвестный AI_PROVIDER: {provider}. Доступны: {', '.join(SUPPORTED_PROVIDERS)}")

    env = {k: v for k, v in os.environ.items() if not k.startswith("TELEGRAM_")}
    try:
        with (tempfile.TemporaryDirectory() if use_temp_cwd else nullcontext()) as cwd:
            run_cmd = list(cmd)
            codex_out = None
            if provider == "codex" and cwd:
                codex_out = Path(cwd) / "last_message.txt"
                run_cmd += ["-o", str(codex_out), "-"]
            result = subprocess.run(
                run_cmd,
                input=stdin_text,
                cwd=cwd,
                env=env,
                capture_output=True,
                check=True,
                text=True,
                timeout=timeout,
            )
            if codex_out and codex_out.exists():
                return codex_out.read_text(encoding="utf-8")
    except FileNotFoundError as e:
        raise RuntimeError(f"CLI-утилита «{cmd[0]}» не найдена в PATH (AI_PROVIDER={provider})") from e
    except subprocess.CalledProcessError as e:
        err = (e.stderr or e.stdout or "").strip()[-800:]
        raise RuntimeError(f"Провайдер {provider} завершился с кодом {e.returncode}: {err}") from e

    if provider != "antigravity":
        return result.stdout

    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        if event.get("event") == "result" and (event.get("result") or {}).get("status") == "SUCCESS":
            return event["result"]["response"]
    raise RuntimeError("Antigravity не вернул успешный результат")
