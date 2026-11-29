import json
from contextlib import contextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.orm.exc import StaleDataError

from app.config import settings
from app.database import Base, SessionLocal, engine
from app.models import (  # noqa: F401
    AuditLog,
    ChangeProposal,
    DataPermission,
    ManagedColumn,
    ManagedTable,
    MigrationApplication,
    RepresentativeValue,
    User,
    UserSession,
)
from app.models.masters import Department, Equipment, Process, Product, Supplier  # noqa: F401
from app.routers import admin_users, audit_logs, auth, change_proposals, columns, data_editor, data_permissions, help, input_rules, representative_values, table_periods, tables, trends, violations
from app.services.data_change_events import data_change_events
from app.services.metadata_base import LOCK_ERROR, ConflictError
from app.request_limit import RequestLimitMiddleware
from app.services.rule_recheck import rule_recheck_runner
from app.services.security import hash_password

STARTUP_LOCK_KEY = 7_240_519
RETRYABLE_SQLSTATES = {"40P01", "40001", "55P03"}

app = FastAPI(title="Master Admin")
# 自動の再検査と、更新通知の権限確認で使う2本を残す。
app.add_middleware(RequestLimitMiddleware, limit=settings.db_pool_size + settings.db_max_overflow - 2)
templates = Jinja2Templates(directory="app/templates")
app.mount("/static", StaticFiles(directory="app/static"), name="static")
app.include_router(auth.router)
app.include_router(tables.router)
app.include_router(columns.router)
app.include_router(input_rules.router)
app.include_router(violations.router)
app.include_router(trends.router)
app.include_router(table_periods.router)
app.include_router(representative_values.router)
app.include_router(change_proposals.router)
app.include_router(admin_users.router)
app.include_router(data_editor.router)
app.include_router(audit_logs.router)
app.include_router(data_permissions.router)
app.include_router(help.router)


