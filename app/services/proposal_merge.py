"""変更案の比較元（作成時の定義）と、今の定義、提案の3つを突き合わせる。

変更案の内容は「比較元から提案までの違い」とする。比較元の後に他の利用者が行った変更は、
変更案と重なるものだけを衝突として知らせ、重ならないものはそのまま残す。
"""

from typing import Any

from app.services.migration_builder import STRUCTURAL_FIELDS

Definition = dict[str, Any]
TABLE_IDENTITY = {"schema_name", "physical_table_name"}


def match_columns(before: list[Definition], after: list[Definition]):
    """列を対応付ける。名前が変わっても同じ列とわかるように、IDを優先する。

    IDのない列（新しい列と、IDを保存していなかった頃の変更案）は名前で対応付ける。
    """
    by_id = {column["id"]: column for column in before}
    pairs = {id(column): by_id[column["id"]] for column in after if column["id"] in by_id}
    used = {column["id"] for column in pairs.values()}
    by_name = {column["physical_column_name"]: column for column in before if column["id"] not in used}
    for column in after:
        if id(column) not in pairs and column["id"] is None and column["physical_column_name"] in by_name:
            pairs[id(column)] = by_name.pop(column["physical_column_name"])
    matched = {column["id"] for column in pairs.values()}
    added = [column for column in after if id(column) not in pairs]
    removed = [column for column in before if column["id"] not in matched]
    return [(pairs[id(column)], column) for column in after if id(column) in pairs], added, removed


def diff_fields(before: Definition, after: Definition) -> list[Definition]:
    return [
        {"field": key, "before": before.get(key), "after": after.get(key)}
        for key in sorted((before.keys() | after.keys()) - {"id"})
        if before.get(key) != after.get(key)
    ]


def changed_fields(before: Definition, after: Definition) -> set[str]:
    return {change["field"] for change in diff_fields(before, after)}


def same_structure(left: Definition, right: Definition) -> bool:
    return not changed_fields(left, right) & STRUCTURAL_FIELDS


def diff_definitions(base: Definition, proposed: Definition) -> dict[str, list[Definition]]:
    pairs, added, removed = match_columns(base["columns"], proposed["columns"])
    changed = [
        {"name": before["physical_column_name"], "before": before, "after": after, "changes": changes}
        for before, after in pairs
        if (changes := diff_fields(before, after))
    ]
    return {
        "table_changes": diff_fields(base["table"], proposed["table"]),
        "added_columns": added,
        "removed_columns": removed,
        "changed_columns": sorted(changed, key=lambda item: item["name"]),
    }


def label(column: Definition) -> str:
    name = column.get("logical_column_name")
    physical = column["physical_column_name"]
    return f"{name}（{physical}）" if name and name != physical else physical


