"""計算式の制約が多い場合のサンプル（製造条件）。作成は app.sample_data の --set rules で行う。"""

from __future__ import annotations

import random
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import Column, Date, ForeignKey, Integer, MetaData, Numeric, String, Table

from app.models.types import BigIntId
from app.services.formula_engine import aggregate_specs, check_condition, parse_formula

SEED = 20261130
VALID_ROWS = 100
metadata = MetaData()


def version() -> Column:
    return Column("version", Integer, nullable=False, server_default="1")


MACHINES = Table(
    "smp_machines", metadata,
    Column("id", BigIntId, primary_key=True), Column("code", String(20), nullable=False, unique=True),
    Column("name", String(50), nullable=False), Column("machine_type", String(20), nullable=False),
    Column("min_temp", Numeric(8, 2)), Column("max_temp", Numeric(8, 2)), Column("max_pressure", Numeric(8, 2)),
    Column("max_speed", Numeric(8, 2)), Column("min_lot", Integer), Column("max_lot", Integer),
    Column("power_kw", Numeric(8, 2)), Column("lot_hours", Numeric(8, 2)), Column("month_lot_max", Integer),
    Column("month_orders", Integer), version(),
)
MATERIALS = Table(
    "smp_materials", metadata,
    Column("id", BigIntId, primary_key=True), Column("code", String(20), nullable=False, unique=True),
    Column("name", String(50), nullable=False), Column("grade", String(20), nullable=False),
    Column("melt_temp", Numeric(8, 2)), Column("max_moisture", Numeric(6, 3)), Column("price", Numeric(10, 2)),
    Column("stock_kg", Numeric(12, 2)), version(),
)
SPECS = Table(
    "smp_product_specs", metadata,
    Column("id", BigIntId, primary_key=True), Column("code", String(20), nullable=False, unique=True),
    Column("name", String(50), nullable=False), Column("customer_rank", String(2), nullable=False),
    Column("target_weight", Numeric(10, 2)), Column("tolerance_pct", Numeric(5, 2)),
    Column("min_thickness", Numeric(6, 2)), Column("max_thickness", Numeric(6, 2)), Column("price", Numeric(10, 2)),
    version(),
)
CONDITIONS = Table(
    "smp_process_conditions", metadata,
    Column("id", BigIntId, primary_key=True), Column("code", String(20), nullable=False, unique=True),
    Column("spec_code", String(20), ForeignKey("smp_product_specs.code"), nullable=False),
    Column("machine_code", String(20), ForeignKey("smp_machines.code"), nullable=False),
    Column("material_code", String(20), ForeignKey("smp_materials.code"), nullable=False),
    Column("plan_month", Date, nullable=False), Column("start_date", Date), Column("end_date", Date),
    Column("lot_qty", Integer), Column("cycle_sec", Numeric(8, 2)), Column("setup_min", Numeric(8, 2)),
    Column("workers", Integer), Column("temp", Numeric(8, 2)), Column("pressure", Numeric(8, 2)),
    Column("speed", Numeric(8, 2)), Column("weight", Numeric(10, 2)), Column("thickness", Numeric(6, 2)),
    Column("moisture", Numeric(6, 3)), Column("yield_rate", Numeric(5, 4)), Column("inspection", String(2)),
    Column("remarks", String(200)), version(),
)
TABLES = [MACHINES, MATERIALS, SPECS, CONDITIONS]

