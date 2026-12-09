"""The page reader fetches public web pages only and returns bounded text."""

from __future__ import annotations

import httpx
import pytest

from app.core.settings.web import WebPageSettings
from app.integrations.web_page import PageReadError, PublicPageReader

PUBLIC = "93.184.216.34"
HOSTS = {
    "news.example.com": [PUBLIC],
    "go.example.com": [PUBLIC],
    "intranet.example.com": ["10.0.0.5"],
    "mixed.example.com": [PUBLIC, "127.0.0.1"],
    "metadata.example.com": ["169.254.169.254"],
}


async def _resolve(host: str) -> list[str]:
    if host not in HOSTS:
        raise OSError("unknown host")
    return HOSTS[host]


def _reader(handler: httpx.MockTransport, **overrides: int) -> PublicPageReader:
    settings = WebPageSettings(**overrides)  # type: ignore[arg-type]
    inner = handler.handler

    def streamed(request: httpx.Request) -> httpx.Response:
        return _as_stream(inner(request))  # type: ignore[arg-type]

    return PublicPageReader(settings, transport=httpx.MockTransport(streamed), resolver=_resolve)


def _as_stream(response: httpx.Response) -> httpx.Response:
    """A preloaded test response as a body still to be read, like one from the network."""
    if not response.is_stream_consumed:
        return response
    return httpx.Response(
        response.status_code,
        headers=response.headers,
        stream=httpx.ByteStream(response.content),
    )


def _html(body: str, title: str = "Tuyển dụng") -> httpx.Response:
    return httpx.Response(
        200,
        headers={"content-type": "text/html; charset=utf-8"},
        text=f"<html><head><title>{title}</title><style>p{{}}</style></head>"
        f"<body><script>x()</script>{body}</body></html>",
    )


async def test_a_public_page_is_returned_as_text_with_its_title() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _html("<p>Kỹ sư AI</p><p>Lương thỏa thuận</p>")

    page = await _reader(httpx.MockTransport(handler)).read("https://news.example.com/jobs/1")
    assert page.title == "Tuyển dụng"
    assert "Kỹ sư AI" in page.text and "Lương thỏa thuận" in page.text
    assert "x()" not in page.text
    assert "cookie" not in seen[0].headers


async def test_redirects_are_followed_and_the_final_address_is_reported() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "go.example.com":
            return httpx.Response(302, headers={"location": "https://news.example.com/a"})
        return _html("<p>Nội dung bài viết</p>")

    page = await _reader(httpx.MockTransport(handler)).read("https://go.example.com/r?x=1")
    assert page.final_url == "https://news.example.com/a"
    assert page.url == "https://go.example.com/r?x=1"


@pytest.mark.parametrize(
    "url",
    [
        "https://intranet.example.com/admin",
        "https://mixed.example.com/",
        "http://metadata.example.com/latest/meta-data",
        "http://127.0.0.1/",
        "http://[::1]/",
        "file:///etc/passwd",
        "ftp://news.example.com/x",
        "https://user:pw@news.example.com/",
        "https://news.example.com:8443/",
        "https://unknown.example.com/",
    ],
)
async def test_addresses_that_are_not_public_web_pages_are_never_requested(url: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"must not request {request.url}")

    with pytest.raises(PageReadError):
        await _reader(httpx.MockTransport(handler)).read(url)


async def test_a_redirect_to_a_private_host_is_refused() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.host)
        return httpx.Response(302, headers={"location": "http://intranet.example.com/secret"})

    with pytest.raises(PageReadError):
        await _reader(httpx.MockTransport(handler)).read("https://go.example.com/r")
    assert requested == ["go.example.com"]


async def test_redirect_loops_non_text_and_errors_are_refused() -> None:
    def loop(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://go.example.com/again"})

    def binary(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF")

    def missing(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, headers={"content-type": "text/html"}, text="no")

    for handler in (loop, binary, missing):
        with pytest.raises(PageReadError):
            await _reader(httpx.MockTransport(handler)).read("https://go.example.com/r")


async def test_long_pages_are_cut() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return _html("<p>" + "a" * 50_000 + "</p>")

    page = await _reader(httpx.MockTransport(handler), max_chars=500).read(
        "https://news.example.com/long"
    )
    assert len(page.text) == 500


async def test_links_on_the_page_are_returned_as_absolute_addresses() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return _html(
            '<a href="/jobs/view/1">Senior <b>AI</b> Engineer</a><a href="https://x.example/a">X</a>'
        )

    page = await _reader(httpx.MockTransport(handler)).read("https://news.example.com/jobs/")
    assert page.links == (
        ("Senior AI Engineer", "https://news.example.com/jobs/view/1"),
        ("X", "https://x.example/a"),
    )


async def test_an_unknown_charset_is_read_as_utf8() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=no-such-charset"},
            content="<html><body><p>Tuyển kỹ sư</p></body></html>".encode(),
        )

    page = await _reader(httpx.MockTransport(handler)).read("https://news.example.com/a")

    assert "Tuyển kỹ sư" in page.text


async def test_a_compressed_page_is_read_and_cannot_expand_past_the_limit() -> None:
    import gzip

    bomb = gzip.compress(b"<html><body>" + b"A" * 5_000_000 + b"</body></html>")
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/html", "content-encoding": "gzip"},
            stream=httpx.ByteStream(bomb),
        )

    reader = _reader(httpx.MockTransport(handler), max_bytes=50_000, max_chars=100_000)
    page = await reader.read("https://news.example.com/big")

    assert len(bomb) < 50_000
    assert 0 < len(page.text) <= 50_000
    assert seen[0].headers["accept-encoding"] == "gzip, deflate"


async def test_a_compression_that_cannot_be_bounded_is_refused() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/html", "content-encoding": "br"},
            stream=httpx.ByteStream(b"x"),
        )

    with pytest.raises(PageReadError):
        await _reader(httpx.MockTransport(handler)).read("https://news.example.com/br")
