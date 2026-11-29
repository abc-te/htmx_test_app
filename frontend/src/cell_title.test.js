import assert from "node:assert/strict";
import test from "node:test";

import { cellTitle } from "./cell_title.js";


test("long values are shown in full before the description", () => {
  const value = "A 重点管理 / 15日ごと / 担当: 第一製造課";
  assert.equal(cellTitle({ description: "点検の目安" }, value), `${value}\n点検の目安`);
  assert.equal(cellTitle({}, value), value);
  assert.equal(cellTitle({}, 12345678901234), "12345678901234");
});


test("short and blank values show only the description", () => {
  assert.equal(cellTitle({ description: "説明" }, "短い"), "説明");
  [null, undefined, "", 0, false].forEach((value) => assert.equal(cellTitle({}, value), undefined));
});


test("options show the label and the value", () => {
  const column = { options: [{ value: "DEP-111", label: "第一製造課" }] };
  assert.equal(cellTitle(column, "DEP-111"), "第一製造課（DEP-111）");
});


test("errors and violations come first", () => {
  assert.equal(cellTitle({ description: "説明" }, "x", "必須項目です。"), "必須項目です。\n説明");
  assert.equal(cellTitle({}, "x", undefined, "上限を超えています"), "入力ルールに違反しています: 上限を超えています");
});
