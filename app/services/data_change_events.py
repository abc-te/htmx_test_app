"""実データの更新を、開いている画面へ知らせる。

PostgreSQLではLISTEN/NOTIFYを使うため、アプリを複数プロセスで動かしても届く。
通知は更新と同じトランザクションで登録し、コミットされたときだけ送られる。
待ち受けはプロセスごとに1接続で、画面ごとにスレッドやDB接続を占有しない。
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)
CHANNEL = "data_change"
MAX_RECONNECT_DELAY = 30


class Subscription:
    def __init__(self, table_ids: Iterable[int]):
        self.table_ids = set(table_ids)
        self._pending: dict[tuple[int, int] | None, dict[str, Any]] = {}
        self._ready = asyncio.Event()

    def put(self, key: tuple[int, int] | None, payload: dict[str, Any]) -> None:
        # 同じ内容はまとめる。遅い画面があっても、たまる量はテーブルと利用者の数で頭打ちになる。
        self._pending[key] = payload
        self._ready.set()

    async def get(self, timeout: float) -> list[dict[str, Any]]:
        try:
            await asyncio.wait_for(self._ready.wait(), timeout)
        except TimeoutError:
            return []
        events = list(self._pending.values())
        self._pending.clear()
        self._ready.clear()
        return events


class DataChangeHub:
    def __init__(self) -> None:
        self._subscriptions: set[Subscription] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._listener: asyncio.Task | None = None

    @property
    def subscriber_count(self) -> int:
        return len(self._subscriptions)

    async def start(self, database_url: str) -> None:
        self._loop = asyncio.get_running_loop()
        url = make_url(database_url)
        if url.get_backend_name() == "postgresql":
            conninfo = url.set(drivername="postgresql").render_as_string(hide_password=False)
            self._listener = asyncio.create_task(self._listen(conninfo))

    async def stop(self) -> None:
        if self._listener is not None:
            self._listener.cancel()
            await asyncio.gather(self._listener, return_exceptions=True)
        self._listener = self._loop = None

    @contextmanager
    def subscribe(self, table_ids: Iterable[int]) -> Iterator[Subscription]:
        subscription = Subscription(table_ids)
        self._subscriptions.add(subscription)
        try:
            yield subscription
        finally:
            self._subscriptions.discard(subscription)

    def publish(self, db: Session, table_id: int, changed_by: int) -> None:
        """コミット前に呼ぶ。ロールバックされた更新は通知しない。"""
        payload = json.dumps({"table_id": table_id, "changed_by": changed_by})
        if db.get_bind().dialect.name == "postgresql":
            db.execute(text("SELECT pg_notify(:channel, :payload)"), {"channel": CHANNEL, "payload": payload})
            return
        # SQLite（テスト用）は同じプロセス内だけに知らせる。
        transaction = db.get_transaction()

        def deliver(session: Session) -> None:
            if session.get_transaction() is transaction and self._loop is not None:
                self._loop.call_soon_threadsafe(self.receive, payload)

        event.listen(db, "after_commit", deliver, once=True)

    def receive(self, payload: str) -> None:
        try:
            data = json.loads(payload)
            table_id, changed_by = int(data["table_id"]), int(data["changed_by"])
        except (ValueError, KeyError, TypeError):
            logger.warning("更新通知を解釈できません。")
            return
        for subscription in self._subscriptions:
            if table_id in subscription.table_ids:
                subscription.put((table_id, changed_by), {"table_id": table_id, "changed_by": changed_by})

    def resync(self) -> None:
        """取りこぼした可能性があるとき、すべての画面に再取得を促す。"""
        for subscription in self._subscriptions:
            subscription.put(None, {"resync": True})

    async def _listen(self, conninfo: str) -> None:
        import psycopg

        delay, connected_before = 1, False
        while True:
            try:
                # 切断に気付けるよう、keepaliveを有効にする。
                async with await psycopg.AsyncConnection.connect(
                    conninfo, autocommit=True, connect_timeout=10,
                    keepalives=1, keepalives_idle=30, keepalives_interval=10, keepalives_count=3,
                ) as connection:
                    await connection.execute(f"LISTEN {CHANNEL}")
                    if connected_before:
                        self.resync()
                    delay, connected_before = 1, True
                    async for notification in connection.notifies():
                        self.receive(notification.payload)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 待ち受けは、どのような切断でも再接続する
                logger.warning("更新通知の待ち受けが切れました。%s秒後に再接続します。", delay, exc_info=True)
            await asyncio.sleep(delay)
            delay = min(delay * 2, MAX_RECONNECT_DELAY)


data_change_events = DataChangeHub()