DEMO_MASTER_ROWS = {
    Product: [
        {"code": "PRD-1001", "name": "標準ポンプ A10", "product_type": "A", "description": "汎用ライン向けの標準ポンプ。"},
        {"code": "PRD-1002", "name": "高圧ポンプ H20", "product_type": "A", "description": "高圧設備向けの完成品。"},
        {"code": "PRD-2001", "name": "ポンプ筐体ユニット", "product_type": "B", "description": "最終組立前の半製品。"},
        {"code": "PRD-2002", "name": "制御基板ユニット", "product_type": "B", "description": "制御盤へ組み込む半製品。"},
        {"code": "PRD-9001", "name": "次世代ポンプ試作機", "product_type": "C", "description": "耐久評価用の試作品。"},
    ],
    Process: [
        {"code": "PCS-010", "name": "材料切断", "process_group": "MFG", "description": "材料を指定寸法へ切断する工程。"},
        {"code": "PCS-020", "name": "機械加工", "process_group": "MFG", "description": "マシニングセンタによる切削工程。"},
        {"code": "PCS-110", "name": "部品組立", "process_group": "ASM", "description": "部品をユニットへ組み立てる工程。"},
        {"code": "PCS-120", "name": "最終組立", "process_group": "ASM", "description": "完成品の最終組立工程。"},
        {"code": "PCS-210", "name": "出荷前検査", "process_group": "INS", "description": "外観、寸法、動作を確認する工程。"},
    ],
    Equipment: [
        {"code": "EQP-001", "name": "マシニングセンタ1号機", "equipment_type": "MACHINE", "location": "第一工場 Aライン", "department_code": "DEP-111", "description": "精密切削加工設備。"},
        {"code": "EQP-002", "name": "NC旋盤2号機", "equipment_type": "MACHINE", "location": "第一工場 Bライン", "department_code": "DEP-111", "description": "軸物部品の加工設備。"},
        {"code": "EQP-101", "name": "耐圧試験機", "equipment_type": "TESTER", "location": "品質棟 検査室1", "department_code": "DEP-121", "description": "製品の耐圧性能を検査する装置。"},
        {"code": "EQP-102", "name": "三次元測定機", "equipment_type": "TESTER", "location": "品質棟 測定室", "department_code": "DEP-121", "description": "加工部品の寸法測定装置。"},
        {"code": "EQP-201", "name": "ポンプ組立治具A", "equipment_type": "JIG", "location": "第二工場 組立ライン", "department_code": "DEP-110", "description": "標準ポンプ用の位置決め治具。"},
    ],
    Supplier: [
        {"code": "SUP-001", "name": "東都メタル株式会社", "supplier_type": "MATERIAL", "contact_email": "sales@example.com", "description": "鋼材と非鉄金属の仕入先。"},
        {"code": "SUP-002", "name": "北日本ベアリング", "supplier_type": "MATERIAL", "contact_email": "order@example.com", "description": "軸受部品の仕入先。"},
        {"code": "SUP-101", "name": "精密加工サービス", "supplier_type": "OUTSOURCE", "contact_email": "contact@example.com", "description": "難削材加工の外注先。"},
        {"code": "SUP-102", "name": "さくら表面処理", "supplier_type": "OUTSOURCE", "contact_email": "info@example.com", "description": "めっきと表面処理の外注先。"},
        {"code": "SUP-201", "name": "中央ロジスティクス", "supplier_type": "LOGISTICS", "contact_email": "dispatch@example.com", "description": "国内配送と倉庫業務の委託先。"},
    ],
    Department: [
        {"code": "DEP-100", "name": "製造本部", "parent_department_code": None, "department_level": 1, "description": "製造関連部門を統括する本部。"},
        {"code": "DEP-110", "name": "生産部", "parent_department_code": "DEP-100", "department_level": 2, "description": "製造計画と生産実行を担当。"},
        {"code": "DEP-111", "name": "第一製造課", "parent_department_code": "DEP-110", "department_level": 3, "description": "第一工場の加工ラインを担当。"},
        {"code": "DEP-120", "name": "品質保証部", "parent_department_code": "DEP-100", "department_level": 2, "description": "品質保証と検査基準を管理。"},
        {"code": "DEP-121", "name": "品質管理課", "parent_department_code": "DEP-120", "department_level": 3, "description": "受入・工程・出荷検査を担当。"},
    ],
}


def seed_demo_master_rows(db, changed_by: int) -> bool:
    changed = False
    for model, rows in DEMO_MASTER_ROWS.items():
        for sort_order, values in enumerate(rows, 10):
            existing = db.scalar(select(model).where(model.code == values["code"]))
            if existing:
                for name, value in values.items():
                    if name != "code" and value is not None and getattr(existing, name, None) is None:
                        setattr(existing, name, value)
                        existing.updated_by = changed_by
                        existing.version += 1
                        changed = True
                continue
            db.add(
                model(
                    **values,
                    is_active=True,
                    sort_order=sort_order * 10,
                    version=1,
                    created_by=changed_by,
                    updated_by=changed_by,
                )
            )
            changed = True
    return changed


