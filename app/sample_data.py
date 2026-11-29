"""動作確認用のデータを作る: python -m app.sample_data

原単位（--set unit、既定）と、計算式の制約が多い例（--set rules）がある。

値はすべて架空で、何度作っても同じになる。smp_ で始まる表だけを扱う。
"""

from __future__ import annotations

import argparse
import json
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import (
    Column, Date, ForeignKey, Integer, MetaData, Numeric, String, Table, Text, UniqueConstraint, delete, func, inspect, select,
)
from sqlalchemy.orm import Session

from app import sample_constraints
from app.config import settings
from app.database import SessionLocal
from app.models.change_proposal import ChangeProposal, ChangeProposalSnapshot, MigrationApplication
from app.models.data_permission import DataPermission
from app.models.input_rule import InputRule
from app.models.input_rule_violation import InputRuleCheck, InputRuleViolation
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.managed_table_period import ManagedTablePeriod, ManagedTablePeriodProtection
from app.models.representative_value import RepresentativeValue
from app.models.types import BigIntId
from app.models.trend_view import TrendStandardPeriod, TrendView
from app.models.user import User
from app.services.change_proposal_service import ChangeProposalService
from app.services.input_rule_service import InputRuleService
from app.services.table_period_service import TablePeriodService
from app.services.trend_service import TrendService

SCHEMA_NAME = "public"
MARK = "app.sample_dataで作成"
SEED = 20261129
MONTHS = [date(2026, month, 1) for month in range(5, 11)]
ITEM_COUNT = 20
RESOURCES = [
    # コード、名前、区分、単位、単価、月の使用上限
    ("M01", "鋼板 SPCC", "MATERIAL", "kg", "128.50", "15000"),
    ("M02", "アルミ材 A5052", "MATERIAL", "kg", "612.00", "15000"),
    ("M03", "樹脂ペレット ABS", "MATERIAL", "kg", "245.00", "15000"),
    ("M04", "塗料 ウレタン", "MATERIAL", "L", "1380.00", "15000"),
    ("L01", "組立作業", "LABOR", "h", "2850.00", "2000"),
    ("L02", "検査作業", "LABOR", "h", "3100.00", "2000"),
    ("P01", "電力 加工ライン", "ENERGY", "kWh", "24.80", "25000"),
    ("P02", "電力 塗装ライン", "ENERGY", "kWh", "24.80", "25000"),
]
# この月と資源は、使用量の合計が上限を超える。
OVER_LIMIT = (date(2026, 9, 1), "M02")
# 標準の1.2倍を超える実績（月の番号、標準の番号）。
OVER_STANDARD = {(0, 3), (1, 17), (2, 30), (3, 42), (4, 58), (5, 9), (5, 71)}

metadata = MetaData()


def timestamps() -> list[Column]:
    return [Column("version", Integer, nullable=False, server_default="1")]


ITEMS = Table(
    "smp_items", metadata,
    Column("id", BigIntId, primary_key=True),
    Column("code", String(20), nullable=False, unique=True),
    Column("name", String(100), nullable=False),
    Column("category", String(20), nullable=False),
    Column("unit", String(10), nullable=False),
    *timestamps(),
)
RESOURCE_TABLE = Table(
    "smp_resources", metadata,
    Column("id", BigIntId, primary_key=True),
    Column("code", String(20), nullable=False, unique=True),
    Column("name", String(100), nullable=False),
    Column("kind", String(20), nullable=False),
    Column("unit", String(10), nullable=False),
    Column("price", Numeric(12, 2)),
    Column("month_limit", Numeric(14, 2)),
    *timestamps(),
)
STANDARDS = Table(
    "smp_unit_standards", metadata,
    Column("id", BigIntId, primary_key=True),
    Column("code", String(30), nullable=False, unique=True),
    Column("item_code", String(20), ForeignKey("smp_items.code"), nullable=False),
    Column("resource_code", String(20), ForeignKey("smp_resources.code"), nullable=False),
    Column("standard_qty", Numeric(12, 4), nullable=False),
    Column("yield_rate", Numeric(5, 4), nullable=False),
    Column("note", Text),
    *timestamps(),
)
ACTUALS = Table(
    "smp_unit_actuals", metadata,
    Column("id", BigIntId, primary_key=True),
    Column("work_month", Date, nullable=False),
    Column("standard_code", String(30), ForeignKey("smp_unit_standards.code"), nullable=False),
    Column("resource_code", String(20), ForeignKey("smp_resources.code"), nullable=False),
    Column("output_qty", Numeric(12, 2), nullable=False),
    Column("used_qty", Numeric(14, 4), nullable=False),
    Column("reason", String(200)),
    *timestamps(),
)
REVISIONS = Table(
    "smp_unit_standard_revisions", metadata,
    Column("id", BigIntId, primary_key=True),
    Column("standard_code", String(30), ForeignKey("smp_unit_standards.code"), nullable=False),
    Column("valid_from", Date, nullable=False),
    Column("standard_qty", Numeric(12, 4), nullable=False),
    Column("reason", String(200)),
    *timestamps(),
    UniqueConstraint("standard_code", "valid_from", name="uq_smp_unit_standard_revisions"),
)
TABLES = [ITEMS, RESOURCE_TABLE, STANDARDS, ACTUALS, REVISIONS]
TABLE_NAMES = [table.name for table in TABLES]

