import assert from "node:assert/strict";
import test from "node:test";

import { impactLines, impactQuestion } from "./impact.js";
import { describeRecheck, replaceErrors, validationItem } from "./validation.js";


const columns = [{ name: "id" }, { name: "code", editable: true, type: "text" }, { name: "qty", editable: true, type: "integer" }];


test("only entered or changed values are sent for validation", () => {
  assert.deepEqual(validationItem({ __new: true, id: "", code: "", qty: 0 }, columns, ["id"]), { key: null, values: { qty: 0 } });
  const base = { id: 1, code: "A", qty: 5 };
  assert.deepEqual(validationItem({ ...base, qty: "6", __base: base }, columns, ["id"]), { key: { id: 1 }, values: { qty: "6" } });
});


test("errors are replaced only for judged rows and required errors of new rows are kept", () => {
  const current = { "0:code": "必須項目です。", "0:qty": "古い", "1:qty": "他の行", "2:qty": "古い", "2:code": undefined };
  const targets = [[0, { __new: true, code: "", qty: 3 }], [2, { code: "B", qty: 4 }]];
  assert.deepEqual(replaceErrors(current, targets, [{}, { qty: "上限を超えています" }]), {
    "0:code": "必須項目です。", "1:qty": "他の行", "2:qty": "上限を超えています",
  });
});


test("changes in the judgement are described", () => {
  assert.equal(describeRecheck({}, { "0:a": "x", "0:b": "x", "3:a": "x" }), "入力中の2行が、条件に合わなくなりました。");
  assert.equal(describeRecheck({ "1:a": "x" }, { "1:a": undefined }), "入力中の1行のエラーがなくなりました。");
  assert.equal(describeRecheck({ "1:a": "x" }, { "1:b": "y" }), "");
  assert.equal(describeRecheck({ "1:a": "x" }, { "2:a": "y" }), "入力中の1行が、条件に合わなくなりました。入力中の1行のエラーがなくなりました。");
});


test("impact is described without hidden details", () => {
  const entries = [
    { table: "配分", rule: "上限", count: 5, samples: ["1", "2", "3"] },
    { table: "発注", rule: "在庫", count: 1, samples: ["9"] },
    { table: "大", rule: "r", too_many: true, count: null, samples: [] },
    { hidden: true },
  ];
  assert.deepEqual(impactLines(entries), [
    "配分「上限」: 5行（1 / 2 / 3 ほか）", "発注「在庫」: 1行（9）",
    "大「r」: 関係する行が多いため、件数は調べていません。", "見る権限のない表にも、合わなくなる行があります。",
  ]);
  assert.ok(impactQuestion(entries).includes("保存しますか？"));
  assert.deepEqual(impactLines(), []);
});