def seed_development_user_and_metadata(db) -> bool:
    changed = False
    exists = db.scalar(select(User).where(User.login_id == "admin"))
    if not exists:
        db.add(
            User(
                login_id="admin",
                display_name="管理者",
                password_hash=hash_password(settings.seed_admin_password),
                role="admin",
                is_active=True,
            )
        )
        changed = True

    readonly = db.scalar(select(User).where(User.login_id == "readonly"))
    if readonly:
        db.execute(delete(UserSession).where(UserSession.user_id == readonly.id))
        db.delete(readonly)
        changed = True

    viewer = db.scalar(select(User).where(User.login_id == "viewer"))
    if viewer:
        viewer.display_name = "閲覧ユーザー"
        viewer.password_hash = hash_password(settings.seed_viewer_password)
        viewer.role = "readonly"
        viewer.is_active = True
    else:
        db.add(
            User(
                login_id="viewer",
                display_name="閲覧ユーザー",
                password_hash=hash_password(settings.seed_viewer_password),
                role="readonly",
                is_active=True,
            )
        )
    changed = True

    common_columns = [
        {
            "physical_column_name": "id",
            "logical_column_name": "ID",
            "description": "内部識別子。",
            "data_type": "bigint",
            "is_nullable": False,
            "is_primary_key": True,
            "is_unique": True,
            "sort_order": 10,
        },
        {
            "physical_column_name": "code",
            "logical_column_name": "コード",
            "description": "業務上の識別コード。",
            "data_type": "varchar",
            "data_length": 64,
            "is_nullable": False,
            "is_unique": True,
            "input_format": "半角英数字、ハイフン",
            "sort_order": 20,
        },
        {
            "physical_column_name": "name",
            "logical_column_name": "名称",
            "description": "画面や帳票に表示する名称。",
            "data_type": "varchar",
            "data_length": 255,
            "is_nullable": False,
            "sort_order": 30,
        },
        {
            "physical_column_name": "description",
            "logical_column_name": "説明",
            "description": "補足説明。",
            "data_type": "text",
            "is_nullable": True,
            "sort_order": 90,
        },
        {
            "physical_column_name": "is_active",
            "logical_column_name": "有効フラグ",
            "description": "業務上利用可能かどうかを示す。",
            "data_type": "boolean",
            "is_nullable": False,
            "default_value": "true",
            "sort_order": 100,
        },
        {
            "physical_column_name": "sort_order",
            "logical_column_name": "表示順",
            "description": "一覧表示時の並び順。",
            "data_type": "integer",
            "is_nullable": True,
            "sort_order": 110,
        },
    ]

    table_seed = [
        {
            "table": {
                "schema_name": "public",
                "physical_table_name": "m_products",
                "logical_table_name": "製品マスタ",
                "description": "製品コード、製品名、製品区分などを管理するマスタテーブル。",
                "purpose": "製品を業務横断で識別し、受注・生産・在庫などの関連システムで共通利用する。",
                "owner_department": "製品管理部",
                "data_owner": "製品マスタ管理担当",
                "source_system": "マスタ管理",
                "update_frequency": "随時",
                "related_systems": "販売管理, 生産管理, 在庫管理",
                "status": "draft",
            },
            "columns": [
                {"physical_column_name": "id", "logical_column_name": "製品ID", "description": "製品マスタの内部識別子。"},
                {"physical_column_name": "code", "logical_column_name": "製品コード", "description": "製品を業務上識別するコード。"},
                {"physical_column_name": "name", "logical_column_name": "製品名", "description": "画面や帳票に表示する製品名称。"},
                {
                    "physical_column_name": "product_type",
                    "logical_column_name": "製品区分",
                    "description": "完成品、半製品、試作品などの区分。",
                    "data_type": "varchar",
                    "data_length": 100,
                    "is_nullable": True,
                    "value_range": "A/B/C",
                    "sort_order": 40,
                },
                {
                    "physical_column_name": "display_label",
                    "logical_column_name": "製品表示名（計算）",
                    "description": "製品コードと製品名から自動計算する表示用の値。",
                    "data_type": "varchar",
                    "column_kind": "calculated",
                    "calculation_formula": 'CONCAT([code], " / ", [name])',
                    "sort_order": 45,
                },
            ],
            "values": {
                "product_type": [
                    ("A", "完成品", "販売可能な完成製品。"),
                    ("B", "半製品", "後工程で加工される中間品。"),
                    ("C", "試作品", "評価や検証目的の試作品。"),
                ]
            },
        },
        {
            "table": {
                "schema_name": "public",
                "physical_table_name": "m_processes",
                "logical_table_name": "工程マスタ",
                "description": "製造や検査で利用する工程コード、工程名、工程グループを管理する。",
                "purpose": "作業指示、工程設計、進捗管理で共通利用する工程情報を標準化する。",
                "owner_department": "生産技術部",
                "data_owner": "工程設計担当",
                "source_system": "生産管理",
                "update_frequency": "月次または工程変更時",
                "related_systems": "生産管理, 品質管理, 原価管理",
                "status": "approved",
            },
            "columns": [
                {"physical_column_name": "id", "logical_column_name": "工程ID", "description": "工程マスタの内部識別子。"},
                {"physical_column_name": "code", "logical_column_name": "工程コード", "description": "工程を業務上識別するコード。"},
                {"physical_column_name": "name", "logical_column_name": "工程名", "description": "工程の表示名称。"},
                {
                    "physical_column_name": "process_group",
                    "logical_column_name": "工程グループ",
                    "description": "加工、組立、検査など工程の分類。",
                    "data_type": "varchar",
                    "data_length": 100,
                    "is_nullable": True,
                    "value_range": "加工/組立/検査",
                    "sort_order": 40,
                },
                {
                    "physical_column_name": "display_order",
                    "logical_column_name": "表示順位（計算）",
                    "description": "表示順を10で割って算出する確認用の計算値。",
                    "data_type": "numeric",
                    "column_kind": "calculated",
                    "calculation_formula": "ROUND([sort_order] / 10, 0)",
                    "sort_order": 45,
                },
            ],
            "values": {
                "process_group": [
                    ("MFG", "加工", "材料や部品を加工する工程。"),
                    ("ASM", "組立", "部品を組み立てる工程。"),
                    ("INS", "検査", "品質確認を行う工程。"),
                ]
            },
        },
        {
            "table": {
                "schema_name": "public",
                "physical_table_name": "m_equipments",
                "logical_table_name": "設備マスタ",
                "description": "製造設備、検査装置、治具などの設備情報を管理する。",
                "purpose": "工程割付、設備保全、稼働分析で利用する設備情報を一元管理する。",
                "owner_department": "設備保全部",
                "data_owner": "設備管理担当",
                "source_system": "設備管理",
                "update_frequency": "設備導入・移設・廃止時",
                "related_systems": "生産管理, 保全管理, IoT基盤",
                "status": "approved",
            },
            "columns": [
                {"physical_column_name": "id", "logical_column_name": "設備ID", "description": "設備マスタの内部識別子。"},
                {"physical_column_name": "code", "logical_column_name": "設備コード", "description": "設備を業務上識別するコード。"},
                {"physical_column_name": "name", "logical_column_name": "設備名", "description": "設備の表示名称。"},
                {
                    "physical_column_name": "equipment_type",
                    "logical_column_name": "設備区分",
                    "description": "設備の種類を表す区分。",
                    "data_type": "varchar",
                    "data_length": 100,
                    "is_nullable": True,
                    "sort_order": 40,
                },
                {
                    "physical_column_name": "location",
                    "logical_column_name": "設置場所",
                    "description": "設備が設置されている工場、ライン、エリア。",
                    "data_type": "varchar",
                    "data_length": 255,
                    "is_nullable": True,
                    "sort_order": 50,
                },
                {
                    "physical_column_name": "department_code",
                    "logical_column_name": "管理部署コード",
                    "description": "設備を管理する部署のコード。",
                    "data_type": "varchar",
                    "data_length": 64,
                    "is_nullable": True,
                    "is_foreign_key": True,
                    "foreign_table_name": "m_departments",
                    "foreign_column_name": "code",
                    "sort_order": 55,
                },
                {
                    "physical_column_name": "asset_label",
                    "logical_column_name": "設備ラベル（計算）",
                    "description": "設備コードと設置場所から自動計算するラベル。",
                    "data_type": "varchar",
                    "column_kind": "calculated",
                    "calculation_formula": 'CONCAT([code], " @ ", COALESCE([location], "未設定"))',
                    "sort_order": 60,
                },
                {
                    "physical_column_name": "department_name",
                    "logical_column_name": "管理部署名（他テーブル計算）",
                    "description": "部署マスタを参照して自動表示する管理部署名。",
                    "data_type": "varchar",
                    "column_kind": "calculated",
                    "calculation_formula": 'LOOKUP("m_departments", "code", [department_code], "name")',
                    "sort_order": 65,
                },
            ],
            "values": {
                "equipment_type": [
                    ("MACHINE", "加工機", "切削、成形などの加工設備。"),
                    ("TESTER", "検査装置", "品質検査や測定を行う装置。"),
                    ("JIG", "治具", "作業補助や位置決めに使う器具。"),
                ]
            },
        },
        {
            "table": {
                "schema_name": "public",
                "physical_table_name": "m_suppliers",
                "logical_table_name": "取引先マスタ",
                "description": "仕入先、外注先、物流会社など取引先の基本情報を管理する。",
                "purpose": "購買、発注、請求、品質管理で参照する取引先情報を標準化する。",
                "owner_department": "購買部",
                "data_owner": "購買マスタ管理担当",
                "source_system": "購買管理",
                "update_frequency": "新規契約・契約変更時",
                "related_systems": "購買管理, 会計, 品質管理",
                "status": "draft",
            },
            "columns": [
                {"physical_column_name": "id", "logical_column_name": "取引先ID", "description": "取引先マスタの内部識別子。"},
                {"physical_column_name": "code", "logical_column_name": "取引先コード", "description": "取引先を業務上識別するコード。"},
                {"physical_column_name": "name", "logical_column_name": "取引先名", "description": "取引先の正式名称。"},
                {
                    "physical_column_name": "supplier_type",
                    "logical_column_name": "取引先区分",
                    "description": "仕入先、外注先、物流会社などの分類。",
                    "data_type": "varchar",
                    "data_length": 100,
                    "is_nullable": False,
                    "sort_order": 40,
                },
                {
                    "physical_column_name": "contact_email",
                    "logical_column_name": "連絡先メール",
                    "description": "取引先の代表連絡先メールアドレス。",
                    "data_type": "varchar",
                    "data_length": 255,
                    "is_nullable": True,
                    "input_format": "email",
                    "sort_order": 50,
                },
                {
                    "physical_column_name": "supplier_label",
                    "logical_column_name": "取引先表示名（計算）",
                    "description": "取引先コードと名称から自動計算する表示値。",
                    "data_type": "varchar",
                    "column_kind": "calculated",
                    "calculation_formula": 'CONCAT([code], "：", [name])',
                    "sort_order": 55,
                },
            ],
            "values": {
                "supplier_type": [
                    ("MATERIAL", "材料仕入先", "材料や部品の仕入先。"),
                    ("OUTSOURCE", "外注先", "加工や検査などを委託する取引先。"),
                    ("LOGISTICS", "物流会社", "配送や倉庫業務の委託先。"),
                ]
            },
        },
        {
            "table": {
                "schema_name": "public",
                "physical_table_name": "m_departments",
                "logical_table_name": "部署マスタ",
                "description": "社内の部署コード、部署名、部門階層を管理する。",
                "purpose": "承認、権限、集計、問い合わせ先表示で利用する組織情報を管理する。",
                "owner_department": "人事総務部",
                "data_owner": "組織マスタ管理担当",
                "source_system": "人事システム",
                "update_frequency": "組織改編時",
                "related_systems": "人事, ワークフロー, 原価管理",
                "status": "approved",
            },
            "columns": [
                {"physical_column_name": "id", "logical_column_name": "部署ID", "description": "部署マスタの内部識別子。"},
                {"physical_column_name": "code", "logical_column_name": "部署コード", "description": "部署を業務上識別するコード。"},
                {"physical_column_name": "name", "logical_column_name": "部署名", "description": "部署の表示名称。"},
                {
                    "physical_column_name": "parent_department_code",
                    "logical_column_name": "親部署コード",
                    "description": "上位部署を示すコード。",
                    "data_type": "varchar",
                    "data_length": 64,
                    "is_nullable": True,
                    "is_foreign_key": True,
                    "foreign_table_name": "m_departments",
                    "foreign_column_name": "code",
                    "sort_order": 40,
                },
                {
                    "physical_column_name": "department_level",
                    "logical_column_name": "部署階層",
                    "description": "本部、部、課などの階層レベル。",
                    "data_type": "integer",
                    "is_nullable": False,
                    "value_range": "1-5",
                    "sort_order": 50,
                },
                {
                    "physical_column_name": "hierarchy_label",
                    "logical_column_name": "階層表示（計算）",
                    "description": "部署階層と部署名から自動計算する表示値。",
                    "data_type": "varchar",
                    "column_kind": "calculated",
                    "calculation_formula": 'CONCAT("Lv.", [department_level], " ", [name])',
                    "sort_order": 55,
                },
            ],
            "values": {
                "department_level": [
                    ("1", "本部", "最上位の組織単位。"),
                    ("2", "部", "部門単位。"),
                    ("3", "課", "実務チーム単位。"),
                ]
            },
        },
    ]

    for seed in table_seed:
        table_data = seed["table"]
        table = db.scalar(
            select(ManagedTable).where(
                ManagedTable.schema_name == table_data["schema_name"],
                ManagedTable.physical_table_name == table_data["physical_table_name"],
            )
        )
        if not table:
            table = ManagedTable(**table_data, is_active=True, version=1)
            db.add(table)
            db.flush()
            changed = True
        else:
            for key, value in table_data.items():
                if not getattr(table, key):
                    setattr(table, key, value)
                    changed = True

        columns_by_name = {column["physical_column_name"]: column for column in common_columns}
        for column in seed["columns"]:
            columns_by_name[column["physical_column_name"]] = {
                **columns_by_name.get(column["physical_column_name"], {}),
                **column,
            }

        for column_data in columns_by_name.values():
            existing_column = db.scalar(
                select(ManagedColumn).where(
                    ManagedColumn.table_id == table.id,
                    ManagedColumn.physical_column_name == column_data["physical_column_name"],
                )
            )
            if not existing_column:
                db.add(
                    ManagedColumn(
                        table_id=table.id,
                        is_active=True,
                        version=1,
                        is_nullable=column_data.get("is_nullable", True),
                        is_primary_key=column_data.get("is_primary_key", False),
                        is_unique=column_data.get("is_unique", False),
                        is_foreign_key=column_data.get("is_foreign_key", False),
                        **{
                            key: value
                            for key, value in column_data.items()
                            if key
                            not in {"is_nullable", "is_primary_key", "is_unique", "is_foreign_key"}
                        },
                    )
                )
                changed = True
        db.flush()

        for column_name, values in seed.get("values", {}).items():
            column = db.scalar(
                select(ManagedColumn).where(
                    ManagedColumn.table_id == table.id,
                    ManagedColumn.physical_column_name == column_name,
                )
            )
            if not column:
                continue
            for value, label, description in values:
                existing_value = db.scalar(
                    select(RepresentativeValue).where(
                        RepresentativeValue.column_id == column.id,
                        RepresentativeValue.value == value,
                    )
                )
                if not existing_value:
                    db.add(
                        RepresentativeValue(
                            column_id=column.id,
                            value=value,
                            label=label,
                            description=description,
                            is_active=True,
                            version=1,
                        )
                    )
                    changed = True
    db.flush()
    admin_user = db.scalar(select(User).where(User.login_id == "admin"))
    if admin_user and seed_demo_master_rows(db, admin_user.id):
        changed = True
    viewer_user = db.scalar(select(User).where(User.login_id == "viewer"))
    if viewer_user:
        for managed_table in db.scalars(
            select(ManagedTable).where(ManagedTable.is_active.is_(True))
        ).all():
            permission = db.scalar(
                select(DataPermission).where(
                    DataPermission.user_id == viewer_user.id,
                    DataPermission.table_id == managed_table.id,
                )
            )
            if permission is None:
                db.add(
                    DataPermission(
                        user_id=viewer_user.id,
                        table_id=managed_table.id,
                        can_view=True,
                        can_edit=False,
                        visible_columns=[],
                        editable_columns=[],
                    )
                )
                changed = True
    return changed


