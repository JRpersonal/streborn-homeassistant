"""A small client for the STR agent's local HTTP API (docs/CONTROL-API.md)."""

from __future__ import annotations

import asyncio
import errno
import json
from typing import Any

import aiohttp

from .const import PORTS


class StrError(Exception):
    """The agent could not be reached or refused the call.

    answered is True when the speaker itself replied: an HTTP answer came back,
    or the connection was refused at once. A timeout or an unreachable address
    leaves it False, because that says nothing about what runs on the speaker.
    """

    def __init__(self, message: str, *, answered: bool = False) -> None:
        super().__init__(message)
        self.answered = answered


class NoAgentError(StrError):
    """The speaker is there, but no STR agent answers on any of its ports."""


class StrClient:
    """One STR speaker, addressed by host and (once known) port."""

    def __init__(self, session: aiohttp.ClientSession, host: str, port: int | None = None) -> None:
        self._session = session
        self.host = host
        self.port = port

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port or PORTS[0]}"

    async def probe(self) -> dict[str, Any]:
        """Find the port the agent answers on and return /api/agent/version.

        An open port proves nothing: only an answer carrying a version counts.
        Both ports are asked at once, so a port that hangs or fails (on an
        sm2 speaker such as the SoundTouch 10, :17008 is Bose's SoftwareUpdate
        or nothing at all) costs no extra time and never hides the agent on
        the other one.

        Raises NoAgentError when the speaker answered but no agent did, and a
        plain StrError when nothing answered at all (asleep, off the network,
        a lost packet): only the first one says the speaker runs no STR.
        """
        order = [self.port] if self.port else []
        order += [p for p in PORTS if p != self.port]
        answers = await asyncio.gather(*(self._ask_version(p) for p in order))
        for port, (body, _) in zip(order, answers, strict=True):
            if body is not None:
                self.port = port
                return body
        errors = [err for _, err in answers if err is not None]
        detail = "; ".join(str(err) for err in errors)
        if any(err.answered for err in errors):
            raise NoAgentError(f"no STR agent answers on {self.host} ({detail})", answered=True)
        raise StrError(f"{self.host} does not answer ({detail})")

    async def _ask_version(self, port: int) -> tuple[dict[str, Any] | None, StrError | None]:
        url = f"http://{self.host}:{port}/api/agent/version"
        try:
            body = await self._request("GET", url, timeout=5)
        except StrError as err:
            return None, err
        if isinstance(body, dict) and body.get("version"):
            return body, None
        return None, StrError(f"GET {url}: no agent version in the answer", answered=True)

    async def get(self, path: str, timeout: float = 8) -> Any:
        return await self._request("GET", self.base_url + path, timeout=timeout)

    async def post(self, path: str, body: Any = None, timeout: float = 15) -> Any:
        return await self._request("POST", self.base_url + path, body, timeout)

    async def put(self, path: str, body: Any = None, timeout: float = 15) -> Any:
        return await self._request("PUT", self.base_url + path, body, timeout)

    async def delete(self, path: str, timeout: float = 15) -> Any:
        return await self._request("DELETE", self.base_url + path, timeout=timeout)

    async def _request(self, method: str, url: str, body: Any = None, timeout: float = 8) -> Any:
        kwargs: dict[str, Any] = {"timeout": aiohttp.ClientTimeout(total=timeout)}
        if body is not None:
            kwargs["json"] = body
        try:
            async with self._session.request(method, url, **kwargs) as resp:
                text = await resp.text()
                if resp.status >= 400:
                    raise StrError(f"{method} {url}: {resp.status} {text[:200].strip()}", answered=True)
        except aiohttp.ClientConnectorError as err:
            raise StrError(f"{method} {url}: {err!r}", answered=_refused(err.os_error)) from err
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise StrError(f"{method} {url}: {err!r}") from err
        if not text:
            return None
        try:
            return json.loads(text)
        except ValueError:
            return text


def _refused(err: OSError | None) -> bool:
    """The speaker turned the connection down: it is there, nothing listens."""
    return isinstance(err, ConnectionRefusedError) or getattr(err, "errno", None) == errno.ECONNREFUSED
