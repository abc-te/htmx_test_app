import hashlib
import hmac
import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.config import settings
from app.models.change_proposal import ChangeProposal, MigrationApplication
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.user import User
from app.repositories.change_proposal_repository import (
    ChangeProposalRepository,
    ChangeProposalSnapshotRepository,
    MigrationApplicationRepository,
)
from app.repositories.metadata_repository import ManagedColumnRepository, ManagedTableRepository
from app.services.audit_service import AuditService, serialize_row
from app.services.column_metadata_service import COLUMN_FIELDS
from app.services.metadata_base import LOCK_ERROR, FieldSpec, MetadataPermissionMixin
from app.services.migration_builder import MigrationBuilder, Step, render_ddl, render_migration
from app.services.proposal_merge import ProposalMerge, diff_definitions, match_columns
from app.services.table_metadata_service import TABLE_FIELDS

AUDIT_COLUMNS = ["table_id", "title", "description", "status", "proposal_data", "applied_revision", "version"]
PROPOSAL_TRANSITIONS = {
    "draft": ("review",),
    "review": ("draft", "approved", "rejected"),
    "rejected": ("draft",),
    "approved": ("draft",),
    "applied": (),
}
FIELD_LABELS = {field.name: field.label for field in (*TABLE_FIELDS, *COLUMN_FIELDS)}
STALE_BASE = "比較元の後に、この変更案と重なる定義の変更がありました。「作成中」で今の定義を取り込んでから進めてください。"
NO_BASE = "比較元の定義が保存されていません。「作成中」に戻して、確認を依頼し直してください。"


