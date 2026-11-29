import assert from "node:assert/strict";
import test from "node:test";
import { linkFilters } from "./link_filters.js";
import "../../app/static/js/trends.js";

test("値だけの指定は一致で探す", () => {
  assert.deepEqual(linkFilters({ id: 3 }), { id: { operator: "equals", value: "3", value_to: "" } });
});

test("条件の指定はそのまま使う", () => {
  assert.deepEqual(
    linkFilters({ day: { operator: "between", value: "2026-05-01", value_to: "2026-05-31" }, note: { operator: "empty" } }),
    {
      day: { operator: "between", value: "2026-05-01", value_to: "2026-05-31" },
      note: { operator: "empty", value: "", value_to: "" },
    },
  );
});

test("推移のグラフは、値のない月で線を切る", () => {
  assert.deepEqual(globalThis.trendChart.segments([1, 2, null, null, 3]), [[0, 1], [4]]);
  assert.deepEqual(globalThis.trendChart.segments([null, 1, null]), [[1]]);
});

test("推移のグラフの目盛りは、値を含む切りのよい数になる", () => {
  for (const [low, high] of [[0.45, 0.62], [5, 5], [-3, 8], [1200, 98000], [0.00001, 0.00003]]) {
    const scale = globalThis.trendChart.ticks(low, high);
    assert.ok(scale[0] <= low && scale.at(-1) >= high && scale.length >= 2 && scale.length <= 8, String([low, high, scale]));
  }
});

test("標準の線は、値の変わる月の間で段になる", () => {
  const x = (index) => 10 + index * 10;
  assert.deepEqual(globalThis.trendChart.steps([2, 3, null, 4], x, 10, 40), [
    [[10, 2], [15, 2], [15, 3], [25, 3]], [[35, 4], [40, 4]],
  ]);
  assert.deepEqual(globalThis.trendChart.steps([5], () => 25, 10, 40), [[[10, 5], [40, 5]]]);
  assert.deepEqual(globalThis.trendChart.steps([null, null], x, 10, 40), []);
});
