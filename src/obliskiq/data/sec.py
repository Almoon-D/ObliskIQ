"""One request to the SEC: the declared User-Agent, the shared retry policy and the fair-access
pause. Read by the SEC's collectors and by the replay's loader.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import httpx

from ..errors import UpstreamError
from ..util.http import RetryPolicy, download_with_retry, get_with_retry


def _headers(user_agent: str | None) -> Mapping[str, str]:
    if user_agent is None:
        raise UpstreamError("SEC_USER_AGENT is unset; EDGAR refuses a request without one")
    return {"User-Agent": user_agent}


async def sec_get(
    client: httpx.AsyncClient,
    url: str,
    *,
    policy: RetryPolicy,
    user_agent: str | None,
    spacing: float,
    sleep: Callable[[float], Any],
) -> httpx.Response:
    """One request to the SEC with the declared User-Agent, then the fair-access pause
    (``insiders.request_spacing_seconds``). Without a User-Agent nothing is asked."""
    response = await get_with_retry(client, url, policy=policy, headers=_headers(user_agent))
    await sleep(spacing)
    return response


async def sec_download(
    client: httpx.AsyncClient,
    url: str,
    path: Path,
    *,
    policy: RetryPolicy,
    user_agent: str | None,
    spacing: float,
    sleep: Callable[[float], Any],
) -> int:
    """One file of the SEC's into ``path``, asked for as :func:`sec_get` asks; its HTTP status."""
    response = await download_with_retry(
        client, url, path, policy=policy, headers=_headers(user_agent)
    )
    await sleep(spacing)
    return response.status_code
