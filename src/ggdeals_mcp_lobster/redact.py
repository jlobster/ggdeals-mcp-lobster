import logging
import re
from collections.abc import Sequence

_URL_RE = re.compile(r"https?://[^\s\"'<>]+")
_KEY_RE = re.compile(r"(?i)([?&]key=)[^&#\s\"'<>]*")
_MASK = "***"

# Secrets read by the single installed record factory.
_secrets: set[str] = set()


def redact_url(url: str) -> str:
    """Replace the value of the `key` query parameter with ***."""
    return _KEY_RE.sub(lambda m: m.group(1) + _MASK, url)


def redact_text(text: str, secret: str | None) -> str:
    """Redact every URL in text, then any literal occurrence of secret."""
    text = _URL_RE.sub(lambda m: redact_url(m.group(0)), text)
    if secret:
        text = text.replace(secret, _MASK)
    return text


def _redact_all(text: str) -> str:
    text = redact_text(text, None)
    for secret in sorted(_secrets, key=len, reverse=True):
        text = text.replace(secret, _MASK)
    return text


def _redact_record(record: logging.LogRecord) -> None:
    if record.exc_info and record.exc_info[0] is not None:
        # Format now so the handler never sees the unredacted traceback.
        formatted = logging.Formatter().formatException(record.exc_info)
        record.exc_text = _redact_all(formatted)
        record.exc_info = None
    if record.stack_info:
        record.stack_info = _redact_all(record.stack_info)
    try:
        message = record.getMessage()
    except Exception:  # noqa: BLE001 - malformed log call: fail closed
        parts = [str(record.msg)]
        args = record.args
        if isinstance(args, dict):
            parts.extend(repr(v) for v in args.values())
        elif args:
            parts.extend(repr(a) for a in args)
        message = " ".join(parts)
    record.msg = _redact_all(message)
    record.args = ()


def install_log_redaction(secrets: Sequence[str]) -> None:
    """Quiet the httpx2 logger and redact secrets from every log record.

    Redaction happens when each record is created, so it covers all loggers.
    Safe to call repeatedly: secrets accumulate and the factory is wrapped once.
    """
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    _secrets.update(s for s in secrets if s)
    previous = logging.getLogRecordFactory()
    if getattr(previous, "_ggdeals_redacting", False):
        return

    def factory(*args, **kwargs) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        _redact_record(record)
        return record

    factory._ggdeals_redacting = True  # type: ignore[attr-defined]
    logging.setLogRecordFactory(factory)
