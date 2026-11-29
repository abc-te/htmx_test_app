// 入力エラーを、行ごと、画面の列の順にまとめる。
export const groupErrors = (errors, columns) => {
  const order = new Map(columns.map((column, index) => [column.name, index]));
  const rows = new Map();
  Object.entries(errors).forEach(([key, text]) => {
    if (!text) return;
    const separator = key.indexOf(":");
    const rowIndex = Number(key.slice(0, separator));
    const name = key.slice(separator + 1);
    const columnIndex = order.get(name) ?? -1;
    const items = rows.get(rowIndex) || [];
    items.push({ name, columnIndex, label: columns[columnIndex]?.label || name, text });
    rows.set(rowIndex, items);
  });
  return [...rows]
    .sort(([left], [right]) => left - right)
    .map(([rowIndex, items]) => ({ rowIndex, items: items.sort((left, right) => left.columnIndex - right.columnIndex) }));
};

export const countErrors = (groups) => groups.reduce((count, group) => count + group.items.length, 0);