LOOKUP_STANDARD = 'LOOKUP("smp_unit_standards", "code", [standard_code], "standard_qty")'
STANDARD_AS_OF = (
    'LOOKUPASOF("smp_unit_standard_revisions", "standard_qty", [work_month], "standard_code", [standard_code])'
)
JUDGEMENT = f'''IF(ISBLANK({LOOKUP_STANDARD}), "標準なし",
IF([output_qty] <= 0, "生産量を確認",
IF([used_qty] / [output_qty] > {LOOKUP_STANDARD} * 1.2, "超過",
IF([used_qty] / [output_qty] > {LOOKUP_STANDARD} * 1.1, "注意",
IF([used_qty] / [output_qty] < {LOOKUP_STANDARD} * 0.8, "少なすぎ", "標準内")))))'''


def column(name, label, data_type="varchar", description="", **values):
    return {"physical_column_name": name, "logical_column_name": label, "data_type": data_type, "description": description} | values


def calculated(name, label, formula, data_type="numeric", description=""):
    return column(name, label, data_type, description, column_kind="calculated", calculation_formula=formula)


def reference(table, key="code"):
    return {"is_foreign_key": True, "foreign_table_name": table, "foreign_column_name": key}


KEY = column("id", "ID", "bigint", "行を区別する番号。", is_primary_key=True, is_unique=True, is_nullable=False)
CODE = {"is_unique": True, "is_nullable": False}
REQUIRED = {"is_nullable": False}
DEFINITIONS = {
    "smp_items": ("【サンプル】品目", "原単位を管理する製品・半製品。", [
        KEY, column("code", "品目コード", **CODE), column("name", "品目名", **REQUIRED),
        column("category", "区分", **REQUIRED, choices=[("PRODUCT", "完成品"), ("SEMI", "半製品")]),
        column("unit", "単位", **REQUIRED),
    ]),
    "smp_resources": ("【サンプル】資源", "材料、労務、電力などの資源と単価。", [
        KEY, column("code", "資源コード", **CODE), column("name", "資源名", **REQUIRED),
        column("kind", "区分", **REQUIRED, choices=[("MATERIAL", "材料"), ("LABOR", "労務"), ("ENERGY", "電力")]),
        column("unit", "単位", **REQUIRED), column("price", "単価", "numeric", "1単位あたりの金額（円）。"),
        column("month_limit", "月の使用上限", "numeric", "1か月の使用量の合計の上限。"),
    ]),
    "smp_unit_standards": ("【サンプル】標準原単位", "製品1単位あたりの、資源の標準の使用量。", [
        KEY, column("code", "原単位コード", description="品目と資源をつないだコード。", **CODE),
        column("item_code", "品目コード", **REQUIRED, **reference("smp_items")),
        calculated("item_name", "品目名", 'LOOKUP("smp_items", "code", [item_code], "name")', "varchar"),
        column("resource_code", "資源コード", **REQUIRED, **reference("smp_resources")),
        column("standard_qty", "標準原単位", "numeric", "品目1単位あたりの使用量。", **REQUIRED),
        calculated("resource_unit", "単位", 'LOOKUP("smp_resources", "code", [resource_code], "unit")', "varchar"),
        column("yield_rate", "歩留", "numeric", "0より大きく1以下。", **REQUIRED),
        calculated("gross_qty", "歩留込みの原単位", "ROUND([standard_qty] / [yield_rate], 4)"),
        calculated(
            "standard_cost", "標準金額",
            'ROUND([standard_qty] / [yield_rate] * LOOKUP("smp_resources", "code", [resource_code], "price"), 2)',
            description="歩留込みの原単位 × 単価（円）。",
        ),
        column("note", "備考", "text"),
    ]),
    "smp_unit_actuals": ("【サンプル】原単位実績", "月ごとの使用量と生産量。", [
        KEY, column("work_month", "年月", "date", "月の1日で入力する。", **REQUIRED),
        column("standard_code", "原単位コード", **REQUIRED, **reference("smp_unit_standards")),
        column("resource_code", "資源コード", **REQUIRED, **reference("smp_resources")),
        column("output_qty", "生産量", "numeric", **REQUIRED), column("used_qty", "使用量", "numeric", **REQUIRED),
        calculated("actual_unit", "実績原単位", "ROUND([used_qty] / [output_qty], 4)", description="使用量 ÷ 生産量。"),
        calculated("standard_unit", "標準原単位", LOOKUP_STANDARD, description="標準原単位の表の、今の値。"),
        calculated(
            "difference_rate", "差異率(%)", f"ROUND(([used_qty] / [output_qty] / {LOOKUP_STANDARD} - 1) * 100, 1)",
        ),
        calculated("judgement", "判定", JUDGEMENT, "varchar", "入れ子のIFによる判定の例。"),
        column("reason", "外れた理由"),
        calculated("standard_then", "当時の標準原単位", STANDARD_AS_OF, description="改定履歴のうち、その年月に有効な値。"),
        calculated(
            "difference_then", "当時の差異率(%)", f'IF(ISBLANK({STANDARD_AS_OF}), "標準なし", ROUND(([used_qty] / [output_qty] / {STANDARD_AS_OF} - 1) * 100, 1))',
        ),
    ]),
}

