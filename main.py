import hmac
import os
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Optional

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import TransportSecuritySettings
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from tools.calculate import calculate as _calculate
from tools.export_report import export_report as _export_report
from tools.fetch_url import fetch_url as _fetch_url
from tools.web_search import web_search as _web_search

MCP_API_KEY = os.getenv("MCP_API_KEY")

_RATE_LIMIT_STORE: dict[str, deque] = defaultdict(deque)
_WINDOW_SECONDS = 3600
# Callers without a valid X-API-Key: limited per IP.
_MAX_REQUESTS = int(os.getenv("RATE_LIMIT_MAX", "10"))
# Callers with the valid key (e.g. the web-research-hub backend, whose calls
# for every demo visitor come from one IP): one shared, much higher ceiling.
_API_KEY_MAX_REQUESTS = int(os.getenv("API_KEY_RATE_LIMIT_MAX", "1000"))
_API_KEY_BUCKET = "api-key"


def _has_valid_key(api_key: Optional[str]) -> bool:
    return bool(api_key and MCP_API_KEY) and hmac.compare_digest(api_key, MCP_API_KEY)


def _over_limit(bucket: str, limit: int) -> bool:
    """Sliding one-hour window; records the request if it is allowed."""
    now = time.monotonic()
    timestamps = _RATE_LIMIT_STORE[bucket]
    while timestamps and timestamps[0] < now - _WINDOW_SECONDS:
        timestamps.popleft()
    print(f"[rate-limit] {bucket}, request count: {len(timestamps)}", flush=True)
    if len(timestamps) >= limit:
        print(
            f"[rate-limit] 429 for {bucket}, request count: {len(timestamps)} "
            f"(limit {limit}/hour)",
            flush=True,
        )
        return True
    timestamps.append(now)
    return False


class MCPGatewayMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if request.method == "POST" and request.url.path == "/mcp":
            forwarded_for = request.headers.get("X-Forwarded-For")
            ip = (
                forwarded_for.split(",")[0].strip()
                if forwarded_for
                else (request.client.host if request.client else None) or "unknown"
            )
            api_key = request.headers.get("X-API-Key")
            authenticated = _has_valid_key(api_key)

            if authenticated:
                bucket, limit = _API_KEY_BUCKET, _API_KEY_MAX_REQUESTS
            else:
                bucket, limit = f"IP: {ip}", _MAX_REQUESTS

            if _over_limit(bucket, limit):
                return JSONResponse(
                    status_code=429,
                    content={
                        "error": "Rate limit exceeded.",
                        "message": (
                            "This is a portfolio demonstration server "
                            f"limited to {limit} requests per hour. Clone the repo and "
                            "deploy your own instance: "
                            "github.com/Paul-Orlando/web-research-hub-mcp-server"
                        ),
                    },
                )

            if not authenticated:
                if not api_key:
                    reason = "missing X-API-Key"
                elif not MCP_API_KEY:
                    reason = "MCP_API_KEY is not set on the server"
                else:
                    reason = "key mismatch"
                print(f"[auth] 401 for IP: {ip}, auth failed: {reason}", flush=True)
                return JSONResponse(
                    status_code=401,
                    content={
                        "error": "Unauthorized.",
                        "message": (
                            "This is a portfolio demonstration server. "
                            "To use these tools, clone the repo and deploy your "
                            "own instance with your own API keys: "
                            "github.com/Paul-Orlando/web-research-hub-mcp-server"
                        ),
                    },
                )

        return await call_next(request)


mcp = FastMCP(
    "web-research-hub",
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


@mcp.tool(
    description=(
        "Searches the live web using Exa AI and returns up to num_results results "
        "with title, URL, summary, and publication date. Use when the query requires "
        "current web sources. Returns empty results array on failure, never throws."
    )
)
async def web_search(
    query: str,
    num_results: int = 4,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> dict:
    return await _web_search(query, num_results, start_date, end_date)


@mcp.tool(
    description=(
        "Fetches a URL and returns clean extracted text using httpx and BeautifulSoup. "
        "Use when you need the readable content of a specific web page. "
        "Returns success: false on failure, never throws."
    )
)
async def fetch_url(url: str, max_length: int = 5000) -> dict:
    return await _fetch_url(url, max_length)


@mcp.tool(
    description=(
        "Evaluates a safe arithmetic expression using Python's ast module. "
        "Supports +, -, *, /, **, %, //. Use for numeric calculations. "
        "Returns result: null and an error field on failure, never throws."
    )
)
def calculate(expression: str, description: Optional[str] = None) -> dict:
    return _calculate(expression, description)


@mcp.tool(
    description=(
        "Exports a markdown string to PDF, DOCX, or MD format and returns it as "
        "base64-encoded content_base64. Markdown citation links are rendered as "
        "text (domain.com). Returns success: false on failure, never throws."
    )
)
def export_report(content: str, format: str, title: Optional[str] = None) -> dict:
    return _export_report(content, format, title)


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="web-research-hub MCP Server", lifespan=lifespan)

_CORS_REGEX = os.getenv("CORS_ORIGIN_REGEX", r"https://.*\.vercel\.app")

app.add_middleware(MCPGatewayMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=_CORS_REGEX,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/health")
async def health():
    return {"status": "ok", "tools": ["web_search", "fetch_url", "calculate", "export_report"]}


app.mount("/", mcp.streamable_http_app())