@contextmanager
def startup_lock():
    """複数プロセスで起動しても、テーブル作成と初期データの投入が重ならないようにする。"""
    if engine.dialect.name != "postgresql":
        yield
        return
    with engine.connect() as connection:
        connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": STARTUP_LOCK_KEY})
        try:
            yield
        finally:
            connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": STARTUP_LOCK_KEY})


@app.on_event("startup")
def startup() -> None:
    settings.validate()
    with startup_lock():
        if settings.auto_create_tables:
            Base.metadata.create_all(bind=engine)
        if settings.seed_admin:
            with SessionLocal() as db:
                if seed_development_user_and_metadata(db):
                    db.commit()


@app.on_event("startup")
async def start_data_events() -> None:
    await data_change_events.start(settings.database_url)
    await rule_recheck_runner.start()


@app.on_event("shutdown")
async def stop_data_events() -> None:
    await rule_recheck_runner.stop()
    await data_change_events.stop()


@app.get("/")
def root():
    return RedirectResponse("/data-editor", status_code=303)


@app.exception_handler(HTTPException)
def http_exception_handler(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)
    if exc.status_code == 303 and exc.headers and "Location" in exc.headers:
        return RedirectResponse(exc.headers["Location"], status_code=303)
    if exc.status_code == 403:
        return templates.TemplateResponse(
            request,
            "error.html",
            {"status_code": 403, "message": "権限がありません。"},
            status_code=403,
        )
    if exc.status_code == 404:
        return templates.TemplateResponse(
            request,
            "error.html",
            {"status_code": 404, "message": "ページまたはデータが見つかりません。"},
            status_code=404,
        )
    return templates.TemplateResponse(
        request,
        "error.html",
        {"status_code": exc.status_code, "message": exc.detail},
        status_code=exc.status_code,
    )


