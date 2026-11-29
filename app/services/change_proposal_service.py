import json
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.models.change_proposal import ChangeProposal, MigrationApplication
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.user import User
from app.repositories.change_proposal_repository import (
    ChangeProposalRepository,
    MigrationApplicationRepository,
)
from app.repositories.metadata_repository import ManagedColumnRepository, ManagedTableRepository
from app.services.audit_service import AuditService, serialize_row
from app.services.column_metadata_service import COLUMN_FIELDS
from app.services.metadata_base import LOCK_ERROR, MetadataPermissionMixin
from app.services.table_metadata_service import TABLE_FIELDS

AUDIT_COLUMNS = ["table_id", "title", "description", "status", "proposal_data", "applied_revision", "version"]
PROPOSAL_TRANSITIONS = {
    "draft": ("review",),
    "review": ("draft", "approved", "rejected"),
    "rejected": ("draft",),
    "approved": (),
    "applied": (),
}


class ChangeProposalService(MetadataPermissionMixin):
    def __init__(self, db: Session):
        self.db = db
        self.repo = ChangeProposalRepository(db)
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
            "table": {field.name: getattr(table, field.name) for field in TABLE_FIELDS},
            "columns": [
                {field.name: getattr(column, field.name) for field in COLUMN_FIELDS}
                for column in sorted(columns, key=lambda item: (item.sort_order is None, item.sort_order or 0, item.id))
            ],
        }

    def snapshot_json(self, table_id: int) -> str:
        table = self.tables.get(table_id)
        if not table:
            return "{}"
        columns = self.columns.list_by_table(table_id, active="active")
        return json.dumps(self.build_snapshot(table, columns), ensure_ascii=False, indent=2)

    def create(self, user: User, table_id: int, form: dict[str, Any]):
        self.ensure_can_edit(user)
        table = self.tables.get(table_id)
        if not table:
            return None, {"_global": "対象テーブルが見つかりません。"}
        data, errors = self._normalize_form(form)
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
        data, errors = self._normalize_form(form)
        if errors:
            return row, errors
        before = self._snapshot(row)
        row.title = data["title"]
        row.description = data.get("description")
        row.proposal_data = data["proposal_data"]
        row.updated_by = user.id
        row.version += 1
        self._record(user, row, "UPDATE", before)
        self.db.commit()
        return row, {}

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
        self._record(user, row, "UPDATE", before)
        self.db.commit()
        return row, None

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
        current_table = self.tables.get(proposal.table_id)
        current_columns = self.columns.list_by_table(proposal.table_id, active="active")
        current = self.build_snapshot(current_table, current_columns) if current_table else {"table": {}, "columns": []}
        proposed = self._clean_proposal_data(proposal.proposal_data)
        return {
            "table_changes": self._diff_dict(current["table"], proposed["table"]),
            "added_columns": self._added_columns(current["columns"], proposed["columns"]),
            "removed_columns": self._removed_columns(current["columns"], proposed["columns"]),
            "changed_columns": self._changed_columns(current["columns"], proposed["columns"]),
        }

    def ddl_preview(self, proposal: ChangeProposal) -> str:
        current_table = self.tables.get(proposal.table_id)
        if not current_table:
            return "-- 対象テーブルが見つかりません。"
        diff = self.compare(proposal)
        proposed_table = self._clean_proposal_data(proposal.proposal_data)["table"]
        schema = proposed_table.get("schema_name") or current_table.schema_name
        table_name = proposed_table.get("physical_table_name") or current_table.physical_table_name
        qualified = f"{quote_identifier(schema)}.{quote_identifier(table_name)}"
        lines = [
            "-- DDL preview generated from metadata change proposal.",
            "-- Review manually before applying to an actual database.",
        ]
        for change in diff["table_changes"]:
            if change["field"] == "physical_table_name":
                lines.append(
                    f"ALTER TABLE {quote_identifier(current_table.schema_name)}.{quote_identifier(current_table.physical_table_name)} "
                    f"RENAME TO {quote_identifier(change['after'])};"
                )
            elif change["field"] == "schema_name":
                lines.append(f"-- Schema change requires manual review: {change['before']} -> {change['after']}")
            else:
                lines.append(f"-- Metadata-only table change: {change['field']} = {sql_literal(change['after'])}")
        for column in diff["added_columns"]:
            lines.append(f"ALTER TABLE {qualified} ADD COLUMN {column_definition(column)};")
        for column in diff["removed_columns"]:
            lines.append(
                f"-- Destructive change, review required: ALTER TABLE {qualified} DROP COLUMN "
                f"{quote_identifier(column['physical_column_name'])};"
            )
        for item in diff["changed_columns"]:
            before = item["before"]
            after = item["after"]
            column_name = quote_identifier(after["physical_column_name"])
            for change in item["changes"]:
                field = change["field"]
                if field == "physical_column_name":
                    lines.append(f"ALTER TABLE {qualified} RENAME COLUMN {quote_identifier(change['before'])} TO {column_name};")
                elif field in {"data_type", "data_length", "numeric_precision", "numeric_scale"}:
                    lines.append(f"ALTER TABLE {qualified} ALTER COLUMN {column_name} TYPE {sql_type(after)};")
                    break
                elif field == "is_nullable":
                    action = "DROP NOT NULL" if change["after"] else "SET NOT NULL"
                    lines.append(f"ALTER TABLE {qualified} ALTER COLUMN {column_name} {action};")
                elif field == "default_value":
                    if change["after"] in (None, ""):
                        lines.append(f"ALTER TABLE {qualified} ALTER COLUMN {column_name} DROP DEFAULT;")
                    else:
                        lines.append(f"ALTER TABLE {qualified} ALTER COLUMN {column_name} SET DEFAULT {change['after']};")
                else:
                    lines.append(
                        f"-- Metadata-only column change: {before['physical_column_name']}.{field} "
                        f"{change['before']} -> {change['after']}"
                    )
        return "\n".join(lines) + "\n"

    def alembic_template(self, proposal: ChangeProposal) -> str:
        slug = re.sub(r"[^a-z0-9_]+", "_", proposal.title.lower()).strip("_") or "metadata_change"
        ddl = self.ddl_preview(proposal).rstrip().replace("'''", "\\'\\'\\'")
        return f'''"""apply {proposal.title}

Revision ID: <fill_revision_id>
Revises: <fill_down_revision>
Create Date: <fill_create_date>
"""

from alembic import op


revision = "<fill_revision_id>"
down_revision = "<fill_down_revision>"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Generated from change proposal {proposal.id}: {proposal.title}
    # Review all statements before use.
    ddl = """
{ddl}
"""
    for statement in [item.strip() for item in ddl.split(";") if item.strip() and not item.strip().startswith("--")]:
        op.execute(statement)


def downgrade() -> None:
    # Downgrade must be written manually.
    pass
'''

    def proposal_json_for_template(self, proposal: ChangeProposal | None, table_id: int) -> str:
        if proposal:
            return json.dumps(proposal.proposal_data, ensure_ascii=False, indent=2)
        return self.snapshot_json(table_id)

    def _normalize_form(self, form: dict[str, Any]):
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
        return {
            "title": title,
            "description": description,
            "proposal_data": cleaned,
        }, errors

    def _clean_proposal_data(self, data: dict[str, Any]) -> dict[str, Any]:
        table = data.get("table") if isinstance(data, dict) else {}
        columns = data.get("columns") if isinstance(data, dict) else []
        return {
            "table": {field.name: (table or {}).get(field.name) for field in TABLE_FIELDS},
            "columns": [
                {field.name: column.get(field.name) for field in COLUMN_FIELDS}
                for column in columns
                if isinstance(column, dict) and column.get("physical_column_name")
            ],
        }

    def _diff_dict(self, before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
        changes = []
        for key in before.keys() | after.keys():
            if before.get(key) != after.get(key):
                changes.append({"field": key, "before": before.get(key), "after": after.get(key)})
        return sorted(changes, key=lambda item: item["field"])

    def _columns_by_name(self, columns: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        return {column["physical_column_name"]: column for column in columns if column.get("physical_column_name")}

    def _added_columns(self, before: list[dict[str, Any]], after: list[dict[str, Any]]) -> list[dict[str, Any]]:
        before_names = set(self._columns_by_name(before))
        return [column for column in after if column["physical_column_name"] not in before_names]

    def _removed_columns(self, before: list[dict[str, Any]], after: list[dict[str, Any]]) -> list[dict[str, Any]]:
        after_names = set(self._columns_by_name(after))
        return [column for column in before if column["physical_column_name"] not in after_names]

    def _changed_columns(self, before: list[dict[str, Any]], after: list[dict[str, Any]]) -> list[dict[str, Any]]:
        before_by_name = self._columns_by_name(before)
        after_by_name = self._columns_by_name(after)
        changed = []
        for name in sorted(before_by_name.keys() & after_by_name.keys()):
            changes = self._diff_dict(before_by_name[name], after_by_name[name])
            if changes:
                changed.append({"name": name, "before": before_by_name[name], "after": after_by_name[name], "changes": changes})
        return changed


def quote_identifier(value: Any) -> str:
    return '"' + str(value).replace('"', '""') + '"'


def sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    return "'" + str(value).replace("'", "''") + "'"


def sql_type(column: dict[str, Any]) -> str:
    base = str(column.get("data_type") or "text")
    if column.get("data_length"):
        return f"{base}({column['data_length']})"
    if column.get("numeric_precision") and column.get("numeric_scale") is not None:
        return f"{base}({column['numeric_precision']}, {column['numeric_scale']})"
    if column.get("numeric_precision"):
        return f"{base}({column['numeric_precision']})"
    return base


def column_definition(column: dict[str, Any]) -> str:
    parts = [quote_identifier(column["physical_column_name"]), sql_type(column)]
    if not column.get("is_nullable", True):
        parts.append("NOT NULL")
    if column.get("default_value") not in (None, ""):
        parts.append(f"DEFAULT {column['default_value']}")
    return " ".join(parts)