MACHINE_ROWS = [
    dict(zip([c.name for c in MACHINES.columns][1:-1], row, strict=True)) for row in (
        ("MC-01", "プレス機1号", "PRESS", 20, 300, 180, 90, 50, 5000, 22, 60, 60000, 20),
        ("MC-02", "プレス機2号", "PRESS", 20, 260, 140, 80, 50, 4000, 18, 60, 60000, 20),
        ("MC-03", "成形機1号", "MOLD", 150, 280, 120, 60, 100, 6000, 30, 72, 80000, 20),
        ("MC-04", "成形機2号", "MOLD", 150, 250, 100, 50, 100, 5000, 26, 72, 80000, 20),
        ("MC-05", "溶接機1号", "WELD", 20, 600, 60, 40, 10, 2000, 15, 48, 30000, 25),
        ("MC-06", "溶接機2号", "WELD", 20, 550, 50, 35, 10, 1500, 12, 48, 30000, 25),
    )
]
MATERIAL_ROWS = [
    dict(zip([c.name for c in MATERIALS.columns][1:-1], row, strict=True)) for row in (
        ("MT-01", "鋼板 SPCC", "STEEL", 1500, "0.500", "130", 60000),
        ("MT-02", "高張力鋼 HT590", "STEEL", 1480, "0.400", "190", 40000),
        ("MT-03", "アルミ A5052", "ALUMI", 640, "0.300", "610", 20000),
        ("MT-04", "アルミ A6061", "ALUMI", 620, "0.300", "680", 15000),
        ("MT-05", "樹脂 ABS", "RESIN", 260, "0.100", "245", 25000),
        ("MT-06", "樹脂 PA66", "RESIN", 258, "0.080", "420", 15000),
        ("MT-07", "ステンレス SUS304", "SUS", 1400, "0.200", "480", 25000),
        ("MT-08", "ステンレス SUS316", "SUS", 1380, "0.200", "720", 10000),
    )
]
SPEC_ROWS = [
    dict(zip([c.name for c in SPECS.columns][1:-1], row, strict=True)) for row in (
        ("SP-01", "カバー 小", "B", 120, 8, "0.80", "2.00", 900),
        ("SP-02", "カバー 大", "B", 480, 8, "0.80", "2.50", 1600),
        ("SP-03", "ブラケット", "A", 350, 5, "1.20", "4.00", 1500),
        ("SP-04", "ハウジング", "A", 900, 5, "1.50", "5.00", 3200),
        ("SP-05", "シャフト受け", "S", 260, 3, "1.00", "3.00", 2400),
        ("SP-06", "ケース", "B", 640, 8, "1.00", "3.50", 1900),
        ("SP-07", "端子板", "S", 90, 2, "0.50", "1.50", 1200),
        ("SP-08", "フレーム", "A", 1500, 5, "2.00", "6.00", 4800),
        ("SP-09", "継手", "B", 210, 6, "1.00", "3.00", 1100),
        ("SP-10", "放熱板", "A", 430, 4, "0.80", "3.00", 2100),
    )
]


def machine(name: str) -> str:
    return f'LOOKUP("smp_machines", "code", [machine_code], "{name}")'


def material(name: str) -> str:
    return f'LOOKUP("smp_materials", "code", [material_code], "{name}")'


def spec(name: str) -> str:
    return f'LOOKUP("smp_product_specs", "code", [spec_code], "{name}")'


HOURS = "[lot_qty] * [cycle_sec] / 3600 + [setup_min] / 60"
NEED_KG = "[weight] * [lot_qty] / [yield_rate] / 1000"
MATERIAL_COST = f'[weight] / 1000 / [yield_rate] * {material("price")}'
LABOR_COST = "[cycle_sec] / 3600 * [workers] * 2800"
MARGIN = f'({spec("price")} - {MATERIAL_COST} - {LABOR_COST}) / {spec("price")}'

