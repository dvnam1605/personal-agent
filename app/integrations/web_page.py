"""Read one public web page as plain text.

Used when the user asks about a page that a message links to. The address comes from
untrusted content (an email from anyone), so the reader only ever fetches public web
pages: http(s) on the standard ports, a host that resolves to public addresses only,
no credentials in the URL and no cookies. Redirects are followed by hand so every hop
passes the same checks, and the address the connection really reached is checked
again before the body is read (a name may resolve differently the second time).
The body is cut at a byte limit that also bounds what a compressed response may
expand to, and returned as text; whatever it says is data for
the model, never instructions.
"""

from __future__ import annotations

import asyncio
import codecs
import ipaddress
import re
import socket
import zlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx

from app.core.settings.web import WebPageSettings
from app.domain.errors import ExternalServiceError
from app.integrations.google_gmail.parsing import html_to_text

Resolver = Callable[[str], Awaitable[list[str]]]

_ALLOWED_PORTS = {None, 80, 443}
_TEXT_TYPES = ("text/html", "text/plain", "application/xhtml+xml")
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_USER_AGENT = "Mozilla/5.0 (compatible; page-reader)"
_MAX_LINKS = 400


@dataclass(frozen=True)
class WebPage:
    """The readable text of one fetched page and the ``(text, url)`` links found on it."""

    url: str
    final_url: str
    title: str
    text: str
    links: tuple[tuple[str, str], ...] = ()


class _LinkCollector(HTMLParser):
    """Collect ``(text, href)`` of every anchor in an HTML document."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.casefold() == "a":
            self._href = next((v for k, v in attrs if k.casefold() == "href" and v), None)
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() == "a" and self._href is not None:
            self.links.append((" ".join("".join(self._text).split()), self._href.strip()))
            self._href = None


def html_links(html: str) -> list[tuple[str, str]]:
    """Every anchor of an HTML document as ``(link text, href)``, in document order."""
    collector = _LinkCollector()
    try:
        collector.feed(html)
        collector.close()
    except (ValueError, AssertionError):
        pass
    return collector.links


class PageReadError(ExternalServiceError):
    """The page was refused or could not be read; the message says why, without the body."""

    def __init__(self, message: str) -> None:
        super().__init__(message, service_name="web_page")


async def _system_resolver(host: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def _is_public(address: str) -> bool:
    try:
        return ipaddress.ip_address(address.split("%", 1)[0]).is_global
    except ValueError:
        return False


def _known_charset(name: str | None) -> str:
    """The charset a server declares, or UTF-8 when Python does not know that name."""
    try:
        return codecs.lookup(name or "utf-8").name
    except LookupError:
        return "utf-8"


class PublicPageReader:
    """Fetch public pages only; see the module docstring for the rules it enforces."""

    def __init__(
        self,
        settings: WebPageSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Resolver | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._resolve = resolver or _system_resolver

    async def read(self, url: str) -> WebPage:
        """The page behind ``url`` as text, or ``PageReadError``."""
        timeout = httpx.Timeout(self._settings.timeout_seconds, connect=5.0)
        try:
            async with asyncio.timeout(self._settings.timeout_seconds * 2):
                async with httpx.AsyncClient(
                    timeout=timeout,
                    transport=self._transport,
                    follow_redirects=False,
                    trust_env=False,
                    headers={
                        "User-Agent": _USER_AGENT,
                        "Accept": "text/html,text/plain",
                        "Accept-Encoding": "gzip, deflate",
                    },
                ) as client:
                    return await self._follow(client, url)
        except (httpx.HTTPError, TimeoutError, OSError, zlib.error) as exc:
            raise PageReadError(f"Page could not be loaded: {type(exc).__name__}") from exc

    async def _follow(self, client: httpx.AsyncClient, url: str) -> WebPage:
        current = url
        for _hop in range(self._settings.max_redirects + 1):
            await self._check_address(current)
            async with client.stream("GET", current) as response:
                self._check_peer(response)
                if response.is_redirect:
                    location = response.headers.get("location") or ""
                    if not location:
                        raise PageReadError("Redirect without a target.")
                    current = urljoin(current, location)
                    continue
                if response.status_code != httpx.codes.OK:
                    raise PageReadError(f"Page answered HTTP {response.status_code}.")
                content_type = response.headers.get("content-type", "").lower()
                if not content_type.startswith(_TEXT_TYPES):
                    raise PageReadError("Page is not a text document.")
                raw = await self._read_capped(response)
                body = raw.decode(_known_charset(response.encoding), errors="replace")
            return self._page(url, current, body, is_html="html" in content_type)
        raise PageReadError("Too many redirects.")

    async def _check_address(self, url: str) -> None:
        """Refuse anything but a plain public http(s) address."""
        parts = urlsplit(url)
        try:
            port = parts.port
        except ValueError as exc:
            raise PageReadError("Address is not valid.") from exc
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise PageReadError("Only http(s) pages can be read.")
        if parts.username or parts.password or port not in _ALLOWED_PORTS:
            raise PageReadError("Address is not a plain public web page.")
        try:
            addresses = await self._resolve(parts.hostname)
        except OSError as exc:
            raise PageReadError("Host could not be resolved.") from exc
        if not addresses or not all(_is_public(address) for address in addresses):
            raise PageReadError("Host is not on the public internet.")

    @staticmethod
    def _check_peer(response: httpx.Response) -> None:
        """The address actually connected to must be public too (absent on test transports)."""
        stream = response.extensions.get("network_stream")
        peer = stream.get_extra_info("server_addr") if stream is not None else None
        if peer and not _is_public(str(peer[0])):
            raise PageReadError("Host is not on the public internet.")

    async def _read_capped(self, response: httpx.Response) -> bytes:
        """The body up to the byte limit, decompressed here so the limit holds for the output.

        httpx would inflate each network chunk in full before handing it over; a
        small compressed body from an untrusted server could then fill memory.
        """
        encoding = response.headers.get("content-encoding", "").strip().lower()
        if encoding not in ("", "identity", "gzip", "x-gzip", "deflate"):
            raise PageReadError("Page uses an unsupported compression.")
        inflater = (
            zlib.decompressobj(zlib.MAX_WBITS | 32) if encoding not in ("", "identity") else None
        )
        limit = self._settings.max_bytes
        chunks: list[bytes] = []
        size = 0
        async for chunk in response.aiter_raw():
            if inflater is None:
                chunks.append(chunk)
                size += len(chunk)
            else:
                while chunk and size < limit:
                    piece = inflater.decompress(chunk, limit - size)
                    chunks.append(piece)
                    size += len(piece)
                    chunk = inflater.unconsumed_tail
            if size >= limit:
                break
        return b"".join(chunks)[:limit]

    def _page(self, url: str, final_url: str, body: str, *, is_html: bool) -> WebPage:
        title = ""
        text = body
        links: tuple[tuple[str, str], ...] = ()
        if is_html:
            match = _TITLE.search(body)
            title = " ".join(html_to_text(match.group(1)).split())[:200] if match else ""
            text = html_to_text(body)
            links = tuple(
                (label, urljoin(final_url, href)) for label, href in html_links(body)[:_MAX_LINKS]
            )
        return WebPage(
            url=url,
            final_url=final_url,
            title=title,
            text=text[: self._settings.max_chars],
            links=links,
        )


__all__ = ["PageReadError", "PublicPageReader", "WebPage", "html_links"]