class ChangeProposalService(MetadataPermissionMixin):
    def __init__(self, db: Session):
        self.db = db
        self.repo = ChangeProposalRepository(db)
        self.snapshots = ChangeProposalSnapshotRepository(db)
        self.application_repo = MigrationApplicationRepository(db)
        self.tables = ManagedTableRepository(db)
        self.columns = ManagedColumnRepository(db)
        self.audit = AuditService(db)

    def list_by_table(self, user: User, table_id: int) -> list[ChangeProposal]:
        self.ensure_can_view(user)
        return self.repo.list_by_table(table_id)

    def get_or_404(self, user: User, proposal_id: int) -> ChangeProposal | None:
        self.ensure_can_view(user)
        return self.repo.get_with_applications(proposal_id)

    def build_snapshot(self, table: ManagedTable, columns: list[ManagedColumn]) -> dict[str, Any]:
        return {
            "table": {field.name: clean_value(field, getattr(table, field.name)) for field in TABLE_FIELDS},
            "columns": [
                {"id": column.id}
                | {field.name: clean_value(field, getattr(column, field.name)) for field in COLUMN_FIELDS}
                for column in sorted(columns, key=lambda item: (item.sort_order is None, item.sort_order or 0, item.id))
            ],
        }

    def current_definition(self, table_id: int) -> dict[str, Any]:
        table = self.tables.get(table_id)
        if not table:
            return {"table": {field.name: None for field in TABLE_FIELDS}, "columns": []}
        return self.build_snapshot(table, self.columns.list_by_table(table_id, active="active"))

    def snapshot_json(self, table_id: int) -> str:
        return json.dumps(self.current_definition(table_id), ensure_ascii=False, indent=2)

    def base_fields(self, table_id: int) -> dict[str, str]:
        """フォームに付ける比較元。画面を開いた後に定義が変わっても、開いた時点と比べられるようにする。"""
        base = json.dumps(self.current_definition(table_id), ensure_ascii=False, separators=(",", ":"))
        return {"base_json": base, "base_token": base_token(table_id, base)}

    def stored_base(self, proposal: ChangeProposal) -> dict[str, Any] | None:
        row = self.snapshots.get(proposal.id, "base")
        # 項目が増えた場合も、今の定義と同じ形にそろえて比べる。
        return self._clean_proposal_data(row.data) if row else None

    def base_of(self, proposal: ChangeProposal) -> dict[str, Any]:
        """比較元。保存していなかった頃の変更案は、今の定義と比べる。"""
        return self.stored_base(proposal) or self.current_definition(proposal.table_id)

    def _base_from_form(self, table_id: int, form: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
        raw = form.get("base_json")
        if not raw:
            return self.current_definition(table_id), None
        if not hmac.compare_digest(base_token(table_id, str(raw)), str(form.get("base_token") or "")):
            return {}, "比較元の定義を確認できません。画面を開き直してください。"
        return json.loads(raw), None

    def create(self, user: User, table_id: int, form: dict[str, Any]):
        self.ensure_can_edit(user)
        table = self.tables.get(table_id)
        if not table:
            return None, {"_global": "対象テーブルが見つかりません。"}
        data, errors = self._normalize_form(table_id, form)
        base, base_error = self._base_from_form(table_id, form)
        if base_error:
            errors["_global"] = base_error
        if errors:
            return None, errors
        row = ChangeProposal(
            table_id=table_id,
            title=data["title"],
            description=data.get("description"),
            status="draft",
            proposal_data=data["proposal_data"],
            created_by=user.id,
            updated_by=user.id,
            version=1,
        )
        self.repo.add(row)
        self.snapshots.save(row.id, "base", base, user.id)
        self._record(user, row, "INSERT", None)
        self.db.commit()
        return row, {}

    def update(self, user: User, proposal_id: int, form: dict[str, Any]):
        self.ensure_can_edit(user)
        row = self.repo.get(proposal_id)
        if not row:
            return None, {"_global": "対象データが見つかりません。"}
        if int(form.get("version", 0) or 0) != row.version:
            return row, {"_global": LOCK_ERROR}
        if row.status != "draft":
            return row, {"_global": "変更内容を編集するには、状態を「作成中」へ戻してください。"}
        data, errors = self._normalize_form(row.table_id, form)
        base = None
        if self.stored_base(row) is None:
            base, base_error = self._base_from_form(row.table_id, form)
            if base_error:
                errors["_global"] = base_error
        if errors:
            return row, errors
        before = self._snapshot(row)
        row.title = data["title"]
        row.description = data.get("description")
        row.proposal_data = data["proposal_data"]
        row.updated_by = user.id
        row.version += 1
        if base is not None:
            self.db.flush()
            self.snapshots.save(row.id, "base", base, user.id)
        self._record(user, row, "UPDATE", before)
        self.db.commit()
        return row, {}

    def merge_state(self, proposal: ChangeProposal) -> ProposalMerge | None:
        """比較元の後の定義の変更との衝突。反映済みと、比較元のない変更案では調べない。"""
        base = self.stored_base(proposal)
        if base is None or proposal.status == "applied" or not self.tables.get(proposal.table_id):
            return None
        return ProposalMerge(
            base,
            self.current_definition(proposal.table_id),
            self._clean_proposal_data(proposal.proposal_data),
            FIELD_LABELS,
        )

    def rebase(self, user: User, proposal_id: int, version: str):
        """今の定義を取り込み、比較元を今の定義にする。"""
        self.ensure_can_edit(user)
        row = self.repo.get(proposal_id)
        if not row:
            return None, None
        if version != str(row.version):
            return row, LOCK_ERROR
        if row.status != "draft":
            return row, "今の定義を取り込むには、状態を「作成中」へ戻してください。"
        merge = self.merge_state(row)
        if merge is None or not merge.conflicts:
            return row, "取り込む変更はありません。画面を開き直してください。"
        if merge.error:
            return row, merge.error
        before = self._snapshot(row)
        row.proposal_data = merge.merged
        row.updated_by = user.id
        row.version += 1
        self.db.flush()
        self.snapshots.save(row.id, "base", merge.current, user.id)
        self._record(user, row, "UPDATE", before)
        self.db.commit()
        return row, None

    @staticmethod
    def _snapshot(row: ChangeProposal) -> dict[str, Any]:
        return serialize_row(row, AUDIT_COLUMNS)

    def _record(self, user: User, row: ChangeProposal, operation: str, before: dict | None) -> None:
        self.db.flush()
        self.audit.record("change_proposal", row.id, operation, before, self._snapshot(row), user.id)

    @staticmethod
    def allowed_statuses(status: str) -> tuple[str, ...]:
        return PROPOSAL_TRANSITIONS.get(status, ())

    def change_status(self, user: User, proposal_id: int, status: str, version: str):
        self.ensure_can_edit(user)
        row = self.repo.get(proposal_id)
        if not row:
            return None, None
        if status not in self.allowed_statuses(row.status):
            return row, "この状態へは変更できません。画面を開き直して確認してください。"
        if version != str(row.version):
            return row, LOCK_ERROR
        before = self._snapshot(row)
        if status in {"review", "approved"}:
            # 書き込む前に検査する。書き込んだ後にエラーを返すと、行ロックが残ってしまう。
            error = self._freeze_error(row, status)
            if error:
                return row, error
        now = datetime.now(timezone.utc)
        row.status = status
        row.updated_by = user.id
        row.version += 1
        if status == "approved":
            row.approved_at = now
            row.approved_by = user.id
        elif status == "rejected":
            row.rejected_at = now
            row.rejected_by = user.id
        elif status == "draft":
            row.rejected_at = None
            row.rejected_by = None
            row.approved_at = None
            row.approved_by = None
            self.db.flush()
            self.snapshots.delete(row.id, "approved")
        if status in {"review", "approved"}:
            # 先にversionを更新し、同時に承認された場合はここで競合にする。
            self.db.flush()
            self._freeze(user, row)
        self._record(user, row, "UPDATE", before)
        self.db.commit()
        return row, None

    def _freeze_error(self, row: ChangeProposal, status: str) -> str | None:
        if self.stored_base(row) is None:
            return NO_BASE if status == "approved" else None
        merge = self.merge_state(row)
        return STALE_BASE if merge is not None and merge.conflicts else None

    def _freeze(self, user: User, row: ChangeProposal) -> None:
        """確認を依頼した内容と、承認した内容が、後から変わらないようにする。"""
        if self.stored_base(row) is None:
            self.snapshots.save(row.id, "base", self.current_definition(row.table_id), user.id)
        if row.status == "approved":
            self.snapshots.save(row.id, "approved", self._content(row), user.id)

    def record_application(self, user: User, proposal_id: int, form: dict[str, Any]):
        self.ensure_can_edit(user)
        row = self.repo.get(proposal_id)
        if not row:
            return None, {"_global": "対象データが見つかりません。"}
        if row.status != "approved":
            return row, {"_global": "承認済みの変更案だけ適用履歴を記録できます。"}
        if str(form.get("version") or "") != str(row.version):
            return row, {"_global": LOCK_ERROR}
        before = self._snapshot(row)
        revision_id = str(form.get("revision_id") or "").strip()
        environment = str(form.get("environment") or "production").strip()
        notes = str(form.get("notes") or "").strip() or None
        if not revision_id:
            return row, {"revision_id": "必須項目です。"}
        application = MigrationApplication(
            proposal_id=row.id,
            revision_id=revision_id,
            environment=environment,
            notes=notes,
            applied_by=user.id,
        )
        self.application_repo.add(application)
        row.status = "applied"
        row.applied_revision = revision_id
        row.applied_by = user.id
        row.applied_at = datetime.now(timezone.utc)
        row.updated_by = user.id
        row.version += 1
        self._record(user, row, "UPDATE", before)
        self.db.commit()
        return row, {}

    def compare(self, proposal: ChangeProposal) -> dict[str, list[dict[str, Any]]]:
        return diff_definitions(self.base_of(proposal), self._clean_proposal_data(proposal.proposal_data))

    def migration_steps(self, proposal: ChangeProposal) -> list[Step]:
        if not self.tables.get(proposal.table_id):
            return []
        return MigrationBuilder(
            self.base_of(proposal)["table"],
            self._clean_proposal_data(proposal.proposal_data)["table"],
            self.compare(proposal),
        ).build()

    def ddl_preview(self, proposal: ChangeProposal) -> str:
        return render_ddl(self.migration_steps(proposal))

    def alembic_template(self, proposal: ChangeProposal) -> str:
        return render_migration(self.migration_steps(proposal), proposal.id, proposal.title)

    def _content(self, proposal: ChangeProposal) -> dict[str, Any]:
        return {
            "diff": self.compare(proposal),
            "ddl": self.ddl_preview(proposal),
            "migration": self.alembic_template(proposal),
        }

    def content(self, proposal: ChangeProposal) -> dict[str, Any]:
        """画面に表示する差分とSQL。承認後は、承認した時点の内容を返す。"""
        approved = self.snapshots.get(proposal.id, "approved")
        return approved.data if approved else self._content(proposal)

    def detail(self, proposal: ChangeProposal) -> dict[str, Any]:
        base = self.snapshots.get(proposal.id, "base")
        merge = self.merge_state(proposal)
        return {
            **self.content(proposal),
            "base_at": base.created_at if base else None,
            "frozen": self.snapshots.get(proposal.id, "approved") is not None,
            "merge": merge if merge is not None and merge.conflicts else None,
        }

    def proposal_json_for_template(self, proposal: ChangeProposal | None, table_id: int) -> str:
        if proposal:
            data = self._clean_proposal_data(proposal.proposal_data)
            # IDのない変更案も、編集中に列名を変えて同じ列と扱えるようにする。
            pairs, _, _ = match_columns(self.base_of(proposal)["columns"], data["columns"])
            for before, after in pairs:
                after["id"] = before["id"]
            return json.dumps(data, ensure_ascii=False, indent=2)
        return self.snapshot_json(table_id)

    def _normalize_form(self, table_id: int, form: dict[str, Any]):
        errors: dict[str, str] = {}
        title = str(form.get("title") or "").strip()
        description = str(form.get("description") or "").strip() or None
        raw_json = str(form.get("proposal_json") or "").strip()
        if not title:
            errors["title"] = "必須項目です。"
        try:
            proposal_data = json.loads(raw_json)
        except json.JSONDecodeError:
            errors["proposal_json"] = "JSONとして読み込めません。"
            proposal_data = {}
        cleaned = self._clean_proposal_data(proposal_data)
        if not cleaned["table"].get("schema_name"):
            errors["proposal_json"] = "table.schema_name は必須です。"
        if not cleaned["table"].get("physical_table_name"):
            errors["proposal_json"] = "table.physical_table_name は必須です。"
        if "proposal_json" not in errors:
            column_error = self._column_error(table_id, proposal_data, cleaned["columns"])
            if column_error:
                errors["proposal_json"] = column_error
        return {
            "title": title,
            "description": description,
            "proposal_data": cleaned,
        }, errors

    def _column_error(self, table_id: int, raw: dict[str, Any], columns: list[dict[str, Any]]) -> str | None:
        raw_columns = raw.get("columns") if isinstance(raw.get("columns"), list) else []
        if len(raw_columns) != len(columns):
            # 黙って除くと、今ある列の削除案になってしまう。
            return "DBの列名が空欄の列があります。"
        names = [column["physical_column_name"] for column in columns]
        repeated = sorted({name for name in names if names.count(name) > 1})
        if repeated:
            return "DBの列名が重複しています: " + ", ".join(repeated)
        ids = [column["id"] for column in columns if column["id"] is not None]
        known = {column.id for column in self.columns.list_by_table(table_id, active="all")}
        if len(ids) != len(set(ids)) or set(ids) - known:
            return "列の情報が正しくありません。画面を開き直してください。"
        return None

    def _clean_proposal_data(self, data: dict[str, Any]) -> dict[str, Any]:
        table = data.get("table") if isinstance(data, dict) else None
        columns = data.get("columns") if isinstance(data, dict) else None
        table = table if isinstance(table, dict) else {}
        columns = columns if isinstance(columns, list) else []
        cleaned = [
            {"id": clean_integer(column.get("id"))}
            | {field.name: clean_value(field, column.get(field.name)) for field in COLUMN_FIELDS}
            for column in columns
            if isinstance(column, dict)
        ]
        return {
            "table": {field.name: clean_value(field, table.get(field.name)) for field in TABLE_FIELDS},
            "columns": [column for column in cleaned if column["physical_column_name"]],
        }


def base_token(table_id: int, base: str) -> str:
    """比較元がブラウザで書き換えられていないことを確かめる。"""
    source = f"change-proposal-base:{table_id}:{base}"
    return hmac.new(settings.secret_key.encode(), source.encode(), hashlib.sha256).hexdigest()


def clean_integer(value: Any) -> int | None:
    try:
        return None if value in (None, "") or isinstance(value, bool) else int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def clean_value(field: FieldSpec, value: Any) -> Any:
    """フォームと保存済みの値の表し方をそろえる。SQLに使う数値は、ここで整数に限る。"""
    if field.type == "checkbox":
        # 省略された場合の既定値。空欄の可否と管理対象は、はいとして扱う。
        return field.name in {"is_nullable", "is_active"} if value is None else bool(value)
    if field.type == "number":
        number = clean_integer(value)
        return number if number is None or field.name == "sort_order" or number >= 0 else None
    if value is None:
        return "physical" if field.name == "column_kind" else None
    text = str(value).replace("\r\n", "\n").replace("\r", "\n").strip()
    if field.name == "column_kind":
        return text if text in {"physical", "calculated"} else "physical"
    return text or None
