"""Uygulama yapılandırması, ortam değişkenleri ve PyInstaller uyumlu yol yönetimi."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

DEFAULT_MODEL = "gemini-2.5-flash"
DEFAULT_DELAY_SECONDS = 12
DEFAULT_MAX_CHUNK_CHARS = 3500
API_KEY_PLACEHOLDER = "BURAYA_GEMINI_API_ANAHTARINIZI_GIRIN"


def get_app_dir() -> Path:
    """Uygulamanın çalışma kök dizinini döndürür (PyInstaller frozen uyumlu)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


APP_DIR: Path = get_app_dir()
CONFIG_FILE: Path = APP_DIR / "config.json"

# .env dosyası varsa yükle (sistem ortam değişkenlerini ezmez)
load_dotenv(APP_DIR / ".env")


@dataclass
class AppConfig:
    """Kalıcı uygulama yapılandırma ayarları."""

    api_key: str = ""
    model: str = DEFAULT_MODEL
    delay_seconds: int = DEFAULT_DELAY_SECONDS
    preserve_english_terms: bool = True
    bilingual_mode: bool = False
    custom_glossary: str = ""
    last_output_dir: str = ""

    def resolved_api_key(self) -> str:
        """Önce config.json'daki geçerli anahtarı, yoksa GEMINI_API_KEY env değerini döndürür."""
        cleaned = self.api_key.strip()
        if cleaned and cleaned != API_KEY_PLACEHOLDER:
            return cleaned
        return os.getenv("GEMINI_API_KEY", "").strip()


def load_config(config_path: Path | None = None) -> AppConfig:
    """config.json dosyasını okur; dosya yoksa veya bozuksa varsayılanları döndürür."""
    target = config_path or CONFIG_FILE
    defaults = AppConfig()

    if not target.exists():
        env_key = os.getenv("GEMINI_API_KEY", "").strip()
        if env_key:
            defaults.api_key = env_key
        return defaults

    try:
        raw: dict[str, Any] = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return defaults

    api_key = str(raw.get("api_key", "") or "").strip()
    if api_key == API_KEY_PLACEHOLDER:
        api_key = ""
    if not api_key:
        api_key = os.getenv("GEMINI_API_KEY", "").strip()

    try:
        delay = max(0, int(raw.get("delay_seconds", DEFAULT_DELAY_SECONDS)))
    except (TypeError, ValueError):
        delay = DEFAULT_DELAY_SECONDS

    model = str(raw.get("model", DEFAULT_MODEL) or DEFAULT_MODEL).strip()
    preserve_terms = bool(raw.get("preserve_english_terms", True))
    bilingual_mode = bool(raw.get("bilingual_mode", False))
    custom_glossary = str(raw.get("custom_glossary", "") or "")
    last_output_dir = str(raw.get("last_output_dir", "") or "")

    return AppConfig(
        api_key=api_key,
        model=model,
        delay_seconds=delay,
        preserve_english_terms=preserve_terms,
        bilingual_mode=bilingual_mode,
        custom_glossary=custom_glossary,
        last_output_dir=last_output_dir,
    )


def save_config(config: AppConfig, config_path: Path | None = None) -> Path:
    """Yapılandırma nesnesini config.json dosyasına UTF-8 JSON olarak kaydeder."""
    target = config_path or CONFIG_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(asdict(config), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return target