DEFINITIONS["smp_unit_standard_revisions"] = (
    "【サンプル】標準原単位の改定履歴", "標準原単位が、いつからいくつだったか。過去の月の比較に使う。", [
        KEY, column("standard_code", "原単位コード", **REQUIRED, **reference("smp_unit_standards")),
        column("valid_from", "適用開始日", "date", "この日から、次の版の適用開始日の前日まで有効。", **REQUIRED),
        column("standard_qty", "標準原単位", "numeric", **REQUIRED), column("reason", "改定の理由"),
    ],
)
TOTAL_USED = {
    "kind": "sum", "table": "smp_unit_actuals", "result": "used_qty",
    "conditions": [
        {"column": "resource_code", "kind": "column", "value": "resource_code"},
        {"column": "work_month", "kind": "column", "value": "work_month"},
    ],
}
MONTH_LIMIT = {
    "kind": "lookup", "reference": "resource_code", "table": "smp_resources", "key": "code", "result": "month_limit",
}
# 表、対象列、有効にするか、フォームの内容
RULES = [
    ("smp_unit_standards", "yield_rate", True, {
        "kind": "range", "min": "0.5", "max": "1", "name": "歩留の範囲", "message": "歩留は0.5から1で入力してください",
    }),
    ("smp_unit_standards", "standard_qty", True, {
        "kind": "range", "min": "0.0001", "name": "標準原単位は0より大きい", "message": "標準原単位は0より大きい値にしてください",
    }),
    ("smp_unit_actuals", "output_qty", True, {
        "kind": "range", "min": "0.01", "name": "生産量は0より大きい", "message": "生産量は0より大きい値にしてください",
    }),
    ("smp_unit_actuals", "used_qty", True, {
        "kind": "formula", "name": "標準の1.2倍以下",
        "expression": f"IF([output_qty] <= 0, [output_qty] <= 0, [used_qty] / [output_qty] <= {LOOKUP_STANDARD} * 1.2)",
        "message": "実績原単位が、標準の1.2倍を超えています",
    }),
    ("smp_unit_actuals", "used_qty", True, {
        "kind": "calculate", "calc_mode": "terms", "terms": json.dumps([TOTAL_USED]),
        "limit_min": "null", "limit_max": json.dumps(MONTH_LIMIT),
        "name": "月の使用上限", "message": "資源の、月の使用上限を超えています",
    }),
    ("smp_unit_actuals", "used_qty", False, {
        "kind": "formula", "name": "標準の0.8倍以上（作成中の例）",
        "expression": f"IF([output_qty] <= 0, [output_qty] <= 0, [used_qty] / [output_qty] >= {LOOKUP_STANDARD} * 0.8)",
        "message": "実績原単位が、標準の0.8倍を下回っています",
    }),
    ("smp_unit_actuals", "used_qty", False, {
        "kind": "formula", "name": "当時の標準の1.2倍以下（作成中の例）",
        # 標準がない月は空欄との比較になり、違反にしない（空欄 * 1.2 は0になるため、右辺では計算しない）。
        "expression": f"IF([output_qty] <= 0, [output_qty] <= 0, [used_qty] / [output_qty] / 1.2 <= {STANDARD_AS_OF})",
        "message": "実績原単位が、その年月に有効な標準の1.2倍を超えています",
    }),
]
# 表: 適用期間の設定
PERIODS = {"smp_unit_standard_revisions": {"key_columns": ["standard_code"], "from_column": "valid_from", "protected": "on"}}
# 表、フォームの内容、行にする列
TRENDS = [
    ("smp_unit_actuals", {
        "name": "【サンプル】原単位の月次推移", "description": "品目と資源ごとの実績原単位を、今の標準と比べる。",
        "month_column": "work_month", "numerator_column": "used_qty", "denominator_column": "output_qty",
        "standard_reference": "standard_code", "standard_table": "smp_unit_standards", "standard_key": "code",
        "standard_result": "standard_qty", "digits": "4", "warning_pct": "8", "alert_pct": "20",
    }, ["standard_code"]),
    ("smp_unit_actuals", {
        "name": "【サンプル】原単位の月次推移（当時の標準）",
        "description": "改定履歴から、それぞれの月に有効だった標準と比べる。",
        "month_column": "work_month", "numerator_column": "used_qty", "denominator_column": "output_qty",
        "standard_reference": "standard_code", "standard_table": "smp_unit_standard_revisions",
        "standard_key": "standard_code", "standard_result": "standard_qty", "standard_from": "valid_from",
        "digits": "4", "warning_pct": "8", "alert_pct": "20",
    }, ["standard_code"]),
    ("smp_unit_actuals", {
        "name": "【サンプル】資源ごとの月次推移", "description": "資源の使用量の合計を、生産量の合計で割る。",
        "month_column": "work_month", "numerator_column": "used_qty", "denominator_column": "output_qty", "digits": "4",
    }, ["resource_code"]),
]
# 表: （編集できるか、見せる列（空ならすべて）、編集できる列）
VIEWER_PERMISSIONS = {
    "smp_items": (False, [], []),
    "smp_resources": (False, ["id", "code", "name", "kind", "unit"], []),
    "smp_unit_standards": (False, [], []),
    "smp_unit_standard_revisions": (False, [], []),
    "smp_unit_actuals": (True, [], ["work_month", "standard_code", "resource_code", "output_qty", "used_qty", "reason"]),
}


