import httpx
import pytest

from tools import web_search as ws

REAL_ASYNC_CLIENT = httpx.AsyncClient


def fake_exa(monkeypatch, handler):
    """Route web_search's outgoing Exa request to handler."""
    monkeypatch.setenv("EXA_API_KEY", "exa-test")
    monkeypatch.setattr(
        ws.httpx,
        "AsyncClient",
        lambda **kw: REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kw),
    )


async def test_results_have_no_error_field(monkeypatch):
    fake_exa(monkeypatch, lambda req: httpx.Response(200, json={"results": [
        {"title": "A", "url": "https://a.com", "summary": "s", "publishedDate": "2026-12-01"},
    ]}))

    out = await ws.web_search("q")

    assert out == {
        "results": [{"title": "A", "url": "https://a.com", "summary": "s", "published_date": "2026-12-01"}],
        "query": "q",
        "total_results": 1,
    }


async def test_no_hits_is_empty_without_error(monkeypatch):
    fake_exa(monkeypatch, lambda req: httpx.Response(200, json={"results": []}))

    assert await ws.web_search("q") == {"results": [], "query": "q", "total_results": 0}


@pytest.mark.parametrize(("status", "error"), [(429, "Exa HTTP 429"), (401, "Exa HTTP 401"), (500, "Exa HTTP 500")])
async def test_exa_http_error_is_reported(monkeypatch, status, error):
    fake_exa(monkeypatch, lambda req: httpx.Response(status, text="nope"))

    out = await ws.web_search("q")

    assert out == {"results": [], "query": "q", "total_results": 0, "error": error}


async def test_network_error_is_reported(monkeypatch):
    def boom(req):
        raise httpx.ConnectError("refused")

    fake_exa(monkeypatch, boom)

    out = await ws.web_search("q")

    assert out["results"] == [] and out["error"] == "ConnectError"


async def test_missing_exa_key_is_reported(monkeypatch):
    monkeypatch.delenv("EXA_API_KEY", raising=False)

    out = await ws.web_search("q")

    assert out["results"] == [] and out["error"] == "EXA_API_KEY is not set"
