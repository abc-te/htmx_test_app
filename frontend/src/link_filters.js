// URLの row を列フィルターにする。値だけなら一致、{ operator, value, value_to } ならその条件で探す。
export function linkFilters(row) {
  return Object.fromEntries(Object.entries(row).map(([name, value]) => [
    name,
    value !== null && typeof value === "object"
      ? { operator: String(value.operator || "equals"), value: String(value.value ?? ""), value_to: String(value.value_to ?? "") }
      : { operator: "equals", value: String(value), value_to: "" },
  ]));
}
