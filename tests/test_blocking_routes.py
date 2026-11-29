import asyncio
import inspect

from fastapi.routing import APIRoute

from app.main import app
from app.request_limit import RequestLimitMiddleware

# DBの処理をrun_in_threadpoolで行う、接続を保つためのルート。
ASYNC_ENDPOINTS = {"data_events"}
# リクエストの読み取りだけを行う依存関係。
ASYNC_DEPENDENCIES = {"require_csrf", "form_values", "permission_form", "trend_form", "period_form"}


def walk(routes):
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        elif hasattr(route, "original_router"):
            yield from walk(route.original_router.routes)


def api_routes():
    return list(walk(app.routes))


def dependency_calls(dependant):
    for item in dependant.dependencies:
        yield item.call
        yield from dependency_calls(item)


def is_async(call):
    return inspect.iscoroutinefunction(call) or inspect.isasyncgenfunction(call)


def test_routes_do_not_block_the_event_loop():
    """async defのルートでDBのロックを待つと、ロックを持つ側も進めず、アプリ全体が止まる。"""
    routes = api_routes()
    assert len(routes) > 40
    assert {route.endpoint.__name__ for route in routes if is_async(route.endpoint)} == ASYNC_ENDPOINTS
    calls = {call.__name__ for route in routes for call in dependency_calls(route.dependant) if is_async(call)}
    assert calls <= ASYNC_DEPENDENCIES


def test_exception_handlers_do_not_block_the_event_loop():
    assert [
        handler.__name__
        for handler in app.exception_handlers.values()
        if is_async(handler) and handler.__module__.startswith("app.")
    ] == []


def test_requests_over_the_limit_wait_but_event_streams_do_not():
    async def run():
        release = asyncio.Event()
        started = []

        async def inner(scope, receive, send):
            started.append(scope["path"])
            await release.wait()
            if scope["path"] == "/error":
                raise ValueError

        middleware = RequestLimitMiddleware(inner, limit=2)
        paths = ["/error", "/a", "/b", "/api/data-editor/events", "/static/x.js"]
        tasks = [
            asyncio.create_task(middleware({"type": "http", "path": path}, None, None)) for path in paths
        ]
        await asyncio.sleep(0.01)
        waiting = list(started)
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        return waiting, started

    waiting, started = asyncio.run(run())
    assert waiting == ["/error", "/a", "/api/data-editor/events", "/static/x.js"]
    assert started[-1] == "/b"
