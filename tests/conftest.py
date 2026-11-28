from collections.abc import Callable

import httpx2
import pytest


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def mock_http(handler: Callable[[httpx2.Request], httpx2.Response]) -> httpx2.Client:
    return httpx2.Client(transport=httpx2.MockTransport(handler))
