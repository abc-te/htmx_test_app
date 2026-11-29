const isBlank = (value) => value === null || value === undefined || value === "";

// 入力欄の値は文字列になるため、列の型に合わせて同じ値かどうかを判定する。
export const sameValue = (left, right, type) => {
  if (isBlank(left) || isBlank(right)) return isBlank(left) && isBlank(right);
  if (type === "number" || type === "integer") return Number(left) === Number(right);
  return String(left) === String(right);
};

// 読み込んだ時点の行（base）から、自分が変更した項目だけを取り出す。
export const changedValues = (base, row, columns) => Object.fromEntries(
  columns
    .filter((column) => column.editable && !sameValue(base[column.name], row[column.name], column.type))
    .map((column) => [column.name, row[column.name]])
);

// 最新の行に自分の変更を重ねる。双方が異なる値へ変更した項目は競合として返す。
export const mergeRow = (base, row, latest, columns) => {
  const mine = changedValues(base, row, columns);
  const conflicts = {};
  columns.forEach(({ name, type }) => {
    if (!(name in mine)) return;
    const changedByOther = !sameValue(base[name], latest[name], type);
    if (changedByOther && !sameValue(mine[name], latest[name], type)) {
      conflicts[name] = { mine: mine[name], latest: latest[name] };
    }
  });
  return { row: { ...latest, ...mine, __base: latest }, conflicts };
};

export const resolveConflict = (conflicts, name) => {
  const rest = { ...conflicts };
  delete rest[name];
  return Object.keys(rest).length ? rest : undefined;
};
