import csv
import io
from itertools import groupby
from typing import Any

from fastapi import HTTPException
from sqlalchemy import String, Table, Text, and_, bindparam, cast, func, or_, select, tuple_, update
from sqlalchemy.exc import CompileError, IntegrityError, InvalidRequestError

from app.models.user import User
from app.services.data_editor_constants import SYSTEM_WRITE_COLUMNS
from app.services.data_permission_service import DataPermissionService
from app.services.data_change_events import data_change_events
from app.services.data_editor_validation import chunks

MAX_IMPORT_ROWS = 5000
WRITE_CHUNK_SIZE = 500


class RowConflict(Exception):
    """取込の処理中に、他の利用者が更新した行。"""

    def __init__(self, line: int):
        super().__init__(line)
        self.line = line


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
        dry_run: bool = True, reason: str = "",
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
        lines = []
        for line, raw in enumerate(reader, start=2):
            if line > MAX_IMPORT_ROWS + 1:
                errors.append({"line": line, "message": f"一度に取り込めるのは{MAX_IMPORT_ROWS}行までです。"})
                break
            lines.append((line, raw))
        written_names = editable_names & set(reader.fieldnames)
        self._preload_references(
            table,
            [metadata for name, metadata in physical_metadata.items() if name in written_names],
            [raw for _, raw in lines],
        )
        for line, raw in lines:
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
                    actions.append(
                        {
                            "line": line,
                            "kind": "update",
                            "key": tuple(key[name] for name in pk_names),
                            "values": values,
                            "version": (raw.get("version") or "").strip(),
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
        errors.extend(self._lock_targets(managed, table, pk_names, actions))
        errors.sort(key=lambda item: item["line"])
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
            self.db.rollback()
            return result
        # プレビューでも反映と同じ処理を行い、最後に取り消す。行同士を参照するルールも判定できる。
        try:
            written = self._write_actions(managed, table, pk_names, actions, user)
            changes = [(action.get("before"), after) for action, after in written]
            logs = [self._audit(managed, after, "IMPORT", action.get("before"), after, user) for action, after in written]
            violations = self._rule_violations(
                managed,
                self._active_rules(managed),
                [
                    (after, self._changed_names(action["before"], after) if action["kind"] == "update" else None)
                    for action, after in written
                ],
                user=user,
            )
            result["errors"] = [
                {"line": action["line"], "message": "入力ルールに違反しています。", "fields": fields}
                for (action, _), fields in zip(written, violations, strict=True)
                if fields
            ]
            if result["errors"]:
                self.db.rollback()
                return result
            correction = self.check_periods(managed, table, pk_names, changes, user, reason)
            if correction is not None:
                error = self.correction_error(correction, user)
                if user.role != "admin":
                    result["errors"] = [
                        {"line": action["line"], "message": error["message"]}
                        for (action, _), day in zip(written, correction.days, strict=True)
                        if day is not None
                    ]
                    self.db.rollback()
                    return result
                result["correction"] = correction.detail() | {"count": sum(day is not None for day in correction.days)}
                if error is not None and not dry_run:
                    self.db.rollback()
                    raise HTTPException(status_code=422, detail=error)
            if dry_run:
                # 調べた後、書き込みを取り消す。
                result["impact"] = self.impact_of(managed, table, pk_names, changes, user)
                return result
            self.track_violations(managed, table, pk_names, changes)
            self.record_corrections(correction, logs)
            data_change_events.publish(self.db, managed.id, user.id)
            self.db.commit()
        except RowConflict as exc:
            self.db.rollback()
            result["errors"] = [
                {
                    "line": exc.line,
                    "message": "他の利用者が更新したため、全件を取り消しました。CSVを再出力してください。",
                }
            ]
            return result
        except IntegrityError:
            self.db.rollback()
            result["errors"] = [
                {
                    "line": self._failed_line(table, pk_names, actions, user),
                    "message": "一意制約または関連データの制約に違反したため、全件を取り消しました。",
                }
            ]
            return result
        result["applied"] = True
        return result

    def _rows_by_key(
        self, table: Table, pk_names: list[str], keys: list[tuple], lock: bool = False
    ) -> dict[tuple, dict[str, Any]]:
        """主キーごとの行。"""
        columns = [table.c[name] for name in pk_names]
        try:
            # ロックの順序をそろえ、デッドロックを起こりにくくする。
            ordered = sorted(keys)
        except TypeError:
            ordered = sorted(keys, key=lambda key: tuple(str(value) for value in key))
        rows: dict[tuple, dict[str, Any]] = {}

        def fetch(condition):
            stmt = select(table).where(condition).order_by(*columns)
            if lock:
                stmt = stmt.with_for_update()
            return [dict(row) for row in self.db.execute(stmt).mappings()]

        for chunk in chunks(ordered, WRITE_CHUNK_SIZE):
            condition = (
                columns[0].in_([key[0] for key in chunk]) if len(columns) == 1 else tuple_(*columns).in_(chunk)
            )
            for row in fetch(condition):
                rows[tuple(row[name] for name in pk_names)] = row
            # DBでは等しくても表記が違う値（固定長の文字列など）は、1件ずつ探す。
            for key in chunk:
                if key not in rows:
                    found = fetch(self._key_clause(table, pk_names, dict(zip(pk_names, key, strict=True))))
                    if found:
                        rows[key] = found[0]
        return rows

    def _lock_targets(self, managed, table: Table, pk_names: list[str], actions: list[dict]) -> list[dict[str, Any]]:
        """更新する行をロックし、出力した後に変わっていないか確かめる。actionsにはbeforeを加える。"""
        updates = [action for action in actions if action["kind"] == "update"]
        rows = self._rows_by_key(table, pk_names, [action["key"] for action in updates], lock=True)
        errors, rejected = [], set()
        for action in updates:
            before = rows.get(action["key"])
            if before is None:
                message = "更新対象の行が見つかりません。"
            elif action["version"] != str(self._row_version(managed, table, before)):
                message = "他の利用者が更新しています。CSVを再出力してください。"
            else:
                action["before"] = before
                continue
            errors.append({"line": action["line"], "message": message})
            rejected.add(id(action))
        if rejected:
            actions[:] = [action for action in actions if id(action) not in rejected]
        return errors

    def _write_actions(self, managed, table: Table, pk_names: list[str], actions: list[dict], user: User):
        """まとめて書き込み、（処理, 書き込んだ後の行）を返す。一意制約のため、ファイルの順序を保つ。"""
        written = []
        for kind, group in groupby(actions, key=lambda action: action["kind"]):
            for chunk in chunks(list(group), WRITE_CHUNK_SIZE):
                if kind == "insert":
                    keys = self._insert_rows(table, pk_names, chunk, user)
                else:
                    self._update_rows(table, pk_names, chunk, user)
                    keys = [action["key"] for action in chunk]
                rows = self._rows_by_key(table, pk_names, keys)
                for action, key in zip(chunk, keys, strict=True):
                    after = rows.get(key)
                    if after is None or (
                        kind == "update"
                        and "version" in table.c
                        and after["version"] == action["before"]["version"]
                    ):
                        raise RowConflict(action["line"])
                    written.append((action, after))
        return written

    @staticmethod
    def _insert_values(table: Table, action: dict, user: User) -> dict[str, Any]:
        system = {"created_by": user.id, "updated_by": user.id, "version": 1, "is_active": True}
        return action["values"] | {name: value for name, value in system.items() if name in table.c}

    def _insert_rows(self, table: Table, pk_names: list[str], actions: list[dict], user: User) -> list[tuple]:
        values = [self._insert_values(table, action, user) for action in actions]
        stmt = table.insert().returning(*(table.c[name] for name in pk_names), sort_by_parameter_order=True)
        if values[0]:
            try:
                return [tuple(row) for row in self.db.execute(stmt, values)]
            except (CompileError, InvalidRequestError):
                # 主キーの付け方により、登録した順に主キーを受け取れない表。
                pass
        return [tuple(self.db.execute(table.insert().values(**item)).inserted_primary_key) for item in values]

    def _update_rows(self, table: Table, pk_names: list[str], actions: list[dict], user: User) -> None:
        names = list(actions[0]["values"])
        values: dict[str, Any] = {
            name: bindparam(f"value_{index}", type_=table.c[name].type) for index, name in enumerate(names)
        }
        if "updated_by" in table.c:
            values["updated_by"] = user.id
        if "updated_at" in table.c:
            values["updated_at"] = func.now()
        if "version" in table.c:
            values["version"] = table.c.version + 1
        if not values:
            return
        conditions = [
            table.c[name] == bindparam(f"key_{index}", type_=table.c[name].type) for index, name in enumerate(pk_names)
        ]
        if "version" in table.c:
            conditions.append(table.c.version == bindparam("key_version", type_=table.c.version.type))
        parameters = []
        for action in actions:
            item = {f"value_{index}": action["values"][name] for index, name in enumerate(names)}
            item |= {f"key_{index}": value for index, value in enumerate(action["key"])}
            if "version" in table.c:
                item["key_version"] = action["before"]["version"]
            parameters.append(item)
        self.db.execute(update(table).where(and_(*conditions)).values(values), parameters)

    def _failed_line(self, table: Table, pk_names: list[str], actions: list[dict], user: User) -> int | None:
        """制約に違反した行。まとめた書き込みでは分からないため、取り消した後に1件ずつ試して探す。"""
        try:
            for action in actions:
                try:
                    if action["kind"] == "insert":
                        self.db.execute(table.insert().values(**self._insert_values(table, action, user)))
                    else:
                        self._update_rows(table, pk_names, [action], user)
                except IntegrityError:
                    return action["line"]
            return None
        finally:
            self.db.rollback()