def item_rows() -> list[dict]:
    parts = ["ポンプ本体", "ケーシング", "羽根車", "軸受ユニット", "制御盤"]
    return [
        {
            "code": f"ITM-{number:03d}", "name": f"{parts[(number - 1) % 5]} {chr(65 + (number - 1) // 5)}型",
            "category": "PRODUCT" if number % 5 in {0, 1} else "SEMI", "unit": "個",
        }
        for number in range(1, ITEM_COUNT + 1)
    ]


def resource_rows() -> list[dict]:
    return [
        {
            "code": code, "name": name, "kind": kind, "unit": unit, "price": Decimal(price),
            "month_limit": Decimal(limit),
        }
        for code, name, kind, unit, price, limit in RESOURCES
    ]


def standard_rows() -> list[dict]:
    generator = random.Random(SEED)
    rows = []
    for number in range(1, ITEM_COUNT + 1):
        choices = [f"M0{1 + number % 2}", f"M0{3 + number % 2}", f"L0{1 + number % 2}", f"P0{1 + number % 2}"]
        for code in choices:
            scale = {"M": (0.5, 6), "L": (0.05, 0.6), "P": (0.8, 9)}[code[0]]
            rows.append({
                "code": f"ITM-{number:03d}-{code}", "item_code": f"ITM-{number:03d}", "resource_code": code,
                "standard_qty": Decimal(f"{generator.uniform(*scale):.4f}"),
                "yield_rate": Decimal("1") if code[0] in "LP" else Decimal(f"{generator.uniform(0.88, 0.99):.4f}"),
                "note": None,
            })
    return rows


