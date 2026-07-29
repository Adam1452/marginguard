from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from marginguard.config import settings

_client = httpx.AsyncClient()


@asynccontextmanager
async def _lifespan(app: FastAPI):
    yield
    await _client.aclose()


app = FastAPI(title="MarginGuard Proxy", lifespan=_lifespan)

# Headers that must never be forwarded as-is: hop-by-hop headers that only
# make sense for the original connection, plus our own metadata headers,
# which are for MarginGuard's use and are not part of the OpenAI API surface.
_DO_NOT_FORWARD_PREFIXES = ("x-marginguard-",)
_DO_NOT_FORWARD_HEADERS = {"host", "content-length", "connection", "keep-alive", "transfer-encoding"}


def _filter_headers(headers) -> dict[str, str]:
    return {
        key: value
        for key, value in headers.items()
        if key.lower() not in _DO_NOT_FORWARD_HEADERS
        and not key.lower().startswith(_DO_NOT_FORWARD_PREFIXES)
    }


@app.post("/v1/chat/completions")
async def chat_completions(request: Request) -> StreamingResponse:
    body = await request.body()
    headers = _filter_headers(request.headers)

    upstream_request = _client.build_request(
        "POST",
        f"{settings.openai_api_base}/v1/chat/completions",
        headers=headers,
        content=body,
    )
    upstream_response = await _client.send(upstream_request, stream=True)

    return StreamingResponse(
        upstream_response.aiter_raw(),
        status_code=upstream_response.status_code,
        headers=_filter_headers(upstream_response.headers),
        background=BackgroundTask(upstream_response.aclose),
    )