class ProposalMerge:
    """比較元の後の変更との衝突と、今の定義を取り込んだ提案。"""

    def __init__(self, base: Definition, current: Definition, proposed: Definition, field_labels: dict[str, str]):
        self.base, self.current, self.proposed = base, current, proposed
        self.field_labels = field_labels
        self.conflicts: list[str] = []
        # 取り込むと変更案から消える、定義に反映済みの変更。
        self.reflected: list[str] = []
        self.merged: Definition = {"table": {}, "columns": []}
        self.error: str | None = None
        self._run()

    def _labels(self, fields: set[str]) -> str:
        return "、".join(self.field_labels.get(field, field) for field in sorted(fields))

    @staticmethod
    def _merge(base: Definition, current: Definition, proposed: Definition) -> Definition:
        return {
            key: current.get(key) if proposed.get(key) == base.get(key) else proposed.get(key)
            for key in proposed
        }

    def _run(self) -> None:
        self._table()
        self._columns()
        names = [column["physical_column_name"] for column in self.merged["columns"]]
        repeated = sorted({name for name in names if names.count(name) > 1})
        if repeated:
            self.error = "DBの列名が重複するため、取り込めません。先に変更案の列名を直してください: " + ", ".join(repeated)

    def _table(self) -> None:
        base, current, proposed = self.base["table"], self.current["table"], self.proposed["table"]
        theirs, ours = changed_fields(base, current), changed_fields(base, proposed)
        different = changed_fields(current, proposed)
        both = theirs & ours & different
        if both:
            self.conflicts.append(
                f"テーブル情報の{self._labels(both)}が、提案とは別の内容に変わっています。取り込むと、提案の値を残します。"
            )
        moved = theirs & TABLE_IDENTITY & different - both
        if moved:
            self.conflicts.append(f"テーブル情報の{self._labels(moved)}が変わっています。取り込むと、今の値を使います。")
        done = theirs & ours - different
        if done:
            self.reflected.append(f"テーブル情報の{self._labels(done)}")
        self.merged["table"] = self._merge(base, current, proposed)

    def _columns(self) -> None:
        current_by_id = {column["id"]: column for column in self.current["columns"]}
        base_by_id = {column["id"]: column for column in self.base["columns"]}
        current_by_name = {column["physical_column_name"]: column for column in self.current["columns"]}
        pairs, added, removed = match_columns(self.base["columns"], self.proposed["columns"])
        base_of = {id(proposed): base for base, proposed in pairs}
        adopted: set[int] = set()

        for proposed in self.proposed["columns"]:
            base = base_of.get(id(proposed))
            if base is None:
                self._added(proposed, current_by_name, base_by_id, adopted)
                continue
            current = current_by_id.get(base["id"])
            ours = changed_fields(base, proposed)
            if current is None:
                if ours:
                    self.conflicts.append(
                        f"列 {label(base)} は、今の定義にありません。取り込むと、この列の変更は取り除かれます。"
                    )
                continue
            self._changed(base, current, proposed, ours)
            if "physical_column_name" in ours:
                self._taken(proposed, base["id"], current_by_name, base_by_id)
            self.merged["columns"].append(self._merge(base, current, proposed) | {"id": base["id"]})

        for base in removed:
            current = current_by_id.get(base["id"])
            if current is None:
                self.reflected.append(f"列 {label(base)} の削除")
            elif changed_fields(base, current):
                self.conflicts.append(
                    f"削除候補の列 {label(base)} が変更されています"
                    f"（{self._labels(changed_fields(base, current))}）。取り込んでも、削除候補のままにします。"
                )
        for column in self.current["columns"]:
            if column["id"] not in base_by_id and column["id"] not in adopted:
                self.merged["columns"].append(dict(column))

    def _changed(self, base: Definition, current: Definition, proposed: Definition, ours: set[str]) -> None:
        theirs = changed_fields(base, current)
        different = changed_fields(current, proposed)
        both = theirs & ours & different
        if both:
            self.conflicts.append(
                f"列 {label(current)} の{self._labels(both)}が、提案とは別の内容に変わっています。取り込むと、提案の値を残します。"
            )
        # 型だけを変える提案と、桁数だけの変更のように、項目が違ってもSQLに影響する組み合わせ。
        related = (theirs & STRUCTURAL_FIELDS & different) - both if ours & STRUCTURAL_FIELDS else set()
        if related:
            self.conflicts.append(
                f"列 {label(current)} の{self._labels(related)}が変わっています。取り込むと、今の値を使います。"
            )
        done = (theirs & ours) - different
        if done & STRUCTURAL_FIELDS:
            self.reflected.append(f"列 {label(current)} の{self._labels(done)}")

    def _added(self, proposed: Definition, current_by_name, base_by_id, adopted: set[int]) -> None:
        existing = current_by_name.get(proposed["physical_column_name"])
        if existing is None or existing["id"] in base_by_id:
            self._taken(proposed, None, current_by_name, base_by_id)
            self.merged["columns"].append(dict(proposed, id=None))
            return
        adopted.add(existing["id"])
        self.merged["columns"].append(dict(proposed, id=existing["id"]))
        if same_structure(existing, proposed):
            self.reflected.append(f"列 {label(proposed)} の追加")
        else:
            self.conflicts.append(
                f"追加する列 {label(proposed)} と同じ名前の列が、別の内容で定義されています。"
                "取り込むと、その列を変更する提案になります。"
            )

    def _taken(self, proposed: Definition, own_id, current_by_name, base_by_id) -> None:
        """比較元の後に、使おうとしている名前が他の列に使われた。"""
        name = proposed["physical_column_name"]
        other = current_by_name.get(name)
        if other is None or other["id"] == own_id:
            return
        base = base_by_id.get(other["id"])
        if base is None or base["physical_column_name"] != name:
            self.conflicts.append(f"DBの列名 {name} は、列 {label(other)} で使われています。")
