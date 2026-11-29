import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

import { evaluateFormula } from "./formula.js";


const context = vm.createContext({});
vm.runInContext(readFileSync(new URL("../../app/static/js/formula_format.js", import.meta.url), "utf8"), context);
const { formatFormula } = context;
const cases = JSON.parse(readFileSync(new URL("../../tests/formula_cases.json", import.meta.url), "utf8"));
const compact = (text) => text.replace(/\s+/g, "");


test("formatting does not change the meaning of formulas", () => {
  cases.filter((item) => !item.error).forEach(({ formula, values = {}, types = {}, lookups = {}, expected }) => {
    assert.equal(evaluateFormula(formatFormula(formula), values, types, lookups), expected, formula);
  });
});


test("long formulas are broken at nested arguments", () => {
  const source = `IF([a]="MACHINE",IF([b]>=3,"${"長い文".repeat(10)}","${"別の文".repeat(10)}"),IF([c]=1,"x, (y)","${"z".repeat(40)}"))`;
  const formatted = formatFormula(source);
  assert.equal(compact(formatted), compact(source));
  assert.deepEqual(formatted.split("\n").map((line) => line.match(/^ */)[0].length), [0, 2, 2, 0]);
  assert.equal(formatFormula(formatted), formatted);
  assert.ok(formatted.includes('"x, (y)"'));
});


test("a chain of IF is listed without growing indents", () => {
  const source = `${Array.from({ length: 30 }, (_, index) => `IF(AND([machine_code]="M${index}",[material_code]="T${index}"),[speed]<=${index},`).join("")}[speed]<=0${")".repeat(30)}`;
  const formatted = formatFormula(source);
  assert.equal(compact(formatted), compact(source));
  assert.equal(formatted.split("\n").length, 30);
  assert.ok(formatted.split("\n").every((line) => line.startsWith("IF(AND(")));
  assert.equal(formatFormula(formatted), formatted);
});


test("short or unreadable formulas are kept", () => {
  assert.equal(formatFormula("[a]>=1"), "[a] >= 1");
  ["IF([a] >", "IF((", "", "'x'"].forEach((text) => assert.equal(typeof formatFormula(text), "string"));
  assert.equal(formatFormula("IF((("), "IF(((");
});