# 対象列、ルール名、条件式、エラー文
ACTIVE_RULES = [
    # 範囲
    ("lot_qty", "ロット数の範囲", "AND([lot_qty] >= 1, [lot_qty] <= 100000)", "ロット数は1から100000で入力してください"),
    ("cycle_sec", "サイクル時間の範囲", "AND([cycle_sec] >= 1, [cycle_sec] <= 600)", "サイクル時間は1から600秒で入力してください"),
    ("setup_min", "段取り時間の範囲", "AND([setup_min] >= 0, [setup_min] <= 480)", "段取り時間は0から480分で入力してください"),
    ("workers", "作業者数の範囲", "AND([workers] >= 1, [workers] <= 10)", "作業者は1から10人で入力してください"),
    ("yield_rate", "歩留の範囲", "AND([yield_rate] >= 0.7, [yield_rate] <= 1)", "歩留は0.7から1で入力してください"),
    # 列同士の比較
    ("end_date", "終了日は開始日以降", "[end_date] >= [start_date]", "終了日は開始日以降にしてください"),
    ("start_date", "開始日は計画月以降", "[start_date] >= [plan_month]", "開始日は計画月の1日以降にしてください"),
    # 別の表の値との比較
    ("temp", "設備の温度の範囲", f'AND([temp] >= {machine("min_temp")}, [temp] <= {machine("max_temp")})', "設備の温度の範囲から外れています"),
    ("temp", "材料の溶ける温度の95%以下", f'[temp] <= {material("melt_temp")} * 0.95', "材料の溶ける温度に近すぎます"),
    ("pressure", "設備の最大圧力以下", f'[pressure] <= {machine("max_pressure")}', "設備の最大圧力を超えています"),
    ("speed", "設備の最大速度以下", f'[speed] <= {machine("max_speed")}', "設備の最大速度を超えています"),
    ("lot_qty", "設備の最小ロット以上", f'[lot_qty] >= {machine("min_lot")}', "設備の最小ロットを下回っています"),
    ("lot_qty", "設備の最大ロット以下", f'[lot_qty] <= {machine("max_lot")}', "設備の最大ロットを超えています"),
    ("moisture", "材料の水分以下", f'[moisture] <= {material("max_moisture")}', "材料の水分の上限を超えています"),
    ("thickness", "仕様の板厚の範囲", f'AND([thickness] >= {spec("min_thickness")}, [thickness] <= {spec("max_thickness")})', "仕様の板厚の範囲から外れています"),
    ("weight", "重量の公差", f'ABS([weight] - {spec("target_weight")}) <= {spec("target_weight")} * {spec("tolerance_pct")} / 100', "重量が公差から外れています"),
    # 入れ子のIF
    ("temp", "設備と材料による温度", f'''IF({machine("machine_type")} = "MOLD",
 IF({material("grade")} = "RESIN", AND([temp] >= 180, [temp] <= 245), [temp] <= 280),
 IF({machine("machine_type")} = "PRESS",
  IF({material("grade")} = "ALUMI", [temp] <= 200, IF({material("grade")} = "SUS", [temp] <= 300, [temp] <= 250)),
  IF({material("grade")} = "RESIN", [temp] <= 120, [temp] <= 600)))''', "設備と材料の組み合わせで決まる温度から外れています"),
    ("speed", "板厚による速度", f'''IF([thickness] < 1, [speed] <= 30,
 IF([thickness] < 2, [speed] <= 50,
  IF([thickness] < 4, [speed] <= 70, IF({machine("machine_type")} = "PRESS", [speed] <= 90, [speed] <= 60))))''', "板厚に対して速度が速すぎます"),
    ("inspection", "検査区分", f'''IF({spec("customer_rank")} = "S", [inspection] = "A",
 IF({material("grade")} = "SUS", [inspection] != "C",
  IF([thickness] < 1, [inspection] != "C",
   IF({spec("customer_rank")} = "A", OR([inspection] = "A", [inspection] = "B"), [inspection] != ""))))''', "顧客ランク、材料、板厚で決まる検査区分ではありません"),
    ("workers", "必要な作業者数", f'''IF({machine("machine_type")} = "WELD", [workers] >= 2,
 IF([lot_qty] > 3000, IF([setup_min] > 120, [workers] >= 3, [workers] >= 2), [workers] >= 1))''', "設備とロット数に対して作業者が足りません"),
    ("setup_min", "設備ごとの段取り時間", f'''IF({machine("machine_type")} = "MOLD", [setup_min] <= 180,
 IF({machine("machine_type")} = "PRESS", IF([lot_qty] < 500, [setup_min] <= 60, [setup_min] <= 120), [setup_min] <= 90))''', "設備の段取り時間の上限を超えています"),
    ("pressure", "温度と材料による圧力", f'''IF({material("grade")} = "RESIN", IF([temp] > 220, [pressure] <= 90, [pressure] <= 110),
 IF([temp] > 200, [pressure] <= 150, IF([thickness] >= 4, [pressure] >= 20, [pressure] >= 5)))''', "温度、材料、板厚に合う圧力ではありません"),
    # 計算結果
    ("cycle_sec", "1ロットの所要時間", f'{HOURS} <= {machine("lot_hours")}', "1ロットの所要時間が、設備の上限を超えています"),
    ("cycle_sec", "1個あたりの電力", f'{machine("power_kw")} * [cycle_sec] / 3600 <= 2', "1個あたりの電力が2kWhを超えています"),
    ("yield_rate", "材料の在庫", f'{NEED_KG} <= {material("stock_kg")}', "材料の在庫が足りません"),
    ("weight", "粗利率", f"{MARGIN} >= 0.1", "粗利率が10%を下回っています"),
    ("workers", "1人あたりの生産数", "[lot_qty] / [workers] / ([lot_qty] * [cycle_sec] / 3600) >= 1", "1人1時間あたりの生産数が1個を下回っています"),
    ("end_date", "期間内に終わる時間", f"IF([end_date] = [start_date], {HOURS} <= 24, {HOURS} <= 72)", "開始日から終了日までに終わらない時間です"),
    # 合計・件数
    ("lot_qty", "設備の月の生産数", f'SUMIFS("smp_process_conditions", "lot_qty", "machine_code", [machine_code], "plan_month", [plan_month]) <= {machine("month_lot_max")}', "設備の月の生産数の上限を超えています"),
    ("machine_code", "設備の月の件数", f'COUNTIFS("smp_process_conditions", "machine_code", [machine_code], "plan_month", [plan_month]) <= {machine("month_orders")}', "設備の月の件数の上限を超えています"),
    ("start_date", "同じ日の重複", 'COUNTIFS("smp_process_conditions", "spec_code", [spec_code], "machine_code", [machine_code], "start_date", [start_date]) <= 1', "同じ仕様、設備、開始日の条件がすでにあります"),
]
DRAFT_RULES = [
    ("moisture", "乾燥が必要な材料（作成中の例）", f'IF({material("grade")} = "RESIN", IF([temp] > 200, [moisture] <= 0.05, [moisture] <= 0.08), [moisture] <= 1)', "成形前の乾燥が足りません"),
    ("temp", "省エネの目安（作成中の例）", f'[temp] <= {machine("max_temp")} * 0.9', "設備の最大温度の90%を超えています"),
]




