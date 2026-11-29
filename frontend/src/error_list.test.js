import assert from "node:assert/strict";
import test from "node:test";

import { countErrors, groupErrors } from "./error_list.js";


const columns = [{ name: "lot", label: "ロット数" }, { name: "temp", label: "温度" }];


test("errors are grouped by row in the order of the columns", () => {
  const groups = groupErrors({ "10:temp": "高い", "2:temp": "高い", "2:lot": "多い", "3:lot": undefined }, columns);
  assert.deepEqual(groups.map((group) => [group.rowIndex, group.items.map((item) => `${item.label}:${item.text}`)]), [
    [2, ["ロット数:多い", "温度:高い"]], [10, ["温度:高い"]],
  ]);
  assert.equal(groups[0].items[1].columnIndex, 1);
  assert.equal(countErrors(groups), 3);
});


test("columns that are not shown use their names", () => {
  assert.deepEqual(groupErrors({ "0:a:b": "x" }, columns)[0].items[0], { name: "a:b", columnIndex: -1, label: "a:b", text: "x" });
  assert.deepEqual(groupErrors({}, columns), []);
  assert.equal(countErrors([]), 0);
});
