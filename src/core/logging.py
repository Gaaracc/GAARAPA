"""Structured single-line JSON logger with automatic secret redaction (DD-F10 §7)."""

from __future__ import annotations

import json
import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Iterable, Optional

from src.core.clock import Clock, SystemClock

REDACTED = "***REDACTED***"

# Pattern-based secret scrubbers (Bot token including `bot<token>` URLs, DB passwords, API keys)
_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)(?:bot)?\d{6,12}:[A-Za-z0-9_-]{35,}"),  # Telegram Bot token
    re.compile(r"(postgresql(?:\+asyncpg)?://[^:\s]+:)([^@\s]+)(@)"),  # PG URI password
    re.compile(r"(?i)((?:api[_-]?key|api[_-]?hash|secret[_-]?key|token|password)\s*[=:]\s*)([^\s,;\"']+)"),
    re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}\b"),  # OpenAI / Anthropic keys
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"),  # Google API keys
)


def redact_secrets(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Scrub known secret patterns and explicit secret literals from log text."""
    result = text
    for secret in extra_secrets:
        if secret and len(secret) >= 6:
            result = result.replace(secret, REDACTED)

    result = _SECRET_PATTERNS[0].sub(REDACTED, result)
    result = _SECRET_PATTERNS[1].sub(rf"\1{REDACTED}\3", result)
    result = _SECRET_PATTERNS[2].sub(rf"\1{REDACTED}", result)
    result = _SECRET_PATTERNS[3].sub(REDACTED, result)
    result = _SECRET_PATTERNS[4].sub(REDACTED, result)
    return result


class JsonRedactingFormatter(logging.Formatter):
    """Single-line JSON formatter with mandatory fields & secret scrubbing."""

    def __init__(self, clock: Clock | None = None, secrets: Iterable[str] = ()):
        super().__init__()
        self._clock = clock or SystemClock()
        self._secrets = tuple(s for s in secrets if s)

    def format(self, record: logging.LogRecord) -> str:
        raw_msg = record.getMessage()
        if record.exc_info:
            raw_msg = f"{raw_msg}\n{self.formatException(record.exc_info)}"
        clean_msg = redact_secrets(raw_msg, self._secrets)
        payload = {
            "ts_utc": self._clock.now_utc().isoformat(),
            "level": record.levelname,
            "service": getattr(record, "service", record.name),
            "event_id": getattr(record, "event_id", None),
            "run_id": getattr(record, "run_id", None),
            "err_code": getattr(record, "err_code", None),
            "msg": clean_msg,
        }
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(
    log_dir: Path,
    level: str = "INFO",
    clock: Clock | None = None,
    secrets: Iterable[str] = (),
    logger_name: Optional[str] = None,
) -> logging.Logger:
    """Configure rotating 20MB x 10 JSONL log file + console handler."""
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "app.jsonl"

    logger = logging.getLogger(logger_name)
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.handlers.clear()

    formatter = JsonRedactingFormatter(clock=clock, secrets=secrets)

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=20 * 1024 * 1024,
        backupCount=10,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)

    logger.addHandler(file_handler)
    logger.addHandler(stream_handler)
    # Silence verbose per-poll httpx/httpx2/httpcore INFO logs so logs stay clean and never spam URLs
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    return logger
