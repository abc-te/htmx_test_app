import assert from "node:assert/strict";
import test from "node:test";

import { askCorrection, correctionLines } from "./impact.js";

const correction = { from: "2026-04-01", rows: [{ table: "実績", count: 3 }] };

test("訂正の影響を示す", () => {
  assert.deepEqual(correctionLines(correction), ["2026-04-01 以降の過去の計算と判定が変わります。", "実績: 最大3行に影響します。"]);
  assert.equal(correctionLines({ ...correction, rows: [] }).length, 1);
});

test("理由が空なら取りやめる", () => {
  let shown = "";
  assert.equal(askCorrection(correction, "過去の変更です。", (text) => { shown = text; return " 入力ミス "; }), "入力ミス");
  assert.match(shown, /過去の変更です。\n・2026-04-01 以降[\s\S]*理由を入力/);
  assert.equal(askCorrection(correction, "", () => "  "), null);
  assert.equal(askCorrection(correction, "", () => null), null);
});