def actual_rows() -> list[dict]:
    generator = random.Random(SEED + 1)
    rows = []
    for month_index, month in enumerate(MONTHS):
        for index, standard in enumerate(standard_rows()):
            output = Decimal(generator.randrange(80, 600))
            ratio = Decimal(f"{generator.uniform(0.92, 1.09):.4f}")
            reason = None
            if (month_index, index) in OVER_STANDARD:
                ratio = Decimal("1.2800")
                reason = "段取り替えのやり直し" if index % 2 else None
            used = (standard["standard_qty"] * output * ratio).quantize(Decimal("0.0001"))
            if (month, standard["resource_code"]) == OVER_LIMIT:
                # 単位あたりは標準内のまま、生産量を増やして合計を上限より大きくする。
                output, used = output * 3, used * 3
            rows.append({
                "work_month": month, "standard_code": standard["code"], "resource_code": standard["resource_code"],
                "output_qty": output, "used_qty": used, "reason": reason,
            })
    return rows


def revision_rows() -> list[dict]:
    """最後の版は、標準原単位の今の値と同じにする。"""
    rows = []
    for index, standard in enumerate(standard_rows()):
        code, quantity = standard["code"], standard["standard_qty"]
        first = {"standard_code": code, "valid_from": date(2026, 4, 1), "standard_qty": quantity, "reason": "当初の標準"}
        rows.append(first)
        if index % 8 == 0:
            # 7月までは今より厳しい標準だった。
            first["standard_qty"] = (quantity * Decimal("0.88")).quantize(Decimal("0.0001"))
            rows.append({
                "standard_code": code, "valid_from": date(2026, 8, 1), "standard_qty": quantity,
                "reason": "実績に合わせて見直し",
            })
    return rows


def base_rows() -> list[list[dict]]:
    return [item_rows(), resource_rows(), standard_rows(), actual_rows(), revision_rows()]


@dataclass(frozen=True)
class SampleSet:
    """互いに参照しない、サンプルのまとまり。"""

    label: str
    metadata: MetaData
    tables: list[Table]
    definitions: dict
    rules: list
    permissions: dict
    rows: Callable[[], list[list[dict]]]
    proposal: bool = False
    trends: tuple = ()
    periods: dict = field(default_factory=dict)

    @property
    def names(self) -> list[str]:
        return [table.name for table in self.tables]


BASE = SampleSet(
    "原単位", metadata, TABLES, DEFINITIONS, RULES, VIEWER_PERMISSIONS, base_rows, proposal=True,
    trends=tuple(TRENDS), periods=PERIODS,
)
CONSTRAINTS = SampleSet(
    "制約が多い例", sample_constraints.metadata, sample_constraints.TABLES, sample_constraints.DEFINITIONS,
    sample_constraints.rules(), sample_constraints.VIEWER_PERMISSIONS, sample_constraints.table_rows,
)
SETS = {"unit": BASE, "rules": CONSTRAINTS}


