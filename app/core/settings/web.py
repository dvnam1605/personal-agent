"""Web settings: search (Tavily) and reading pages that a message links to."""

from pydantic import BaseModel, Field


class WebSearchSettings(BaseModel):
    """External web search: asked for in words, or a fallback when the documents miss.

    Without ``api_key`` the feature reports itself unavailable instead of failing.
    ``fallback_on_miss`` sends a question the internal knowledge base had nothing for
    to the web as well (see ``app.services.web.intent.allows_web_fallback``).
    """

    api_key: str | None = Field(default=None, repr=False, description="Tavily API key")
    base_url: str = Field(default="https://api.tavily.com", description="Tavily API base URL")
    max_results: int = Field(default=5, ge=1, le=10, description="Results read per question")
    search_depth: str = Field(default="basic", description="Tavily search depth: basic | advanced")
    timeout_seconds: float = Field(default=12.0, gt=0.0, description="Provider request timeout")
    fallback_on_miss: bool = Field(
        default=True, description="Search the web when internal documents have no answer"
    )


class WebPageSettings(BaseModel):
    """Opening pages linked from a message when the user asks for that message's details.

    The server fetches the page itself, so only public http(s) pages are read (see
    ``app.integrations.web_page``). Turn ``enabled`` off to answer from the message alone.
    """

    enabled: bool = Field(default=True, description="Open links found in a message")
    max_pages: int = Field(default=3, ge=1, le=6, description="Links opened per request")
    max_followed_pages: int = Field(
        default=3, ge=0, le=6, description="Detail pages opened from the pages read (0 = none)"
    )
    timeout_seconds: float = Field(default=8.0, gt=0.0, description="Time allowed per page")
    max_redirects: int = Field(default=5, ge=0, le=10, description="Redirect hops followed")
    max_bytes: int = Field(default=1_500_000, ge=10_000, description="Bytes read per page")
    max_chars: int = Field(default=12_000, ge=500, description="Text kept per page")