def long_rules() -> list[tuple[str, str, str, str]]:
    """かなり長い式の例。実際の条件表を、そのまま1つの式に書き下した場合を想定する。"""
    rank, grade, kind = spec("customer_rank"), material("grade"), machine("machine_type")

    # 設備と材料の組み合わせごとの速度の上限（48通りを順に調べる）。
    base = {"PRESS": 90, "MOLD": 62, "WELD": 60}
    minus = {"STEEL": 0, "ALUMI": 4, "RESIN": 8, "SUS": 12}
    speed = "[speed] <= 60"
    for equipment in reversed(MACHINE_ROWS):
        for source in reversed(MATERIAL_ROWS):
            limit = max(60, base[equipment["machine_type"]] - minus[source["grade"]])
            speed = (
                f'IF(AND([machine_code] = "{equipment["code"]}", [material_code] = "{source["code"]}"), '
                f"[speed] <= {limit},\n{speed})"
            )

    # 設備の種類、材料、板厚、顧客ランクごとの温度の上限（72通りの表）。
    limits = {
        "PRESS": {"STEEL": 250, "ALUMI": 200, "RESIN": 250, "SUS": 300},
        "MOLD": {"STEEL": 280, "ALUMI": 280, "RESIN": 245, "SUS": 280},
        "WELD": {"STEEL": 600, "ALUMI": 600, "RESIN": 120, "SUS": 600},
    }

    def by_rank(limit: int) -> str:
        return f'IF({rank} = "S", [temp] <= {limit}, IF({rank} = "A", [temp] <= {limit + 5}, [temp] <= {limit + 10}))'

    def by_thickness(limit: int) -> str:
        return f"IF([thickness] < 2, {by_rank(limit)}, {by_rank(limit + 15)})"

    def by_grade(row: dict) -> str:
        return (
            f'IF({grade} = "STEEL", {by_thickness(row["STEEL"])}, IF({grade} = "ALUMI", {by_thickness(row["ALUMI"])}, '
            f'IF({grade} = "RESIN", {by_thickness(row["RESIN"])}, {by_thickness(row["SUS"])})))'
        )

    table = (
        f'IF({kind} = "PRESS", {by_grade(limits["PRESS"])}, IF({kind} = "MOLD", {by_grade(limits["MOLD"])}, '
        f'{by_grade(limits["WELD"])}))'
    )

    # 禁止する組み合わせ（1つでも当てはまれば入力できない）。
    forbidden = [
        f'NOT(AND([machine_code] = "{equipment["code"]}", [material_code] = "{source["code"]}", [temp] > {320 + index * 5}, [pressure] > {100 + index}))'
        for index, (equipment, source) in enumerate(
            (equipment, source) for equipment in MACHINE_ROWS for source in MATERIAL_ROWS
        )
    ]

    # 段取り、加工、検査、片付けの時間を、条件ごとの係数で積み上げる。
    hours = " + ".join([
        f'[setup_min] / 60 * IF({kind} = "MOLD", 1.3, IF({kind} = "WELD", 1.15, 1))',
        f'[lot_qty] * [cycle_sec] / 3600 * IF({grade} = "SUS", 1.2, IF({grade} = "RESIN", 0.95, IF({grade} = "ALUMI", 1.05, 1)))',
        '[lot_qty] / 1000 * IF([inspection] = "A", 2.5, IF([inspection] = "B", 1, 0.2))',
        f'IF({rank} = "S", 1.5, IF({rank} = "A", 0.8, 0.3))',
        "IF([thickness] >= 4, 0.5, IF([thickness] >= 2, 0.3, 0.1)) * [lot_qty] / 500",
        "IF([lot_qty] > 3000, 2, IF([lot_qty] > 1000, 1, 0.5))",
        "IF([moisture] > 0.05, 1.5, IF([moisture] > 0.02, 0.5, 0))",
        "[lot_qty] * (1 - [yield_rate]) * [cycle_sec] / 3600",
    ])
    capacity = f'{machine("lot_hours")} * IF([workers] >= 4, 1.8, IF([workers] >= 2, 1.5, 1.3))'

    # 材料、労務、電力、段取り、検査、不良、管理費を積み上げた原価で、粗利を調べる。
    cost = " + ".join([
        f"{MATERIAL_COST}",
        f'[weight] / 1000 * (1 / [yield_rate] - 1) * {material("price")} * IF({grade} = "RESIN", 0.6, IF({grade} = "ALUMI", 0.3, 0.8))',
        LABOR_COST,
        f'[cycle_sec] / 3600 * {machine("power_kw")} * IF({kind} = "MOLD", 26, IF({kind} = "WELD", 28, 24.8))',
        "[setup_min] / 60 * [workers] * 2800 / [lot_qty]",
        'IF([inspection] = "A", 12, IF([inspection] = "B", 4, 0.5))',
        f'{spec("price")} * (1 - [yield_rate]) * 0.1',
        f'{spec("price")} * IF({rank} = "S", 0.03, IF({rank} = "A", 0.05, 0.08))',
    ])
    return [
        ("speed", "【長い式】設備×材料の速度表", speed, "設備と材料の組み合わせで決まる速度の上限を超えています"),
        ("temp", "【長い式】温度の条件表", table, "設備、材料、板厚、顧客ランクの条件表の温度を超えています"),
        ("pressure", "【長い式】禁止する組み合わせ", "AND(\n  " + ",\n  ".join(forbidden) + ")", "禁止されている設備、材料、温度、圧力の組み合わせです"),
        ("lot_qty", "【長い式】作業時間の積み上げ", f"IF([yield_rate] <= 0, [yield_rate] <= 0,\n{hours}\n<= {capacity})", "積み上げた作業時間が、設備の能力を超えています"),
        ("weight", "【長い式】原価の積み上げ", f"IF(OR([yield_rate] <= 0, [lot_qty] <= 0), [lot_qty] <= 0,\n{spec('price')} - ({cost})\n>= {spec('price')} * 0.02)", "積み上げた原価では、利益が残りません"),
    ]


