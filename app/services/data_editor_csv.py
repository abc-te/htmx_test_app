import csv
import io
from typing import Any

from fastapi import HTTPException
from sqlalchemy import String, Text, cast, func, or_, select
from sqlalchemy.exc import IntegrityError

from app.models.user import User
from app.services.data_editor_constants import SYSTEM_WRITE_COLUMNS
from app.services.data_permission_service import DataPermissionService
from app.services.data_change_events import data_change_events


class DataEditorCsvMixin:
    def export_csv(
        self, table_id: int, user: User, keyword: str | None = None,
        filters: str | None = None,
    ) -> str:
        managed, table, columns, pk_names = self.describe(table_id)
        permission = DataPermissionService(self.db).get(user, table_id)
        visible_names = DataPermissionService.visible_names(
            user, permission, [column.physical_column_name for column in columns]
        )
        columns = [column for column in columns if column.physical_column_name in visible_names]
        physical_columns = [column for column in columns if column.column_kind != "calculated"]
        physical_names = [column.physical_column_name for column in physical_columns]
        select_names = self._select_names(table, physical_names + pk_names)
        conditions = []
        keyword = (keyword or "").strip()
        if keyword:
            searchable = [
                cast(table.c[name], String).ilike(f"%{keyword}%")
                for name in physical_names
                if isinstance(table.c[name].type, (String, Text))
            ]
            if searchable:
                conditions.append(or_(*searchable))
        filter_conditions, _ = self._column_filter_conditions(table, visible_names, filters)
        conditions.extend(filter_conditions)
        stmt = select(*(table.c[name] for name in select_names)).order_by(
            *(table.c[name] for name in pk_names)
        )
        if conditions:
            stmt = stmt.where(*conditions)
        raw_rows = [dict(row._mapping) for row in self.db.execute(stmt)]
        rows, _, _ = self._calculate_rows(managed, raw_rows, columns, user)
        headers = [column.physical_column_name for column in columns]
        if "version" not in headers:
            headers.append("version")
            rows = [
                row | {"version": self._row_version(managed, table, raw)}
                for row, raw in zip(rows, raw_rows, strict=True)
            ]
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({name: row.get(name) for name in headers})
        return "\ufeff" + output.getvalue()

    def import_csv(
        self,
        table_id: int,
        content: bytes,
        user: User,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        managed, table, columns, pk_names = self.describe(table_id)
        permission = DataPermissionService(self.db).get(user, table_id)
        if not DataPermissionService.can_edit(user, permission):
            raise HTTPException(status_code=403, detail="このテーブルを編集する権限がありません。")
        all_names = [column.physical_column_name for column in columns]
        visible_names = DataPermissionService.visible_names(user, permission, all_names)
        editable_permission_names = DataPermissionService.editable_names(user, permission, all_names)
        columns = [column for column in columns if column.physical_column_name in visible_names]
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise HTTPException(status_code=400, detail="CSVはUTF-8で保存してください。") from exc
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            raise HTTPException(status_code=400, detail="CSVヘッダーがありません。")
        physical_metadata = {
            column.physical_column_name: column
            for column in columns
            if column.column_kind != "calculated"
        }
        calculated_names = {
            column.physical_column_name for column in columns if column.column_kind == "calculated"
        }
        allowed_headers = set(physical_metadata) | calculated_names | set(pk_names) | {"version"}
        unknown_headers = set(reader.fieldnames) - allowed_headers
        if unknown_headers:
            raise HTTPException(
                status_code=400,
                detail="未定義の列が含まれます: " + ", ".join(sorted(unknown_headers)),
            )
        editable_names = {
            name
            for name in physical_metadata
            if name not in SYSTEM_WRITE_COLUMNS and name not in pk_names
        } & editable_permission_names
        actions = []
        errors = []
        seen_keys: dict[tuple, int] = {}
        for line, raw in enumerate(reader, start=2):
            if line > 5001:
                errors.append({"line": line, "message": "一度に取り込めるのは5000行までです。"})
                break
            if not any(value not in (None, "") for value in raw.values()):
                continue
            key_values = {name: raw.get(name) for name in pk_names}
            has_any_key = any(value not in (None, "") for value in key_values.values())
            has_all_keys = all(value not in (None, "") for value in key_values.values())
            if has_any_key and not has_all_keys:
                errors.append({"line": line, "message": "主キーをすべて指定してください。"})
                continue
            try:
                key = (
                    {name: self._coerce(table.c[name], key_values[name]) for name in pk_names}
                    if has_all_keys
                    else None
                )
                values = self._write_values(
                    table,
                    columns,
                    {name: raw.get(name) for name in editable_names if name in reader.fieldnames},
                    editable_permission_names,
                )
                if key is None:
                    missing = [
                        name
                        for name in editable_names
                        if not table.c[name].nullable
                        and table.c[name].default is None
                        and table.c[name].server_default is None
                        and values.get(name) in (None, "")
                    ]
                    if missing:
                        raise HTTPException(
                            status_code=422,
                            detail={
                                "message": "必須項目が不足しています。",
                                "fields": {name: "必須項目です。" for name in missing},
                            },
                        )
                    actions.append({"line": line, "kind": "insert", "values": values})
                else:
                    first_line = seen_keys.setdefault(tuple(key[name] for name in pk_names), line)
                    if first_line != line:
                        raise HTTPException(
                            status_code=422, detail=f"{first_line}行目と主キーが重複しています。"
                        )
                    clause = self._key_clause(table, pk_names, key)
                    before = self.db.execute(
                        select(table).where(clause).with_for_update()
                    ).mappings().one_or_none()
                    if before is None:
                        raise HTTPException(status_code=422, detail="更新対象の行が見つかりません。")
                    submitted = (raw.get("version") or "").strip()
                    if submitted != str(self._row_version(managed, table, before)):
                        raise HTTPException(
                            status_code=409,
                            detail="他の利用者が更新しています。CSVを再出力してください。",
                        )
                    actions.append(
                        {
                            "line": line,
                            "kind": "update",
                            "key": key,
                            "values": values,
                            "before": dict(before),
                        }
                    )
            except (HTTPException, ValueError) as exc:
                detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
                if isinstance(detail, dict):
                    errors.append(
                        {
                            "line": line,
                            "message": detail.get("message", "入力エラー"),
                            "fields": detail.get("fields", {}),
                        }
                    )
                else:
                    errors.append({"line": line, "message": str(detail)})
        insert_count = sum(action["kind"] == "insert" for action in actions)
        update_count = sum(action["kind"] == "update" for action in actions)
        result = {
            "dry_run": dry_run,
            "applied": False,
            "valid_count": len(actions),
            "insert_count": insert_count,
            "update_count": update_count,
            "errors": errors,
        }
        if errors:
            return result
        # プレビューでも反映と同じ処理を行い、最後に取り消す。行同士を参照するルールも判定できる。
        current_line = None
        written = []
        changes = []
        try:
            for action in actions:
                current_line = action["line"]
                values = dict(action["values"])
                if action["kind"] == "insert":
                    for name, value in {
                        "created_by": user.id,
                        "updated_by": user.id,
                        "version": 1,
                        "is_active": True,
                    }.items():
                        if name in table.c:
                            values[name] = value
                    inserted = self.db.execute(table.insert().values(**values))
                    key = dict(zip(pk_names, inserted.inserted_primary_key, strict=True))
                    after = self.db.execute(
                        select(table).where(self._key_clause(table, pk_names, key))
                    ).mappings().one()
                    self._audit(managed, after, "IMPORT", None, dict(after), user)
                    written.append((current_line, dict(after), None))
                    changes.append((None, dict(after)))
                else:
                    clause = self._key_clause(table, pk_names, action["key"])
                    if "updated_by" in table.c:
                        values["updated_by"] = user.id
                    if "updated_at" in table.c:
                        values["updated_at"] = func.now()
                    if "version" in table.c:
                        values["version"] = table.c.version + 1
                    if not self._update_row(table, clause, action["before"], values):
                        self.db.rollback()
                        result["errors"] = [
                            {
                                "line": current_line,
                                "message": "他の利用者が更新したため、全件を取り消しました。CSVを再出力してください。",
                            }
                        ]
                        return result
                    after = self.db.execute(select(table).where(clause)).mappings().one()
                    self._audit(
                        managed, after, "IMPORT", action["before"], dict(after), user
                    )
                    written.append(
                        (current_line, dict(after), self._changed_names(action["before"], dict(after)))
                    )
                    changes.append((action["before"], dict(after)))
            violations = self._rule_violations(
                managed,
                self._active_rules(managed),
                [(after, changed) for _, after, changed in written],
                user=user,
            )
            result["errors"] = [
                {"line": line, "message": "入力ルールに違反しています。", "fields": fields}
                for (line, _, _), fields in zip(written, violations, strict=True)
                if fields
            ]
            if result["errors"] or dry_run:
                self.db.rollback()
                return result
            self.track_violations(managed, table, pk_names, changes)
            data_change_events.publish(self.db, managed.id, user.id)
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            result["errors"] = [
                {
                    "line": current_line,
                    "message": "一意制約または関連データの制約に違反したため、全件を取り消しました。",
                }
            ]
            return result
        result["applied"] = True
        return result


