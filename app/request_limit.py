import asyncio

# 開いたままの接続。DB接続を持たずに待つため、数えない。
UNLIMITED_PATHS = ("/static/", "/api/data-editor/events")


class RequestLimitMiddleware:
    """同時に処理するリクエストを、DB接続の数までに抑える。

    認証でDB接続を得たリクエストがスレッドの空きを待ち、スレッドを使うリクエストがDB接続の空きを待つと、
    互いに待ち続ける。超えた分は、DB接続もスレッドも使わずに順番を待つ。
    """

    def __init__(self, app, limit: int):
        self.app = app
        self.semaphore = asyncio.Semaphore(max(1, limit))

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].startswith(UNLIMITED_PATHS):
            await self.app(scope, receive, send)
            return
        async with self.semaphore:
            await self.app(scope, receive, send)