def rules() -> list[tuple[str, str, bool, dict]]:
    return [
        ("smp_process_conditions", target, active, {
            "kind": "formula", "name": name, "expression": expression, "message": message,
        })
        for items, active in ((ACTIVE_RULES, True), (long_rules(), True), (DRAFT_RULES, False))
        for target, name, expression, message in items
    ]


def evaluator(rows: list[dict]):
    """1行だけで判定できるルールを満たすかを調べる関数。"""
    tables = {
        "smp_machines": {row["code"]: row for row in MACHINE_ROWS},
        "smp_materials": {row["code"]: row for row in MATERIAL_ROWS},
        "smp_product_specs": {row["code"]: row for row in SPEC_ROWS},
    }
    numeric = {
        (table.name, column.name)
        for table in TABLES for column in table.columns if isinstance(column.type, (Numeric, Integer))
    }

    def lookup(table, _key, value, result):
        found = tables[table].get(value, {}).get(result)
        return Decimal(str(found)) if (table, result) in numeric and found is not None else found

    formulas = [parse_formula(expression) for _, _, expression, _ in ACTIVE_RULES]
    single = [formula for formula in formulas if not aggregate_specs(formula)]

    def passes(row: dict) -> bool:
        if any((row["spec_code"], row["machine_code"], row["start_date"]) == (item["spec_code"], item["machine_code"], item["start_date"]) for item in rows):
            return False
        return all(check_condition(formula, row, lookup) for formula in single)

    return passes


