import logging
import re
from collections.abc import Sequence

_URL_RE = re.compile(r"https?://[^\s\"'<>]+")
_KEY_RE = re.compile(r"(?i)([?&]key=)[^&#\s\"'<>]*")
_MASK = "***"


def redact_url(url: str) -> str:
    """Replace the value of the `key` query parameter with ***."""
    return _KEY_RE.sub(lambda m: m.group(1) + _MASK, url)


def redact_text(text: str, secret: str | None) -> str:
    """Redact every URL in text, then any literal occurrence of secret."""
    text = _URL_RE.sub(lambda m: redact_url(m.group(0)), text)
    if secret:
        text = text.replace(secret, _MASK)
    return text


class _RedactionFilter(logging.Filter):
    def __init__(self, secrets: Sequence[str]) -> None:
        super().__init__()
        self._secrets = [s for s in secrets if s]

    def filter(self, record: logging.LogRecord) -> bool:
        message = redact_text(record.getMessage(), None)
        for secret in self._secrets:
            message = redact_text(message, secret)
        record.msg = message
        record.args = None
        return True


def install_log_redaction(secrets: Sequence[str]) -> None:
    """Quiet the httpx2 logger and redact secrets from root and httpx2 log records."""
    httpx_logger = logging.getLogger("httpx2")
    httpx_logger.setLevel(logging.WARNING)
    new_filter = _RedactionFilter(secrets)
    for logger in (logging.getLogger(), httpx_logger):
        for old in [f for f in logger.filters if isinstance(f, _RedactionFilter)]:
            logger.removeFilter(old)
        logger.addFilter(new_filter)