def managed_tables(db: Session, sample: SampleSet = BASE) -> dict[str, ManagedTable]:
    rows = db.scalars(
        select(ManagedTable).where(
            ManagedTable.schema_name == SCHEMA_NAME, ManagedTable.physical_table_name.in_(sample.names)
        )
    )
    return {row.physical_table_name: row for row in rows}


def existing_tables(db: Session, sample: SampleSet = BASE) -> list[str]:
    return [name for name in sample.names if inspect(db.connection()).has_table(name)]


def remove(db: Session, sample: SampleSet) -> None:
    registered = managed_tables(db, sample)
    existing = existing_tables(db, sample)
    for name in sample.names:
        # このコマンドで作ったものではない同名の表は、消さない。
        if name in existing and (name not in registered or registered[name].remarks != MARK):
            raise RuntimeError(f"{name} は、このコマンドで作った表ではないため削除しません。")
    ids = [row.id for row in registered.values()]
    rules = select(InputRule.id).where(InputRule.table_id.in_(ids))
    proposals = select(ChangeProposal.id).where(ChangeProposal.table_id.in_(ids))
    columns = select(ManagedColumn.id).where(ManagedColumn.table_id.in_(ids))
    for model, condition in (
        (InputRuleViolation, InputRuleViolation.rule_id.in_(rules)),
        (InputRuleCheck, InputRuleCheck.rule_id.in_(rules)),
        (InputRule, InputRule.table_id.in_(ids)),
        (ChangeProposalSnapshot, ChangeProposalSnapshot.proposal_id.in_(proposals)),
        (MigrationApplication, MigrationApplication.proposal_id.in_(proposals)),
        (ChangeProposal, ChangeProposal.table_id.in_(ids)),
        (TrendStandardPeriod, TrendStandardPeriod.view_id.in_(select(TrendView.id).where(TrendView.table_id.in_(ids)))),
        (TrendView, TrendView.table_id.in_(ids)),
        (ManagedTablePeriodProtection, ManagedTablePeriodProtection.table_id.in_(ids)),
        (ManagedTablePeriod, ManagedTablePeriod.table_id.in_(ids)),
        (DataPermission, DataPermission.table_id.in_(ids)),
        (RepresentativeValue, RepresentativeValue.column_id.in_(columns)),
        (ManagedColumn, ManagedColumn.table_id.in_(ids)),
        (ManagedTable, ManagedTable.id.in_(ids)),
    ):
        db.execute(delete(model).where(condition).execution_options(synchronize_session=False))
    sample.metadata.drop_all(bind=db.connection())


def register(db: Session, admin: User, sample: SampleSet) -> dict[str, ManagedTable]:
    common = {"is_active": True, "created_by": admin.id, "updated_by": admin.id, "version": 1}
    registered = managed_tables(db, sample)
    for name, (label, description, columns) in sample.definitions.items():
        if name in registered:
            continue
        managed = ManagedTable(
            schema_name=SCHEMA_NAME, physical_table_name=name, logical_table_name=label, description=description,
            purpose="動作確認用の架空のデータ", owner_department="テスト", status="approved", remarks=MARK, **common,
        )
        db.add(managed)
        db.flush()
        for order, values in enumerate(columns, 1):
            values = dict(values)
            choices = values.pop("choices", [])
            row = ManagedColumn(table_id=managed.id, sort_order=order * 10, **common, **values)
            db.add(row)
            db.flush()
            for position, (value, text) in enumerate(choices, 1):
                db.add(RepresentativeValue(column_id=row.id, value=value, label=text, sort_order=position * 10, **common))
    db.flush()
    return managed_tables(db, sample)


def create_rules(db: Session, admin: User, tables: dict[str, ManagedTable], rules: list) -> int:
    """まだないルールだけを作り、作った件数を返す。"""
    service = InputRuleService(db)
    created = 0
    for table_name, column_name, activate, form in rules:
        table_id = tables[table_name].id
        if db.scalar(select(InputRule.id).where(InputRule.table_id == table_id, InputRule.name == form["name"])):
            continue
        created += 1
        column_id = db.scalar(
            select(ManagedColumn.id).where(
                ManagedColumn.table_id == table_id, ManagedColumn.physical_column_name == column_name
            )
        )
        row, errors = service.create(admin, table_id, form | {"target_column_id": str(column_id)})
        if errors:
            raise RuntimeError(f"入力ルールを作れませんでした: {form['name']} {errors}")
        if activate:
            _, error = service.change_status(admin, row, "active", str(row.version), True)
            if error:
                raise RuntimeError(f"入力ルールを有効にできませんでした: {form['name']} {error}")
    return created


