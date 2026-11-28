import logging
from collections.abc import Callable

import httpx2
import pytest

from ggdeals_mcp_lobster import redact


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def _isolate_log_redaction():
    factory = logging.getLogRecordFactory()
    level = logging.getLogger("httpx2").level
    redact._secrets.clear()
    yield
    logging.setLogRecordFactory(factory)
    logging.getLogger("httpx2").setLevel(level)
    redact._secrets.clear()


def mock_http(handler: Callable[[httpx2.Request], httpx2.Response]) -> httpx2.Client:
    return httpx2.Client(transport=httpx2.MockTransport(handler))
