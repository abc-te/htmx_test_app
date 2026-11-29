import { changedValues } from "./merge.js";

const isBlank = (value) => value === null || value === undefined || value === "";
const indexOf = (key) => Number(key.split(":")[0]);
const nameOf = (key) => key.slice(key.indexOf(":") + 1);

// サーバーでの判定に送る行。新しい行は入力済みの列だけ、今ある行は変更した列だけを送る。
export const validationItem = (row, columns, primaryKeys) => row.__new
  ? { key: null, values: Object.fromEntries(columns.filter((column) => column.editable && !isBlank(row[column.name])).map((column) => [column.name, row[column.name]])) }
  : { key: Object.fromEntries(primaryKeys.map((name) => [name, row[name]])), values: changedValues(row.__base || row, row, columns) };

// 判定した行のエラーを置き換える。新しい行の空欄のエラー（保存時の必須）は、判定では分からないため残す。
export const replaceErrors = (current, targets, results) => {
  const rows = new Map(targets);
  const kept = Object.entries(current).filter(([key, text]) => {
    const row = rows.get(indexOf(key));
    if (!row) return true;
    return Boolean(text) && row.__new && isBlank(row[nameOf(key)]);
  });
  const found = targets.flatMap(([index], order) => Object.entries(results[order] || {}).map(([name, text]) => [`${index}:${name}`, text]));
  return Object.fromEntries([...kept, ...found]);
};

const failedRows = (errors) => new Set(Object.entries(errors).filter(([, text]) => text).map(([key]) => indexOf(key)));

// 他の利用者の変更で、入力中の行の判定がどう変わったか。
export const describeRecheck = (before, after) => {
  const previous = failedRows(before);
  const next = failedRows(after);
  const added = [...next].filter((index) => !previous.has(index)).length;
  const cleared = [...previous].filter((index) => !next.has(index)).length;
  return [
    added && `入力中の${added}行が、条件に合わなくなりました。`,
    cleared && `入力中の${cleared}行のエラーがなくなりました。`,
  ].filter(Boolean).join("");
};