def create_periods(db: Session, admin: User, tables: dict[str, ManagedTable], periods: dict) -> int:
    """まだない適用期間の設定だけを作り、作った件数を返す。"""
    service = TablePeriodService(db)
    created = 0
    for name, form in periods.items():
        row = service.get(tables[name].id)
        # 設定した後に増えた、過去の版の保護も加える。
        if row is None or (form.get("protected") and not service.protected(tables[name].id)):
            form = form | ({"version": str(row.version)} if row else {})
            _, errors = service.save(admin, tables[name].id, form, form["key_columns"])
            if errors:
                raise RuntimeError(f"適用期間を設定できませんでした: {name} {errors}")
            created += 1
    return created


def add_calculated(db: Session, admin: User, tables: dict[str, ManagedTable], sample: SampleSet) -> int:
    """作成済みのサンプルに、後から増えた計算列だけを加える。"""
    created = 0
    for name, (_, _, columns) in sample.definitions.items():
        known = {column.physical_column_name for column in tables[name].columns}
        for order, values in enumerate(columns, 1):
            if values["physical_column_name"] not in known and values.get("column_kind") == "calculated":
                db.add(ManagedColumn(
                    table_id=tables[name].id, sort_order=order * 10, is_active=True, created_by=admin.id,
                    updated_by=admin.id, version=1, **values,
                ))
                created += 1
    db.commit()
    return created


def create_trends(db: Session, admin: User, tables: dict[str, ManagedTable], trends) -> int:
    """まだない推移だけを作り、作った件数を返す。"""
    service = TrendService(db)
    created = 0
    for table_name, form, row_columns in trends:
        table_id = tables[table_name].id
        if db.scalar(select(TrendView.id).where(TrendView.table_id == table_id, TrendView.name == form["name"])):
            continue
        _, errors = service.save(admin, None, table_id, form, row_columns)
        if errors:
            raise RuntimeError(f"推移を作れませんでした: {form['name']} {errors}")
        created += 1
    return created


def create_proposal(db: Session, admin: User, tables: dict[str, ManagedTable]) -> None:
    service = ChangeProposalService(db)
    table_id = tables["smp_unit_standards"].id
    data = service.current_definition(table_id)
    data["columns"].append({
        "physical_column_name": "site_code", "logical_column_name": "拠点コード", "data_type": "varchar",
        "data_length": 20, "is_nullable": True, "sort_order": 45,
    })
    _, errors = service.create(admin, table_id, {
        "title": "【サンプル】拠点別に原単位を管理する", "description": "変更案の確認用。拠点コードの列を追加する。",
        "proposal_json": json.dumps(data),
    })
    if errors:
        raise RuntimeError(f"変更案を作れませんでした: {errors}")


def grant(db: Session, tables: dict[str, ManagedTable], sample: SampleSet, names: list[str]) -> None:
    for viewer in db.scalars(select(User).where(User.login_id == "viewer", User.role == "readonly")):
        for name, (can_edit, visible, editable) in sample.permissions.items():
            if name in names:
                db.add(DataPermission(
                    user_id=viewer.id, table_id=tables[name].id, can_view=True, can_edit=can_edit,
                    visible_columns=visible, editable_columns=editable,
                ))


def add_tables(db: Session, admin: User, sample: SampleSet) -> int:
    """作成済みのサンプルに、後から増えた表だけを加える。"""
    existing = existing_tables(db, sample)
    missing = [name for name in sample.names if name not in existing]
    if not missing:
        return 0
    sample.metadata.create_all(bind=db.connection(), tables=[table for table in sample.tables if table.name in missing])
    for table, rows in zip(sample.tables, sample.rows(), strict=True):
        if table.name in missing:
            db.execute(table.insert(), rows)
    grant(db, register(db, admin, sample), sample, missing)
    db.commit()
    return len(missing)