@app.exception_handler(SQLAlchemyTimeoutError)
def connection_pool_timeout_handler(request: Request, exc: SQLAlchemyTimeoutError):
    message = "データ取得が混み合っています。少し待ってから再試行してください。"
    if request.url.path.startswith("/api/"):
        return JSONResponse(
            {"detail": message},
            status_code=503,
            headers={"Retry-After": "1"},
        )
    return templates.TemplateResponse(
        request,
        "error.html",
        {"status_code": 503, "message": message},
        status_code=503,
        headers={"Retry-After": "1"},
    )


@app.exception_handler(OperationalError)
def retryable_error_handler(request: Request, exc: OperationalError):
    """同時更新によるデッドロックなど、やり直せば成功しうるエラー。"""
    if getattr(exc.orig, "sqlstate", None) not in RETRYABLE_SQLSTATES:
        raise exc
    message = "他の利用者の更新と重なりました。もう一度お試しください。"
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": message}, status_code=503, headers={"Retry-After": "1"})
    return templates.TemplateResponse(
        request, "error.html", {"status_code": 503, "message": message},
        status_code=503, headers={"Retry-After": "1"},
    )


@app.exception_handler(ConflictError)
@app.exception_handler(StaleDataError)
def stale_data_handler(request: Request, exc: Exception):
    """画面を開いた後、または保存の処理中に、他の利用者が更新した場合。"""
    return templates.TemplateResponse(
        request,
        "error.html",
        {"status_code": 409, "message": LOCK_ERROR},
        status_code=409,
        headers={"HX-Trigger": json.dumps({"showToast": {"message": LOCK_ERROR, "type": "error"}})},
    )


@app.exception_handler(PermissionError)
def permission_error_handler(request: Request, exc: PermissionError):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": str(exc) or "権限がありません。"}, status_code=403)
    return templates.TemplateResponse(
        request,
        "error.html",
        {"status_code": 403, "message": str(exc) or "権限がありません。"},
        status_code=403,
    )
