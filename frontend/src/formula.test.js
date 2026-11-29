import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { calculateRow, evaluateFormula } from "./formula.js";


const cases = JSON.parse(readFileSync(new URL("../../tests/formula_cases.json", import.meta.url), "utf8"));
cases.forEach(({ formula, values = {}, types = {}, lookups = {}, expected, error }) => {
  test(`shared case: ${formula} ${JSON.stringify(values)}`, () => {
    if (error) assert.throws(() => evaluateFormula(formula, values, types, lookups));
    else assert.equal(evaluateFormula(formula, values, types, lookups), expected);
  });
});


test("calculated columns use arithmetic, text, conditions, and lookups", () => {
  const columns = [
    { name: "unit_price", type: "number" },
    { name: "quantity", type: "integer" },
    { name: "amount", calculated: true, formula: "ROUND([unit_price] * [quantity] * 1.1, 0)" },
    { name: "label", calculated: true, formula: 'CONCAT([code], "：", [name])' },
    { name: "volume", calculated: true, formula: 'IF([quantity] >= 4, "多い", "少ない")' },
    { name: "department", calculated: true, formula: 'LOOKUP("m_departments", "code", [department_code], "name")' },
  ];
  const result = calculateRow(
    {
      unit_price: "125.00",
      quantity: "4",
      code: "P-01",
      name: "ポンプ",
      department_code: "DEP-100",
    },
    columns,
    { "m_departments|code|name": { "DEP-100": "製造本部" } },
  );

  assert.equal(result.amount, 550);
  assert.equal(result.label, "P-01：ポンプ");
  assert.equal(result.volume, "多い");
  assert.equal(result.department, "製造本部");
});


test("calculated columns without permission are not evaluated", () => {
  const result = calculateRow(
    { code: "D1" },
    [{ name: "department", calculated: true, restricted: true, formula: 'LOOKUP("m_departments", "code", [code], "name")' }],
    { "m_departments|code|name": { D1: "製造本部" } },
  );

  assert.equal(result.department, "（閲覧権限なし）");
});


test("invalid formulas are shown as calculation errors", () => {
  const result = calculateRow(
    { quantity: 1 },
    [{ name: "invalid", calculated: true, formula: "[quantity] / 0" }],
  );

  assert.equal(result.invalid, "#CALC!");
});


test("parsed formulas are reused without keeping results", () => {
  const source = 'IF([qty] >= 10, "多い", IF([qty] >= 5, "普通", "少ない"))';
  const run = (qty) => evaluateFormula(source, { qty }, { qty: "number" });
  assert.deepEqual([12, 7, 1, 12].map(run), ["多い", "普通", "少ない", "多い"]);
  assert.throws(() => evaluateFormula("IF([qty] >= 10,", {}));
  assert.throws(() => evaluateFormula("IF([qty] >= 10,", {}));
  for (let index = 0; index < 600; index += 1) assert.equal(evaluateFormula(`[qty] + ${index}`, { qty: 1 }, { qty: "number" }), index + 1);
  assert.equal(run(7), "普通");
});