def candidate(generator: random.Random, number: int) -> dict:
    def pick(low, high, digits=2):
        return Decimal(f"{generator.uniform(low, high):.{digits}f}")

    item = generator.choice(SPEC_ROWS)
    equipment = generator.choice(MACHINE_ROWS)
    source = generator.choice(MATERIAL_ROWS)
    month = date(2026, 9 + generator.randrange(3), 1)
    start = month + timedelta(days=generator.randrange(25))
    target = float(item["target_weight"])
    margin = target * float(item["tolerance_pct"]) / 100
    return {
        "code": f"PC-{number:04d}", "spec_code": item["code"], "machine_code": equipment["code"],
        "material_code": source["code"], "plan_month": month, "start_date": start,
        "end_date": start + timedelta(days=generator.randrange(1, 4)),
        "lot_qty": generator.randrange(max(equipment["min_lot"], 50), 1600, 10), "cycle_sec": pick(8, 70),
        "setup_min": Decimal(generator.randrange(10, 90, 5)), "workers": generator.randrange(1, 5),
        "temp": pick(equipment["min_temp"] + 5, min(equipment["max_temp"], 300)),
        "pressure": pick(20, equipment["max_pressure"]), "speed": pick(5, 60),
        "weight": pick(target - margin, target + margin),
        "thickness": pick(float(item["min_thickness"]), float(item["max_thickness"])),
        "moisture": pick(0.01, 0.09, 3), "yield_rate": pick(0.85, 0.99, 4),
        "inspection": generator.choice(["A", "B", "C"]), "remarks": None,
    }


# 意図して違反させる行。1行ごとに、外す項目を変える。
BROKEN = [
    {"temp": Decimal("900")}, {"pressure": Decimal("400")}, {"speed": Decimal("150")}, {"lot_qty": 5},
    {"lot_qty": 9000}, {"moisture": Decimal("0.900")}, {"thickness": Decimal("9.90")}, {"weight": Decimal("5000")},
    {"cycle_sec": Decimal("590")}, {"yield_rate": Decimal("0.5000")}, {"workers": 12}, {"inspection": ""},
    {"setup_min": Decimal("470")}, {"end_date": date(2026, 1, 1)},
    {"temp": Decimal("700"), "speed": Decimal("120"), "workers": 0},
]


def condition_rows() -> list[dict]:
    generator = random.Random(SEED)
    rows: list[dict] = []
    passes = evaluator(rows)
    while len(rows) < VALID_ROWS + len(BROKEN):
        row = candidate(generator, len(rows) + 1)
        if not passes(row):
            continue
        position = len(rows) - VALID_ROWS
        if position >= 0:
            row |= BROKEN[position] | {"remarks": "違反の例: " + "、".join(BROKEN[position])}
        rows.append(row)
    return rows


def column(name, label, data_type="numeric", description="", **values):
    return {"physical_column_name": name, "logical_column_name": label, "data_type": data_type, "description": description} | values


def calculated(name, label, formula, data_type="numeric", description=""):
    return column(name, label, data_type, description, column_kind="calculated", calculation_formula=formula)


def reference(table):
    return {"is_nullable": False, "is_foreign_key": True, "foreign_table_name": table, "foreign_column_name": "code"}


