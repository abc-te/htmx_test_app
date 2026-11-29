import { useState } from "react";
import { cellTitle } from "./cell_title";

const displayValue = (value) => value === null || value === undefined ? "" : String(value);

export function Cell({ column, value, disabled, error, violation, onChange, onPaste, inputRef, onKeyDown }) {
  const title = cellTitle(column, value, error, violation);
  if (column.options?.length) {
    return <select ref={inputRef} value={displayValue(value)} disabled={disabled} onChange={(event) => onChange(event.target.value)}
      onPaste={onPaste} onKeyDown={onKeyDown} className={error ? "invalid" : ""} title={title}>
      {column.nullable && <option value="">—</option>}
      {column.options.map((option) => <option key={option.value} value={option.value}>{option.label}（{option.value}）</option>)}
    </select>;
  }
  if (column.type === "boolean") {
    return <select ref={inputRef} value={value === null || value === undefined ? "" : String(value)} disabled={disabled}
      onChange={(event) => onChange(event.target.value === "" ? null : event.target.value === "true")}
      onPaste={onPaste} onKeyDown={onKeyDown} className={error ? "invalid" : ""} title={title}>
      <option value="">—</option><option value="true">はい</option><option value="false">いいえ</option>
    </select>;
  }
  const type = column.input_format?.toLowerCase() === "email" ? "email" : column.type === "date" ? "date" : column.type === "datetime" ? "datetime-local" : column.type === "number" || column.type === "integer" ? "number" : "text";
  return <input ref={inputRef} type={type} value={displayValue(value)} disabled={disabled}
    maxLength={column.max_length || undefined} aria-label={column.label} aria-invalid={Boolean(error)}
    title={title} className={error ? "invalid" : ""}
    onChange={(event) => onChange(event.target.value)} onPaste={onPaste} onKeyDown={onKeyDown} />;
}

const conflictText = (column, value) => {
  const option = column.options?.find((item) => String(item.value) === String(value));
  if (option) return option.label || String(option.value);
  if (value === null || value === undefined || value === "") return "（空欄）";
  if (column.type === "boolean") return String(value) === "true" ? "はい" : "いいえ";
  return String(value);
};

export function ConflictCell({ column, conflict, onChoose }) {
  const mine = conflictText(column, conflict.mine);
  const latest = conflictText(column, conflict.latest);
  return <div className="conflict-cell" role="group" aria-label={`${column.label}の競合`}>
    <button type="button" title={`自分の値: ${mine}`} onClick={() => onChoose(conflict.mine)}><b>自分</b>{mine}</button>
    <button type="button" title={`最新の値: ${latest}`} onClick={() => onChoose(conflict.latest)}><b>最新</b>{latest}</button>
  </div>;
}

const FILTER_OPERATOR_LABELS = {
  contains: "含む", starts_with: "前方一致", equals: "等しい", gte: "以上／以後",
  lte: "以下／以前", between: "範囲", empty: "空欄", not_empty: "空欄でない",
};

const filterOperators = (column) => {
  if (column.type === "boolean") return ["equals", "empty", "not_empty"];
  if (["number", "integer", "date", "datetime"].includes(column.type)) return ["equals", "gte", "lte", "between", "empty", "not_empty"];
  return ["contains", "starts_with", "equals", "empty", "not_empty"];
};

const defaultFilter = (column) => ({
  operator: column.type === "boolean" ? "equals" : ["number", "integer", "date", "datetime"].includes(column.type) ? "equals" : "contains",
  value: column.type === "boolean" ? "true" : "",
  value_to: "",
});

export function ColumnFilterPanel({ column, initial, onApply, onClear, onClose }) {
  const [draft, setDraft] = useState(initial || defaultFilter(column));
  const needsValue = !["empty", "not_empty"].includes(draft.operator);
  const needsSecondValue = draft.operator === "between";
  const inputType = column.type === "date" ? "date" : column.type === "datetime" ? "datetime-local" : ["number", "integer"].includes(column.type) ? "number" : "text";
  const valid = !needsValue || (draft.value !== "" && (!needsSecondValue || draft.value_to !== ""));
  return <div className="column-filter-panel" role="dialog" aria-label={`${column.label}のフィルター`} onClick={(event) => event.stopPropagation()}>
    <strong>{column.label}</strong>
    <select value={draft.operator} onChange={(event) => setDraft((current) => ({ ...current, operator: event.target.value }))}>
      {filterOperators(column).map((operator) => <option key={operator} value={operator}>{FILTER_OPERATOR_LABELS[operator]}</option>)}
    </select>
    {needsValue && (column.type === "boolean"
      ? <select value={draft.value} onChange={(event) => setDraft((current) => ({ ...current, value: event.target.value }))}><option value="true">はい</option><option value="false">いいえ</option></select>
      : <input autoFocus type={inputType} value={draft.value} onChange={(event) => setDraft((current) => ({ ...current, value: event.target.value }))} placeholder="値を入力" />)}
    {needsSecondValue && <input type={inputType} value={draft.value_to} onChange={(event) => setDraft((current) => ({ ...current, value_to: event.target.value }))} placeholder="上限を入力" />}
    <div className="column-filter-actions"><button type="button" onClick={onClose}>閉じる</button>{initial && <button type="button" className="filter-clear" onClick={onClear}>解除</button>}<button type="button" className="primary" disabled={!valid} onClick={() => onApply(draft)}>適用</button></div>
  </div>;
}

export const filterDescription = (filter, column) => {
  const operator = FILTER_OPERATOR_LABELS[filter.operator] || filter.operator;
  if (["empty", "not_empty"].includes(filter.operator)) return operator;
  if (filter.operator === "between") return `${filter.value}～${filter.value_to}`;
  if (column?.type === "boolean" && filter.value === "true") return `${operator}: はい`;
  if (column?.type === "boolean" && filter.value === "false") return `${operator}: いいえ`;
  return `${operator}: ${filter.value}`;
};
