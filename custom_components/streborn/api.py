"""A small client for the STR agent's local HTTP API (docs/CONTROL-API.md)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import aiohttp

from .const import PORTS


class StrError(Exception):
    """The agent could not be reached or refused the call."""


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
        """
        order = [self.port] if self.port else []
        order += [p for p in PORTS if p != self.port]
        last: Exception | None = None
        for port in order:
            try:
                body = await self._request("GET", f"http://{self.host}:{port}/api/agent/version", timeout=5)
            except StrError as err:
                last = err
                continue
            if isinstance(body, dict) and body.get("version"):
                self.port = port
                return body
        raise StrError(f"no STR agent answers on {self.host} ({last})")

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
                    raise StrError(f"{method} {url}: {resp.status} {text[:200].strip()}")
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise StrError(f"{method} {url}: {err!r}") from err
        if not text:
            return None
        try:
            return json.loads(text)
        except ValueError:
            return text