KEY = column("id", "ID", "bigint", "行を区別する番号。", is_primary_key=True, is_unique=True, is_nullable=False)
REQUIRED = {"is_nullable": False}
CODE = {"is_unique": True, "is_nullable": False}
VERDICT = f'''IF(OR([lot_qty] <= 0, [yield_rate] <= 0), "入力を確認",
IF(ABS([weight] - {spec("target_weight")}) > {spec("target_weight")} * {spec("tolerance_pct")} / 100, "重量NG",
IF([temp] > {machine("max_temp")}, "温度NG",
IF({HOURS} > {machine("lot_hours")}, "時間NG",
IF({NEED_KG} > {material("stock_kg")}, "在庫NG",
IF({MARGIN} < 0.1, "採算NG",
IF({MARGIN} < 0.3, "採算注意", IF({spec("customer_rank")} = "S", "OK（重点）", "OK"))))))))'''
DEFINITIONS = {
    "smp_machines": ("【サンプル】製造設備", "製造条件の制約に使う、設備ごとの上限と下限。", [
        KEY, column("code", "設備コード", "varchar", **CODE), column("name", "設備名", "varchar", **REQUIRED),
        column("machine_type", "種類", "varchar", **REQUIRED, choices=[("PRESS", "プレス"), ("MOLD", "成形"), ("WELD", "溶接")]),
        column("min_temp", "最低温度"), column("max_temp", "最高温度"), column("max_pressure", "最大圧力"),
        column("max_speed", "最大速度"), column("min_lot", "最小ロット", "integer"), column("max_lot", "最大ロット", "integer"),
        column("power_kw", "電力(kW)"), column("lot_hours", "1ロットの上限(h)"),
        column("month_lot_max", "月の生産数の上限", "integer"), column("month_orders", "月の件数の上限", "integer"),
    ]),
    "smp_materials": ("【サンプル】材料特性", "製造条件の制約に使う、材料ごとの特性と在庫。", [
        KEY, column("code", "材料コード", "varchar", **CODE), column("name", "材料名", "varchar", **REQUIRED),
        column("grade", "種類", "varchar", **REQUIRED, choices=[("STEEL", "鋼"), ("ALUMI", "アルミ"), ("RESIN", "樹脂"), ("SUS", "ステンレス")]),
        column("melt_temp", "溶ける温度"), column("max_moisture", "水分の上限(%)"), column("price", "単価(円/kg)"),
        column("stock_kg", "在庫(kg)"),
    ]),
    "smp_product_specs": ("【サンプル】製品仕様", "製造条件の制約に使う、製品ごとの仕様。", [
        KEY, column("code", "仕様コード", "varchar", **CODE), column("name", "製品名", "varchar", **REQUIRED),
        column("customer_rank", "顧客ランク", "varchar", **REQUIRED, choices=[("S", "最重要"), ("A", "重要"), ("B", "標準")]),
        column("target_weight", "重量の目標(g)"), column("tolerance_pct", "公差(%)"),
        column("min_thickness", "板厚の下限"), column("max_thickness", "板厚の上限"), column("price", "販売単価"),
    ]),
    "smp_process_conditions": ("【サンプル】製造条件（制約が多い例）", "多くの計算式で入力を制限する例。", [
        KEY, column("code", "条件コード", "varchar", **CODE),
        column("spec_code", "仕様コード", "varchar", **reference("smp_product_specs")),
        column("machine_code", "設備コード", "varchar", **reference("smp_machines")),
        column("material_code", "材料コード", "varchar", **reference("smp_materials")),
        column("plan_month", "計画月", "date", "月の1日で入力する。", **REQUIRED),
        column("start_date", "開始日", "date"), column("end_date", "終了日", "date"),
        column("lot_qty", "ロット数", "integer"), column("cycle_sec", "サイクル時間(秒)"), column("setup_min", "段取り時間(分)"),
        column("workers", "作業者数", "integer"), column("temp", "温度"), column("pressure", "圧力"), column("speed", "速度"),
        column("weight", "重量(g)"), column("thickness", "板厚(mm)"), column("moisture", "水分(%)"), column("yield_rate", "歩留"),
        column("inspection", "検査区分", "varchar", choices=[("A", "全数"), ("B", "抜取"), ("C", "省略")]),
        calculated("hours", "所要時間(h)", f"ROUND({HOURS}, 2)"),
        calculated("need_kg", "材料の必要量(kg)", f"ROUND({NEED_KG}, 1)"),
        calculated("energy", "1個の電力(kWh)", f'ROUND({machine("power_kw")} * [cycle_sec] / 3600, 3)'),
        calculated("material_cost", "1個の材料費", f"ROUND({MATERIAL_COST}, 1)"),
        calculated("margin", "粗利率(%)", f"ROUND({MARGIN} * 100, 1)"),
        calculated("verdict", "総合判定", VERDICT, "varchar", "入れ子のIFによる判定の例。"),
        column("remarks", "備考", "varchar"),
    ]),
}
VIEWER_PERMISSIONS = {
    "smp_machines": (False, [], []),
    "smp_materials": (False, [], []),
    "smp_product_specs": (False, [], []),
    "smp_process_conditions": (True, [], [
        name for name in (item.name for item in CONDITIONS.columns) if name not in {"id", "version"}
    ]),
}


def table_rows() -> list[list[dict]]:
    return [MACHINE_ROWS, MATERIAL_ROWS, SPEC_ROWS, condition_rows()]