def create(replace: bool = False, sample: SampleSet = BASE) -> dict[str, int]:
    ensure_not_production()
    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.role == "admin", User.is_active.is_(True)).order_by(User.id))
        if admin is None:
            raise RuntimeError("有効な管理者がいません。先に管理者を作成してください。")
        if existing_tables(db, sample) or managed_tables(db, sample):
            if not replace:
                raise RuntimeError(f"サンプル（{sample.label}）は既に存在します。作り直す場合は --replace を指定してください。")
            remove(db, sample)
        sample.metadata.create_all(bind=db.connection())
        for table, rows in zip(sample.tables, sample.rows(), strict=True):
            db.execute(table.insert(), rows)
        tables = register(db, admin, sample)
        grant(db, tables, sample, sample.names)
        db.commit()
        create_periods(db, admin, tables, sample.periods)
        create_rules(db, admin, tables, sample.rules)
        create_trends(db, admin, tables, sample.trends)
        if sample.proposal:
            create_proposal(db, admin, tables)
        counts = {table.name: db.scalar(select(func.count()).select_from(table)) for table in sample.tables}
        counts["violations"] = db.scalar(
            select(func.count())
            .select_from(InputRuleViolation)
            .where(
                InputRuleViolation.table_id.in_([row.id for row in managed_tables(db, sample).values()]),
                InputRuleViolation.resolved_at.is_(None),
            )
        )
        return counts


def add_rules(sample: SampleSet = BASE) -> dict[str, int]:
    """作成済みのサンプルに、後から増えた設定だけを加え、それぞれの件数を返す。データと今あるルールは変えない。"""
    ensure_not_production()
    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.role == "admin", User.is_active.is_(True)).order_by(User.id))
        tables = managed_tables(db, sample)
        existing = existing_tables(db, sample)
        # 一部だけ登録された表や、同名の別の表があるときは、手を付けない。
        if admin is None or not tables or set(tables) != set(existing) or any(row.remarks != MARK for row in tables.values()):
            raise RuntimeError(f"サンプル（{sample.label}）がありません。先に作成してください。")
        added = add_tables(db, admin, sample)
        tables = managed_tables(db, sample)
        return {
            "表": added,
            "計算列": add_calculated(db, admin, tables, sample),
            "適用期間": create_periods(db, admin, tables, sample.periods),
            "ルール": create_rules(db, admin, tables, sample.rules),
            "推移": create_trends(db, admin, tables, sample.trends),
        }


def drop(sample: SampleSet = BASE) -> None:
    ensure_not_production()
    with SessionLocal() as db:
        remove(db, sample)
        db.commit()


def ensure_not_production() -> None:
    if settings.app_env == "production":
        raise RuntimeError("本番環境では実行できません。")


def main() -> None:
    parser = argparse.ArgumentParser(description="動作確認用のデータを作ります。")
    parser.add_argument(
        "--set", choices=[*SETS, "all"], default="unit",
        help="unit: 原単位（既定）、rules: 計算式の制約が多い例、all: 両方",
    )
    parser.add_argument("--replace", action="store_true", help="サンプルの表を削除して作り直します。")
    parser.add_argument("--add-rules", action="store_true", help="作成済みのサンプルに、足りない表、計算列、適用期間、ルール、推移だけを加えます。")
    parser.add_argument("--drop", action="store_true", help="サンプルの表と定義を削除します。")
    args = parser.parse_args()
    try:
        for sample in SETS.values() if args.set == "all" else [SETS[args.set]]:
            if args.drop:
                drop(sample)
                print(f"サンプル（{sample.label}）を削除しました。")
                continue
            if args.add_rules:
                added = "、".join(f"{name}{count}件" for name, count in add_rules(sample).items())
                print(f"サンプル（{sample.label}）に加えました: {added}")
                continue
            for name, count in create(args.replace, sample).items():
                print(f"{'違反' if name == 'violations' else name}: {count}件")
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
