import assert from "node:assert/strict";
import test from "node:test";

import { changedValues, mergeRow, resolveConflict } from "./merge.js";

const columns = [
  { name: "id", type: "integer", editable: false },
  { name: "name", type: "text", editable: true },
  { name: "place", type: "text", editable: true },
  { name: "price", type: "number", editable: true },
  { name: "label", type: "text", calculated: true, editable: false },
];
const base = { id: 1, name: "A", place: null, price: "1.50", label: "x", version: 1 };


test("only edited values are sent", () => {
  assert.deepEqual(changedValues(base, { ...base, place: "", price: "1.5", label: "y" }, columns), {});
  assert.deepEqual(changedValues(base, { ...base, name: "B", place: "工場" }, columns), { name: "B", place: "工場" });
  assert.deepEqual(changedValues(base, { ...base, price: "" }, columns), { price: "" });
});


test("changes to different columns are merged", () => {
  const latest = { ...base, place: "倉庫", version: 2 };
  const { row, conflicts } = mergeRow(base, { ...base, name: "B" }, latest, columns);
  assert.deepEqual(conflicts, {});
  assert.equal(row.name, "B");
  assert.equal(row.place, "倉庫");
  assert.equal(row.__base, latest);
  assert.deepEqual(changedValues(row.__base, row, columns), { name: "B" });
});


test("different changes to the same column conflict, and other edits are kept", () => {
  const latest = { ...base, name: "C", version: 2 };
  const { row, conflicts } = mergeRow(base, { ...base, name: "B", place: "工場" }, latest, columns);
  assert.deepEqual(conflicts, { name: { mine: "B", latest: "C" } });
  assert.equal(row.place, "工場");
  assert.equal(resolveConflict(conflicts, "name"), undefined);
});


test("the same change on both sides is not a conflict", () => {
  const latest = { ...base, price: "2.00", version: 2 };
  const { row, conflicts } = mergeRow(base, { ...base, price: "2" }, latest, columns);
  assert.deepEqual(conflicts, {});
  assert.deepEqual(changedValues(row.__base, row, columns), {});
});


test("clearing a value that another user changed is a conflict", () => {
  const { conflicts } = mergeRow(base, { ...base, name: "" }, { ...base, name: "C", version: 2 }, columns);
  assert.deepEqual(conflicts, { name: { mine: "", latest: "C" } });
});
