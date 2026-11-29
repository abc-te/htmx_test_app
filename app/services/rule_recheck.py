"""入力ルールの全行の検査を、時間を置いて自動で行う。

参照先の変更で影響する行が多いルールと、前回の検査から時間がたったルールが対象。
複数プロセスで動いていても、1つのルールを同時に検査しない。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import delete, or_, select

from app.config import settings
from app.database import SessionLocal
from app.models.input_rule import InputRule
from app.models.input_rule_violation import InputRuleCheck, InputRuleViolation
from app.models.managed_table import ManagedTable
from app.services.data_editor_violations import utcnow
from app.services.input_rule_service import InputRuleService

logger = logging.getLogger(__name__)
POLL_SECONDS = 30
RESOLVED_RETENTION_DAYS = 90


def recheck_next(force_before=None) -> int | None:
    """検査が必要なルールを1つ検査し、そのIDを返す。なければNone。"""
    due = [InputRuleCheck.checked_at.is_(None), InputRuleCheck.marked_at >= InputRuleCheck.checked_at]
    if force_before is not None:
        due.append(InputRuleCheck.checked_at < force_before)
    elif settings.rule_recheck_hours > 0:
        due.append(InputRuleCheck.checked_at < utcnow() - timedelta(hours=settings.rule_recheck_hours))
    with SessionLocal() as db:
        rule = db.scalar(
            select(InputRule)
            .join(ManagedTable, ManagedTable.id == InputRule.table_id)
            .outerjoin(InputRuleCheck, InputRuleCheck.rule_id == InputRule.id)
            .where(InputRule.status == "active", ManagedTable.is_active.is_(True), or_(*due))
            .order_by(InputRuleCheck.checked_at.asc().nulls_first(), InputRule.id)
            .limit(1)
            .with_for_update(of=InputRule, skip_locked=True, key_share=True)
        )
        if rule is None:
            return None
        rule_id = rule.id
        service = InputRuleService(db)
        try:
            service.run_check(rule, "recheck")
        except HTTPException as exc:
            # 実テーブルがないなど。同じルールで止まり続けないよう、検査済みとして理由を残す。
            db.rollback()
            service.record_check_failure(rule_id, str(exc.detail))
        db.commit()
        return rule_id


def prune_resolved() -> None:
    with SessionLocal() as db:
        db.execute(
            delete(InputRuleViolation).where(
                InputRuleViolation.resolved_at < utcnow() - timedelta(days=RESOLVED_RETENTION_DAYS)
            )
        )
        db.commit()


class RuleRecheckRunner:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(POLL_SECONDS)
            try:
                while await run_in_threadpool(recheck_next) is not None:
                    # 続けて検査する場合も、他の処理へ譲る。
                    await asyncio.sleep(1)
                await run_in_threadpool(prune_resolved)
            except Exception:  # noqa: BLE001 - 一度の失敗で自動検査を止めない
                logger.exception("入力ルールの自動検査に失敗しました。")


rule_recheck_runner = RuleRecheckRunner()
