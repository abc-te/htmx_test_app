import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import "./styles.css";

const api = async (path, options = {}) => {
  const response = await fetch(path, {
    credentials: "same-origin",
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = body.detail;
    const error = new Error(typeof detail === "string" ? detail : detail?.message || "処理に失敗しました。");
    error.status = response.status;
    error.fields = detail?.fields || {};
    throw error;
  }
  return body;
};

const displayValue = (value) => value === null || value === undefined ? "" : String(value);

const GRID_ROW_HEIGHT = 45;
const GRID_COLUMN_WIDTH = 150;
const GRID_ROW_NUMBER_WIDTH = 46;
const GRID_ACTION_WIDTH = 125;
const GRID_ROW_OVERSCAN = 5;
const GRID_COLUMN_OVERSCAN = 2;
const GRID_PAGE_SIZE = 200;
const GRID_PAGE_CACHE_LIMIT = 12;
const GRID_PAGE_PREFETCH = 1;
const GRID_SCROLL_LOAD_DELAY = 150;
const GRID_MAX_CONCURRENT_LOADS = 2;
const GRID_POOL_RETRY_DELAY = 1000;
const DATA_BUSY_MESSAGE = "データ取得が混み合っています。少し待って自動的に再試行します。";

class FormulaParser {
  constructor(source, values, lookups = {}) {
    const pattern = /\s*(?:(\d+(?:\.\d+)?)|("(?:[^"\\]|\\.)*")|(\[[A-Za-z_][A-Za-z0-9_]*\])|(>=|<=|!=|==|=|[+\-*/><(),])|([A-Za-z_][A-Za-z0-9_]*))/gy;
    this.tokens = []; this.values = values; this.lookups = lookups;
    let position = 0;
    while (position < source.length) {
      pattern.lastIndex = position;
      const match = pattern.exec(source);
      if (!match) throw new Error("数式エラー");
      position = pattern.lastIndex;
      this.tokens.push(match[1] !== undefined ? ["number", match[1]] : match[2] !== undefined ? ["string", match[2]] : match[3] !== undefined ? ["reference", match[3].slice(1, -1)] : match[4] !== undefined ? ["operator", match[4]] : ["identifier", match[5]]);
    }
    this.tokens.push(["eof", ""]); this.index = 0;
  }
  current() { return this.tokens[this.index]; }
  accept(value) { if (this.current()[1] === value) { this.index += 1; return true; } return false; }
  parse() { const value = this.comparison(); if (this.current()[0] !== "eof") throw new Error("数式エラー"); return value; }
  comparison() {
    let left = this.additive();
    while (["=", "==", "!=", ">", ">=", "<", "<="].includes(this.current()[1])) {
      const op = this.current()[1]; this.index += 1; const right = this.additive();
      left = op === "=" || op === "==" ? left === right : op === "!=" ? left !== right : op === ">" ? left > right : op === ">=" ? left >= right : op === "<" ? left < right : left <= right;
    }
    return left;
  }
  additive() { let value = this.multiplicative(); while (["+", "-"].includes(this.current()[1])) { const op = this.current()[1]; this.index += 1; const right = this.multiplicative(); value = op === "+" ? this.number(value) + this.number(right) : this.number(value) - this.number(right); } return value; }
  multiplicative() { let value = this.unary(); while (["*", "/"].includes(this.current()[1])) { const op = this.current()[1]; this.index += 1; const right = this.number(this.unary()); if (op === "/" && right === 0) throw new Error("0除算"); value = op === "*" ? this.number(value) * right : this.number(value) / right; } return value; }
  unary() { if (this.accept("-")) return -this.number(this.unary()); if (this.accept("+")) return this.number(this.unary()); return this.primary(); }
  primary() {
    const [kind, token] = this.current();
    if (kind === "number") { this.index += 1; return Number(token); }
    if (kind === "string") { this.index += 1; return JSON.parse(token); }
    if (kind === "reference") { this.index += 1; return this.values[token]; }
    if (kind === "identifier") {
      this.index += 1; const name = token.toUpperCase(); if (!this.accept("(")) throw new Error("数式エラー");
      const args = []; if (!this.accept(")")) { do { args.push(this.comparison()); } while (this.accept(",")); if (!this.accept(")")) throw new Error("数式エラー"); }
      if (name === "IF" && args.length === 3) return args[0] ? args[1] : args[2];
      if (name === "LOOKUP" && args.length === 4) return this.lookups[`${args[0]}|${args[1]}|${args[3]}`]?.[String(args[2])] ?? null;
      if (name === "ROUND" && [1, 2].includes(args.length)) { const digits = args[1] || 0; const scale = 10 ** digits; return Math.round(this.number(args[0]) * scale) / scale; }
      if (name === "CONCAT") return args.map((item) => item ?? "").join("");
      if (name === "COALESCE") return args.find((item) => item !== null && item !== undefined && item !== "") ?? null;
      if (name === "ABS" && args.length === 1) return Math.abs(this.number(args[0]));
      if (name === "MIN" && args.length) return Math.min(...args.map((item) => this.number(item)));
      if (name === "MAX" && args.length) return Math.max(...args.map((item) => this.number(item)));
      throw new Error("未対応の関数");
    }
    if (this.accept("(")) { const value = this.comparison(); if (!this.accept(")")) throw new Error("数式エラー"); return value; }
    throw new Error("数式エラー");
  }
  number(value) { const result = value === null || value === undefined || value === "" ? 0 : Number(value); if (!Number.isFinite(result)) throw new Error("数値エラー"); return result; }
}

const calculateRow = (row, columns, lookups = {}) => {
  const next = { ...row };
  columns.filter((column) => column.calculated).forEach((column) => {
    try { next[column.name] = new FormulaParser(column.formula, next, lookups).parse(); }
    catch { next[column.name] = "#CALC!"; }
  });
  return next;
};

function Cell({ column, value, disabled, error, onChange, onPaste, inputRef, onKeyDown }) {
  if (column.options?.length) {
    return <select ref={inputRef} value={displayValue(value)} disabled={disabled} onChange={(event) => onChange(event.target.value)}
      onPaste={onPaste} onKeyDown={onKeyDown} className={error ? "invalid" : ""} title={error || column.description || ""}>
      {column.nullable && <option value="">—</option>}
      {column.options.map((option) => <option key={option.value} value={option.value}>{option.label}（{option.value}）</option>)}
    </select>;
  }
  if (column.type === "boolean") {
    return <select ref={inputRef} value={value === null || value === undefined ? "" : String(value)} disabled={disabled}
      onChange={(event) => onChange(event.target.value === "" ? null : event.target.value === "true")}
      onPaste={onPaste} onKeyDown={onKeyDown} className={error ? "invalid" : ""}>
      <option value="">—</option><option value="true">はい</option><option value="false">いいえ</option>
    </select>;
  }
  const type = column.input_format?.toLowerCase() === "email" ? "email" : column.type === "date" ? "date" : column.type === "datetime" ? "datetime-local" : column.type === "number" || column.type === "integer" ? "number" : "text";
  return <input ref={inputRef} type={type} value={displayValue(value)} disabled={disabled}
    maxLength={column.max_length || undefined} aria-label={column.label} aria-invalid={Boolean(error)}
    title={error || column.description || ""} className={error ? "invalid" : ""}
    onChange={(event) => onChange(event.target.value)} onPaste={onPaste} onKeyDown={onKeyDown} />;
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

function ColumnFilterPanel({ column, initial, onApply, onClear, onClose }) {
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

const filterDescription = (filter, column) => {
  const operator = FILTER_OPERATOR_LABELS[filter.operator] || filter.operator;
  if (["empty", "not_empty"].includes(filter.operator)) return operator;
  if (filter.operator === "between") return `${filter.value}～${filter.value_to}`;
  if (column?.type === "boolean" && filter.value === "true") return `${operator}: はい`;
  if (column?.type === "boolean" && filter.value === "false") return `${operator}: いいえ`;
  return `${operator}: ${filter.value}`;
};

function App() {
  const [boot, setBoot] = useState(null);
  const [selectedId, setSelectedId] = useState("");
  const [dataset, setDataset] = useState(null);
  const [pageCache, setPageCache] = useState({});
  const [draftRows, setDraftRows] = useState([]);
  const [dirty, setDirty] = useState({});
  const [errors, setErrors] = useState({});
  const [keyword, setKeyword] = useState("");
  const [search, setSearch] = useState("");
  const [active, setActive] = useState("active");
  const [columnFilters, setColumnFilters] = useState({});
  const [openFilter, setOpenFilter] = useState(null);
  const [loading, setLoading] = useState(true);
  const [message, setMessage] = useState("");
  const [refreshVersion, setRefreshVersion] = useState(0);
  const [importFile, setImportFile] = useState(null);
  const [importPreview, setImportPreview] = useState(null);
  const inputRefs = useRef({});
  const dirtyRef = useRef({});
  const fileInputRef = useRef(null);
  const gridRef = useRef(null);
  const scrollFrameRef = useRef(null);
  const pendingFocusRef = useRef(null);
  const loadingPagesRef = useRef(new Set());
  const pageControllersRef = useRef(new Map());
  const pageAccessRef = useRef(new Map());
  const activePageLoadsRef = useRef(0);
  const scrollLoadTimerRef = useRef(null);
  const scrollTargetRef = useRef("");
  const retryNotBeforeRef = useRef(0);
  const queryKeyRef = useRef("");
  const draftRowsRef = useRef([]);
  const [pageLoadVersion, setPageLoadVersion] = useState(0);
  const [gridViewport, setGridViewport] = useState({ top: 0, left: 0, width: 0, height: 0 });
  const canEdit = Boolean(dataset?.can_edit);
  const filterItems = useMemo(() => Object.entries(columnFilters).map(([column, filter]) => ({ column, ...filter })), [columnFilters]);
  const filterQuery = useMemo(() => filterItems.length ? JSON.stringify(filterItems) : "", [filterItems]);
  const queryKey = `${selectedId}|${search}|${active}|${filterQuery}|${refreshVersion}`;

  useEffect(() => {
    api("/api/data-editor/bootstrap").then((data) => {
      setBoot(data);
      const first = data.tables.find((table) => table.available);
      if (first) setSelectedId(String(first.id));
    }).catch((error) => setMessage(error.message)).finally(() => setLoading(false));
  }, []);

  useEffect(() => { dirtyRef.current = dirty; }, [dirty]);
  useEffect(() => { draftRowsRef.current = draftRows; }, [draftRows]);
  useEffect(() => {
    const events = new EventSource("/api/data-editor/events");
    let timer;
    events.addEventListener("data-change", () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        if (Object.values(dirtyRef.current).some(Boolean)) {
          setMessage("参照元データが更新されました。編集中の行を保存してから再読み込みしてください。");
        } else {
          setRefreshVersion((value) => value + 1);
          setMessage("関連データの変更を反映しました。");
        }
      }, 400);
    });
    return () => { window.clearTimeout(timer); events.close(); };
  }, []);

  const loadPage = useCallback(async (pageNumber, includeMetadata = false) => {
    if (!selectedId || pageNumber < 1) return;
    const requestKey = `${queryKey}:${pageNumber}`;
    if (loadingPagesRef.current.has(requestKey)) return;
    if (!includeMetadata && activePageLoadsRef.current >= GRID_MAX_CONCURRENT_LOADS) return;
    loadingPagesRef.current.add(requestKey);
    activePageLoadsRef.current += 1;
    const controller = new AbortController();
    let retryAfterPoolTimeout = false;
    pageControllersRef.current.set(requestKey, { controller, pageNumber });
    try {
      const params = new URLSearchParams({ page: String(pageNumber), page_size: String(GRID_PAGE_SIZE), keyword: search, active });
      if (filterQuery) params.set("filters", filterQuery);
      if (!includeMetadata) {
        params.set("include_metadata", "false");
        params.set("include_total", "false");
      }
      const data = await api(`/api/data-editor/tables/${selectedId}?${params}`, { signal: controller.signal });
      if (queryKeyRef.current !== queryKey) return;
      setMessage((current) => current === DATA_BUSY_MESSAGE ? "" : current);
      const loadedRows = data.rows;
      setDataset((current) => {
        if (!current) return { ...data, rows: [] };
        const lookupMaps = { ...(current.lookup_maps || {}) };
        Object.entries(data.lookup_maps || {}).forEach(([key, values]) => {
          lookupMaps[key] = { ...(lookupMaps[key] || {}), ...values };
        });
        return { ...current, ...(data.total === undefined ? {} : { total: data.total }), lookup_maps: lookupMaps };
      });
      pageAccessRef.current.set(pageNumber, Date.now());
      setPageCache((current) => {
        const next = { ...current, [pageNumber]: loadedRows };
        const dirtyPages = new Set(
          Object.entries(dirtyRef.current)
            .filter(([, value]) => value)
            .map(([index]) => Number(index) - draftRowsRef.current.length)
            .filter((index) => index >= 0)
            .map((index) => Math.floor(index / GRID_PAGE_SIZE) + 1)
        );
        const cachedPages = Object.keys(next).map(Number);
        if (cachedPages.length > GRID_PAGE_CACHE_LIMIT) {
          const removable = cachedPages
            .filter((item) => item !== pageNumber && !dirtyPages.has(item))
            .sort((left, right) => (pageAccessRef.current.get(left) || 0) - (pageAccessRef.current.get(right) || 0));
          while (Object.keys(next).length > GRID_PAGE_CACHE_LIMIT && removable.length) {
            const oldest = removable.shift();
            delete next[oldest];
            pageAccessRef.current.delete(oldest);
          }
        }
        return next;
      });
    } catch (error) {
      if (error.name === "AbortError") return;
      if (queryKeyRef.current === queryKey) {
        retryAfterPoolTimeout = error.status === 503;
        if (retryAfterPoolTimeout) retryNotBeforeRef.current = Date.now() + GRID_POOL_RETRY_DELAY;
        setMessage(retryAfterPoolTimeout ? DATA_BUSY_MESSAGE : error.message);
      }
    } finally {
      activePageLoadsRef.current = Math.max(0, activePageLoadsRef.current - 1);
      if (pageControllersRef.current.get(requestKey)?.controller === controller) {
        loadingPagesRef.current.delete(requestKey);
        pageControllersRef.current.delete(requestKey);
      }
      if (retryAfterPoolTimeout) setPageLoadVersion((value) => value + 1);
      if (queryKeyRef.current === queryKey && pageNumber === 1) setLoading(false);
    }
  }, [active, filterQuery, queryKey, search, selectedId]);

  useEffect(() => {
    queryKeyRef.current = queryKey;
    pageControllersRef.current.forEach(({ controller }) => controller.abort());
    pageControllersRef.current.clear();
    loadingPagesRef.current.clear();
    window.clearTimeout(scrollLoadTimerRef.current);
    scrollTargetRef.current = "";
    retryNotBeforeRef.current = 0;
    pageAccessRef.current.clear();
    setDataset(null); setPageCache({}); setDraftRows([]); setDirty({}); setErrors({});
    inputRefs.current = {};
    const element = gridRef.current;
    if (element) element.scrollTo({ top: 0, left: 0 });
    if (selectedId) {
      setLoading(true);
      loadPage(1, true);
    }
  }, [loadPage, queryKey, selectedId]);

  const reloadRows = useCallback(() => setRefreshVersion((value) => value + 1), []);

  const columns = dataset?.columns || [];
  const applyColumnFilter = (column, filter) => {
    setColumnFilters((current) => ({ ...current, [column.name]: filter }));
    setOpenFilter(null);
  };
  const clearColumnFilter = (name) => {
    setColumnFilters((current) => { const next = { ...current }; delete next[name]; return next; });
    setOpenFilter(null);
  };
  const updateGridViewport = useCallback(() => {
    const element = gridRef.current;
    if (!element) return;
    setGridViewport({
      top: element.scrollTop,
      left: element.scrollLeft,
      width: element.clientWidth,
      height: element.clientHeight,
    });
  }, []);

  const onGridScroll = useCallback(() => {
    if (scrollFrameRef.current !== null) return;
    scrollFrameRef.current = window.requestAnimationFrame(() => {
      scrollFrameRef.current = null;
      updateGridViewport();
    });
  }, [updateGridViewport]);

  useEffect(() => {
    const element = gridRef.current;
    if (!element) return undefined;
    updateGridViewport();
    const observer = new ResizeObserver(updateGridViewport);
    observer.observe(element);
    return () => {
      observer.disconnect();
      if (scrollFrameRef.current !== null) window.cancelAnimationFrame(scrollFrameRef.current);
    };
  }, [dataset, updateGridViewport]);

  useEffect(() => {
    const key = pendingFocusRef.current;
    const input = key ? inputRefs.current[key] : null;
    if (input) {
      input.focus();
      pendingFocusRef.current = null;
    }
  }, [gridViewport, pageCache]);

  const rowCount = (dataset?.total || 0) + draftRows.length;
  const visibleGrid = useMemo(() => {
    const bodyTop = Math.max(0, gridViewport.top - GRID_ROW_HEIGHT);
    const rowStart = Math.min(rowCount, Math.max(0, Math.floor(bodyTop / GRID_ROW_HEIGHT) - GRID_ROW_OVERSCAN));
    const rowEnd = Math.min(rowCount, Math.ceil((bodyTop + gridViewport.height) / GRID_ROW_HEIGHT) + GRID_ROW_OVERSCAN);
    const dataLeft = Math.max(0, gridViewport.left - GRID_ROW_NUMBER_WIDTH);
    const columnStart = Math.max(0, Math.floor(dataLeft / GRID_COLUMN_WIDTH) - GRID_COLUMN_OVERSCAN);
    const columnEnd = Math.min(columns.length, Math.ceil((dataLeft + gridViewport.width) / GRID_COLUMN_WIDTH) + GRID_COLUMN_OVERSCAN);
    return { rowStart, rowEnd, columnStart, columnEnd };
  }, [columns.length, gridViewport, rowCount]);

  const getRowAt = useCallback((displayIndex, cache = pageCache, drafts = draftRows) => {
    if (displayIndex < drafts.length) return drafts[displayIndex];
    const dataIndex = displayIndex - drafts.length;
    const pageNumber = Math.floor(dataIndex / GRID_PAGE_SIZE) + 1;
    const pageOffset = dataIndex % GRID_PAGE_SIZE;
    pageAccessRef.current.set(pageNumber, Date.now());
    return cache[pageNumber]?.[pageOffset];
  }, [draftRows, pageCache]);

  const renderedRows = useMemo(
    () => Array.from({ length: visibleGrid.rowEnd - visibleGrid.rowStart }, (_, offset) => {
      const rowIndex = visibleGrid.rowStart + offset;
      return { rowIndex, row: getRowAt(rowIndex) };
    }),
    [getRowAt, visibleGrid.rowEnd, visibleGrid.rowStart]
  );
  const renderedColumns = columns.slice(visibleGrid.columnStart, visibleGrid.columnEnd);
  const leadingColumnWidth = visibleGrid.columnStart * GRID_COLUMN_WIDTH;
  const trailingColumnWidth = (columns.length - visibleGrid.columnEnd) * GRID_COLUMN_WIDTH;
  const gridWidth = GRID_ROW_NUMBER_WIDTH + columns.length * GRID_COLUMN_WIDTH + (canEdit ? GRID_ACTION_WIDTH : 0);

  useEffect(() => {
    if (!dataset || visibleGrid.rowEnd <= draftRows.length) return;
    const dataStart = Math.max(0, visibleGrid.rowStart - draftRows.length);
    const dataEnd = Math.max(0, visibleGrid.rowEnd - draftRows.length - 1);
    const firstPage = Math.floor(dataStart / GRID_PAGE_SIZE) + 1;
    const lastPage = Math.floor(dataEnd / GRID_PAGE_SIZE) + 1;
    const pageCount = Math.max(1, Math.ceil(dataset.total / GRID_PAGE_SIZE));
    const wantedStart = Math.max(1, firstPage - GRID_PAGE_PREFETCH);
    const wantedEnd = Math.min(pageCount, lastPage + GRID_PAGE_PREFETCH);
    const target = `${queryKey}:${firstPage}:${lastPage}`;
    scrollTargetRef.current = target;
    window.clearTimeout(scrollLoadTimerRef.current);
    const loadDelay = Math.max(GRID_SCROLL_LOAD_DELAY, retryNotBeforeRef.current - Date.now());
    scrollLoadTimerRef.current = window.setTimeout(async () => {
      // Scrollbar dragging can cross hundreds of pages in a moment. Only issue
      // requests after the viewport settles; cancelled sync requests would keep
      // consuming server-side DB connections even after fetch() was aborted.
      for (let pageNumber = firstPage; pageNumber <= lastPage; pageNumber += 1) {
        if (scrollTargetRef.current !== target) return;
        if (!pageCache[pageNumber]) await loadPage(pageNumber);
      }
      for (let pageNumber = wantedStart; pageNumber <= wantedEnd; pageNumber += 1) {
        if (scrollTargetRef.current !== target) return;
        if ((pageNumber < firstPage || pageNumber > lastPage) && !pageCache[pageNumber]) {
          await loadPage(pageNumber);
        }
      }
    }, loadDelay);
    return () => window.clearTimeout(scrollLoadTimerRef.current);
  }, [dataset, draftRows.length, loadPage, pageCache, pageLoadVersion, queryKey, visibleGrid.rowEnd, visibleGrid.rowStart]);

  const updateRowAt = (rowIndex, updater) => {
    if (rowIndex < draftRows.length) {
      setDraftRows((current) => current.map((row, index) => index === rowIndex ? updater(row) : row));
      return;
    }
    const dataIndex = rowIndex - draftRows.length;
    const pageNumber = Math.floor(dataIndex / GRID_PAGE_SIZE) + 1;
    const pageOffset = dataIndex % GRID_PAGE_SIZE;
    setPageCache((current) => {
      if (!current[pageNumber]?.[pageOffset]) return current;
      const nextPage = [...current[pageNumber]];
      nextPage[pageOffset] = updater(nextPage[pageOffset]);
      return { ...current, [pageNumber]: nextPage };
    });
  };

  const changeCell = (rowIndex, name, value) => {
    updateRowAt(rowIndex, (row) => calculateRow({ ...row, [name]: value }, columns, dataset?.lookup_maps));
    setDirty((current) => ({ ...current, [rowIndex]: true }));
    setErrors((current) => ({ ...current, [`${rowIndex}:${name}`]: undefined }));
  };

  const addRow = () => {
    const blank = Object.fromEntries(columns.map((column) => [column.name, column.type === "boolean" ? true : ""]));
    blank.__new = true;
    const calculated = calculateRow(blank, columns, dataset?.lookup_maps);
    setDraftRows((current) => [calculated, ...current]);
    setDirty((current) => Object.fromEntries([[0, true], ...Object.keys(current).map((key) => [Number(key) + 1, current[key]])]));
    setErrors((current) => Object.fromEntries(Object.entries(current).map(([key, value]) => { const [index, name] = key.split(":"); return [`${Number(index) + 1}:${name}`, value]; })));
    gridRef.current?.scrollTo({ top: 0, left: gridRef.current.scrollLeft });
  };

  const saveRow = async (row, rowIndex) => {
    const values = Object.fromEntries(columns.filter((column) => column.editable).map((column) => [column.name, row[column.name]]));
    const key = Object.fromEntries((dataset.primary_keys || []).map((name) => [name, row[name]]));
    try {
      const saved = row.__new
        ? await api(`/api/data-editor/tables/${selectedId}/rows`, { method: "POST", headers: { "X-CSRF-Token": boot.csrf_token }, body: JSON.stringify({ values }) })
        : await api(`/api/data-editor/tables/${selectedId}/rows`, { method: "PUT", headers: { "X-CSRF-Token": boot.csrf_token }, body: JSON.stringify({ key, values, version: row.version }) });
      updateRowAt(rowIndex, () => saved);
      setDirty((current) => ({ ...current, [rowIndex]: false }));
      setMessage("保存しました。");
    } catch (error) {
      const mapped = Object.fromEntries(Object.entries(error.fields || {}).map(([name, text]) => [`${rowIndex}:${name}`, text]));
      setErrors((current) => ({ ...current, ...mapped })); setMessage(error.message);
    }
  };

  const disableRow = async (row, rowIndex) => {
    if (row.__new) {
      setDraftRows((current) => current.filter((item) => item !== row));
      setDirty((current) => Object.fromEntries(Object.entries(current).filter(([key]) => Number(key) !== rowIndex).map(([key, value]) => [Number(key) > rowIndex ? Number(key) - 1 : key, value])));
      setErrors((current) => Object.fromEntries(Object.entries(current).filter(([key]) => Number(key.split(":")[0]) !== rowIndex).map(([key, value]) => { const [index, name] = key.split(":"); return [`${Number(index) > rowIndex ? Number(index) - 1 : index}:${name}`, value]; })));
      return;
    }
    if (!window.confirm("この行を無効にしますか？")) return;
    const key = Object.fromEntries(dataset.primary_keys.map((name) => [name, row[name]]));
    try {
      await api(`/api/data-editor/tables/${selectedId}/rows`, { method: "DELETE", headers: { "X-CSRF-Token": boot.csrf_token }, body: JSON.stringify({ key, version: row.version }) });
      setMessage("行を無効にしました。"); reloadRows();
    } catch (error) { setMessage(error.message); }
  };

  const restoreRow = async (row) => {
    if (!window.confirm("この行を有効な状態へ復元しますか？")) return;
    const key = Object.fromEntries(dataset.primary_keys.map((name) => [name, row[name]]));
    try {
      await api(`/api/data-editor/tables/${selectedId}/rows/restore`, { method: "POST", headers: { "X-CSRF-Token": boot.csrf_token }, body: JSON.stringify({ key, version: row.version }) });
      setMessage("行を復元しました。"); reloadRows();
    } catch (error) { setMessage(error.message); }
  };

  const uploadCsv = async (file, dryRun) => {
    const form = new FormData(); form.append("file", file);
    const response = await fetch(`/api/data-editor/tables/${selectedId}/import?dry_run=${dryRun}`, { method: "POST", credentials: "same-origin", headers: { "X-CSRF-Token": boot.csrf_token }, body: form });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : "CSVの処理に失敗しました。");
    return body;
  };

  const previewCsv = async (event) => {
    const file = event.target.files?.[0]; event.target.value = "";
    if (!file) return;
    setImportFile(file); setLoading(true);
    try { setImportPreview(await uploadCsv(file, true)); }
    catch (error) { setMessage(error.message); setImportFile(null); }
    finally { setLoading(false); }
  };

  const applyCsv = async () => {
    if (!importFile || importPreview?.errors?.length) return;
    setLoading(true);
    try {
      const result = await uploadCsv(importFile, false); setImportPreview(result);
      if (result.applied) { setMessage(`${result.valid_count}件を一括反映しました。`); setImportFile(null); reloadRows(); }
    } catch (error) { setMessage(error.message); }
    finally { setLoading(false); }
  };

  const pasteGrid = (event, startRow, startColumn) => {
    if (!canEdit) return;
    const matrix = event.clipboardData.getData("text").replace(/\r/g, "").split("\n").filter((line, index, all) => line || index < all.length - 1).map((line) => line.split("\t"));
    if (matrix.length === 1 && matrix[0].length === 1) return;
    event.preventDefault();
    const targetRowCount = Math.min(matrix.length, rowCount - startRow);
    if (Array.from({ length: targetRowCount }, (_, offset) => startRow + offset).some((index) => !getRowAt(index))) {
      setMessage("未読み込みの行を含む範囲には貼り付けできません。対象行までスクロールしてから、もう一度貼り付けてください。");
      return;
    }
    const changedRows = new Map();
    const changedCells = [];
    matrix.forEach((cells, rowOffset) => {
      const rowIndex = startRow + rowOffset;
      const original = getRowAt(rowIndex);
      if (!original) return;
      const next = { ...original };
      cells.forEach((value, columnOffset) => {
        const column = columns[startColumn + columnOffset];
        if (column?.editable) {
          next[column.name] = column.type === "boolean" ? ["true", "1", "yes", "はい"].includes(value.toLowerCase()) : value;
          changedCells.push([rowIndex, column.name]);
        }
      });
      if (changedCells.some(([index]) => index === rowIndex)) changedRows.set(rowIndex, calculateRow(next, columns, dataset?.lookup_maps));
    });
    if (!changedRows.size) return;
    setDraftRows((current) => current.map((row, index) => changedRows.get(index) || row));
    setPageCache((current) => {
      const next = { ...current };
      changedRows.forEach((row, rowIndex) => {
        if (rowIndex < draftRows.length) return;
        const dataIndex = rowIndex - draftRows.length;
        const pageNumber = Math.floor(dataIndex / GRID_PAGE_SIZE) + 1;
        const pageOffset = dataIndex % GRID_PAGE_SIZE;
        if (next[pageNumber]?.[pageOffset]) {
          next[pageNumber] = [...next[pageNumber]];
          next[pageNumber][pageOffset] = row;
        }
      });
      return next;
    });
    setDirty((current) => ({ ...current, ...Object.fromEntries([...changedRows.keys()].map((index) => [index, true])) }));
    setErrors((current) => { const next = { ...current }; changedCells.forEach(([index, name]) => { delete next[`${index}:${name}`]; }); return next; });
  };

  const onCellKey = (event, row, rowIndex, columnIndex) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") { event.preventDefault(); saveRow(row, rowIndex); }
    if (event.key === "Enter") {
      event.preventDefault();
      const nextRow = Math.min(rowIndex + 1, rowCount - 1);
      const key = `${nextRow}:${columnIndex}`;
      const input = inputRefs.current[key];
      if (input) input.focus();
      else {
        pendingFocusRef.current = key;
        gridRef.current?.scrollTo({ top: GRID_ROW_HEIGHT + nextRow * GRID_ROW_HEIGHT, left: gridRef.current.scrollLeft });
        updateGridViewport();
      }
    }
  };

  const currentTable = useMemo(() => boot?.tables.find((table) => String(table.id) === selectedId), [boot, selectedId]);
  const exportParams = new URLSearchParams({ keyword: search, active });
  if (filterQuery) exportParams.set("filters", filterQuery);
  const visiblePositionStart = rowCount ? Math.min(rowCount, Math.floor(Math.max(0, gridViewport.top - GRID_ROW_HEIGHT) / GRID_ROW_HEIGHT) + 1) : 0;
  const visiblePositionEnd = rowCount ? Math.min(rowCount, Math.ceil((Math.max(0, gridViewport.top - GRID_ROW_HEIGHT) + gridViewport.height) / GRID_ROW_HEIGHT)) : 0;
  const cachedRowCount = Object.values(pageCache).reduce((count, pageRows) => count + pageRows.length, 0);

  if (!boot && loading) return <div className="initial-loading">データ編集画面を読み込んでいます…</div>;
  return <div className="app-shell">
    <header><div><a href="/tables" className="brand">Metadata Admin</a><span className="slash">/</span><strong>実データ編集</strong></div><div className="user"><a className="react-header-link" href="/help">使い方</a>{boot?.user.display_name}<span>{canEdit ? "編集者" : "閲覧のみ"}</span></div></header>
    <main>
      <aside><label>管理するテーブル</label><select value={selectedId} onChange={(event) => { setDataset(null); setPageCache({}); setDraftRows([]); setSelectedId(event.target.value); setActive("active"); setColumnFilters({}); setOpenFilter(null); setImportPreview(null); }}>
        <option value="">選択してください</option>{boot?.tables.map((table) => <option key={table.id} value={table.id} disabled={!table.available}>{table.logical_name}{!table.available ? `（${table.unavailable_reason}）` : ""}</option>)}</select>
        {currentTable && <div className="table-info"><b>{currentTable.logical_name}</b><code>{currentTable.schema_name}.{currentTable.physical_name}</code><p>{currentTable.description}</p></div>}
        <a className="metadata-link" href={selectedId ? `/tables/${selectedId}` : "/tables"}>テーブル定義を見る →</a>
      </aside>
      <section className="workspace">
        <div className="toolbar"><form onSubmit={(event) => { event.preventDefault(); setSearch(keyword); }}><input className="search" placeholder="キーワード検索" value={keyword} onChange={(event) => setKeyword(event.target.value)} /><select className="active-filter" value={active} onChange={(event) => setActive(event.target.value)}><option value="active">有効のみ</option><option value="inactive">無効のみ</option><option value="all">すべて</option></select><button>検索</button></form><div className="toolbar-actions">{dataset && <a className="toolbar-link" href={`/api/data-editor/tables/${selectedId}/export?${exportParams}`}>CSV出力</a>}{dataset && canEdit && <><input ref={fileInputRef} hidden type="file" accept=".csv,text/csv" onChange={previewCsv} /><button onClick={() => fileInputRef.current?.click()}>CSV取込</button></>}{dataset && boot?.user.role === "admin" && <a className="toolbar-link" href={`/audit-logs?entity_type=${encodeURIComponent(`data:${dataset.table.physical_name}`)}`}>変更履歴</a>}<button onClick={reloadRows}>再読み込み</button>{canEdit && <button className="primary" disabled={!dataset || active === "inactive"} onClick={addRow}>＋ 行を追加</button>}</div></div>
        {filterItems.length > 0 && <div className="filter-summary"><span>列フィルター</span>{filterItems.map((filter) => { const column = columns.find((item) => item.name === filter.column); return <button type="button" key={filter.column} onClick={() => clearColumnFilter(filter.column)} title="クリックして解除"><b>{column?.label || filter.column}</b> {filterDescription(filter, column)} <i>×</i></button>; })}<button type="button" className="clear-all-filters" onClick={() => { setColumnFilters({}); setOpenFilter(null); }}>すべて解除</button></div>}
        {message && <div className="message" role="status" onClick={() => setMessage("")}>{message}<span>×</span></div>}
        {importPreview && <section className={`import-preview ${importPreview.errors.length ? "has-errors" : ""}`}><div><strong>CSV取込プレビュー</strong><span>登録 {importPreview.insert_count}件・更新 {importPreview.update_count}件</span></div>{importPreview.errors.length ? <div className="import-errors">{importPreview.errors.map((item, index) => <p key={`${item.line}-${index}`}><b>{item.line ? `${item.line}行目` : "CSV"}</b>{item.message}{item.fields && Object.entries(item.fields).map(([name, text]) => <small key={name}>{name}: {text}</small>)}</p>)}</div> : <p>入力チェックに合格しました。全件をまとめて反映できます。</p>}<div className="import-actions"><button onClick={() => { setImportPreview(null); setImportFile(null); }}>キャンセル</button>{!importPreview.errors.length && !importPreview.applied && <button className="primary" onClick={applyCsv}>一括反映する</button>}</div></section>}
        {!selectedId ? <div className="empty">編集するテーブルを選択してください。</div> : <div ref={gridRef} onScroll={onGridScroll} className={`grid-wrap ${loading ? "loading" : ""}`}>
          <table className="sheet virtual-sheet" style={{ width: Math.max(gridWidth, gridViewport.width) }}><thead><tr><th className="row-number">#</th>{leadingColumnWidth > 0 && <th className="column-spacer" style={{ width: leadingColumnWidth, minWidth: leadingColumnWidth }} aria-hidden="true" />}{renderedColumns.map((column) => <th key={column.name} className={openFilter === column.name ? "filter-open" : ""} title={column.formula || column.description || ""}>{column.calculated && <span className="formula-badge">ƒx</span>}{column.label}{!column.nullable && <em>*</em>}<small>{column.name}{column.formula ? ` = ${column.formula}` : ""}</small>{!column.calculated && <button type="button" className={`column-filter-button ${columnFilters[column.name] ? "active" : ""}`} aria-label={`${column.label}をフィルター`} title="列フィルター" onClick={(event) => { event.stopPropagation(); setOpenFilter((current) => current === column.name ? null : column.name); }}>▼</button>}{openFilter === column.name && <ColumnFilterPanel key={column.name} column={column} initial={columnFilters[column.name]} onApply={(filter) => applyColumnFilter(column, filter)} onClear={() => clearColumnFilter(column.name)} onClose={() => setOpenFilter(null)} />}</th>)}{trailingColumnWidth > 0 && <th className="column-spacer" style={{ width: trailingColumnWidth, minWidth: trailingColumnWidth }} aria-hidden="true" />}{canEdit && <th className="actions">操作</th>}</tr></thead>
          <tbody>{visibleGrid.rowStart > 0 && <tr className="row-spacer" aria-hidden="true"><td colSpan={renderedColumns.length + 3} style={{ height: visibleGrid.rowStart * GRID_ROW_HEIGHT }} /></tr>}{renderedRows.map(({ row, rowIndex }) => row ? <tr key={row.__new ? `new-${rowIndex}` : dataset.primary_keys.map((name) => row[name]).join("|")} className={`${dirty[rowIndex] ? "dirty" : ""} ${row.is_active === false ? "inactive-row" : ""}`}><th className="row-number">{row.__new ? "新" : rowIndex - draftRows.length + 1}</th>{leadingColumnWidth > 0 && <td className="column-spacer" style={{ width: leadingColumnWidth, minWidth: leadingColumnWidth }} aria-hidden="true" />}{renderedColumns.map((column, renderedColumnIndex) => { const columnIndex = visibleGrid.columnStart + renderedColumnIndex; return <td key={column.name}><Cell column={column} value={row[column.name]} disabled={!canEdit || !column.editable || row.is_active === false} error={errors[`${rowIndex}:${column.name}`]} onChange={(value) => changeCell(rowIndex, column.name, value)} onPaste={(event) => pasteGrid(event, rowIndex, columnIndex)} onKeyDown={(event) => onCellKey(event, row, rowIndex, columnIndex)} inputRef={(element) => { inputRefs.current[`${rowIndex}:${columnIndex}`] = element; }} />{errors[`${rowIndex}:${column.name}`] && <span className="cell-error">{errors[`${rowIndex}:${column.name}`]}</span>}</td>; })}{trailingColumnWidth > 0 && <td className="column-spacer" style={{ width: trailingColumnWidth, minWidth: trailingColumnWidth }} aria-hidden="true" />}{canEdit && <td className="actions">{row.is_active === false ? <button className="restore" onClick={() => restoreRow(row)}>復元</button> : <><button className="save" disabled={!dirty[rowIndex]} onClick={() => saveRow(row, rowIndex)}>保存</button><button className="danger" onClick={() => disableRow(row, rowIndex)}>{row.__new ? "取消" : "無効"}</button></>}</td>}</tr> : <tr key={`loading-${rowIndex}`} className="loading-row" aria-busy="true"><th className="row-number">{rowIndex - draftRows.length + 1}</th>{leadingColumnWidth > 0 && <td className="column-spacer" style={{ width: leadingColumnWidth, minWidth: leadingColumnWidth }} aria-hidden="true" />}{renderedColumns.map((column) => <td key={column.name}><span className="cell-skeleton" /></td>)}{trailingColumnWidth > 0 && <td className="column-spacer" style={{ width: trailingColumnWidth, minWidth: trailingColumnWidth }} aria-hidden="true" />}{canEdit && <td className="actions"><span className="loading-label">読込中</span></td>}</tr>)}{visibleGrid.rowEnd < rowCount && <tr className="row-spacer" aria-hidden="true"><td colSpan={renderedColumns.length + 3} style={{ height: (rowCount - visibleGrid.rowEnd) * GRID_ROW_HEIGHT }} /></tr>}</tbody></table>
          {!loading && dataset?.total === 0 && draftRows.length === 0 && <div className="empty">該当するデータがありません。</div>}
        </div>}
        {dataset && <footer><span>{dataset.total.toLocaleString()} 件中 {visiblePositionStart.toLocaleString()}–{visiblePositionEnd.toLocaleString()} 件付近</span><div><span className="cache-status">連続スクロール・{cachedRowCount.toLocaleString()}件取得済み</span><button disabled={gridViewport.top <= GRID_ROW_HEIGHT} onClick={() => gridRef.current?.scrollTo({ top: 0, left: gridRef.current.scrollLeft, behavior: "smooth" })}>先頭へ</button></div></footer>}
      </section>
    </main>
  </div>;
}

const historyValue = (value) => {
  if (value === null || value === undefined || value === "") return "（空）";
  if (typeof value === "object") return JSON.stringify(value, null, 2);
  if (typeof value === "boolean") return value ? "はい" : "いいえ";
  return String(value);
};

function AuditLogApp() {
  const initialEntityType = new URLSearchParams(window.location.search).get("entity_type") || "";
  const initialFilters = { scope: initialEntityType ? "data" : "all", entity_type: initialEntityType, changed_by: "", operation: "", date_from: "", date_to: "", keyword: "" };
  const [options, setOptions] = useState(null);
  const [draft, setDraft] = useState(initialFilters);
  const [filters, setFilters] = useState(initialFilters);
  const [result, setResult] = useState({ items: [], total: 0, page_size: 50 });
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [reloadVersion, setReloadVersion] = useState(0);

  useEffect(() => {
    api("/api/audit-logs/bootstrap").then(setOptions).catch((item) => setError(item.message));
  }, []);
  useEffect(() => {
    const params = new URLSearchParams({ page: String(page), page_size: "50" });
    Object.entries(filters).forEach(([name, value]) => { if (value) params.set(name, value); });
    setLoading(true);
    api(`/api/audit-logs?${params}`).then(setResult).catch((item) => setError(item.message)).finally(() => setLoading(false));
  }, [filters, page, reloadVersion]);

  const revertChange = async (item) => {
    if (!window.confirm("この変更を取り消して、変更前の値へ戻しますか？")) return;
    setLoading(true); setError("");
    try {
      await api(`/api/audit-logs/${item.id}/revert`, {
        method: "POST", headers: { "X-CSRF-Token": options.csrf_token },
      });
      setReloadVersion((value) => value + 1);
    } catch (itemError) { setError(itemError.message); setLoading(false); }
  };

  const pages = Math.max(1, Math.ceil(result.total / result.page_size));
  const submit = (event) => { event.preventDefault(); setPage(1); setFilters({ ...draft }); };
  const reset = () => { const empty = { scope: "all", entity_type: "", changed_by: "", operation: "", date_from: "", date_to: "", keyword: "" }; setDraft(empty); setFilters(empty); setPage(1); };

  return <div className="app-shell audit-shell">
    <header><div><a href="/tables" className="brand">Metadata Admin</a><span className="slash">/</span><strong>変更履歴</strong></div><nav className="react-nav"><a href="/tables">テーブル定義</a><a href="/data-editor">実データ編集</a><a href="/help">使い方</a></nav></header>
    <div className="audit-main">
      <section className="audit-heading"><div><span className="eyebrow">AUDIT TRAIL</span><h1>変更履歴</h1><p>誰が、いつ、どのデータを、どのように変更したかを確認できます。</p></div><div className="audit-total"><strong>{result.total.toLocaleString()}</strong><span>記録</span></div></section>
      <form className="audit-filters" onSubmit={submit}>
        <label><span>対象</span><select value={draft.scope} onChange={(e) => setDraft({ ...draft, scope: e.target.value, entity_type: "" })}><option value="all">すべて</option><option value="data">実データ</option><option value="metadata">メタデータ</option></select></label>
        <label><span>テーブル</span><select value={draft.entity_type} disabled={draft.scope === "metadata"} onChange={(e) => setDraft({ ...draft, entity_type: e.target.value })}><option value="">すべて</option>{options?.tables.map((item) => <option key={item.id} value={item.value}>{item.label}</option>)}</select></label>
        <label><span>変更者</span><select value={draft.changed_by} onChange={(e) => setDraft({ ...draft, changed_by: e.target.value })}><option value="">すべて</option>{options?.users.map((item) => <option key={item.id} value={item.id}>{item.display_name}（{item.login_id}）</option>)}</select></label>
        <label><span>操作</span><select value={draft.operation} onChange={(e) => setDraft({ ...draft, operation: e.target.value })}><option value="">すべて</option>{options?.operations.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}</select></label>
        <label><span>開始日</span><input type="date" value={draft.date_from} onChange={(e) => setDraft({ ...draft, date_from: e.target.value })} /></label>
        <label><span>終了日</span><input type="date" value={draft.date_to} onChange={(e) => setDraft({ ...draft, date_to: e.target.value })} /></label>
        <label className="audit-keyword"><span>キーワード</span><input value={draft.keyword} placeholder="ユーザー名、対象、操作" onChange={(e) => setDraft({ ...draft, keyword: e.target.value })} /></label>
        <div className="audit-filter-actions"><button type="button" onClick={reset}>クリア</button><button className="primary">絞り込む</button></div>
      </form>
      {error && <div className="message">{error}</div>}
      <section className={`audit-list ${loading ? "loading" : ""}`}>
        {result.items.map((item) => <article className="audit-card" key={item.id}>
          <div className="audit-card-head"><time>{new Intl.DateTimeFormat("ja-JP", { dateStyle: "medium", timeStyle: "medium" }).format(new Date(item.changed_at))}</time><span className={`operation operation-${item.operation.toLowerCase()}`}>{item.operation_label}</span><div className="audit-entity"><strong>{item.table_label || item.entity_label}</strong><code>{item.entity_type}</code></div><div className="audit-user"><span className="avatar">{item.user.display_name.slice(0, 1)}</span><div><strong>{item.user.display_name}</strong><small>{item.user.login_id || `ID: ${item.user.id}`}</small></div></div></div>
          <div className="audit-summary"><span>対象行</span><strong>{item.row_label || `ID: ${item.entity_id}`}</strong><span className="change-count">{item.changes.length}項目を変更</span></div>
          <details><summary>変更内容を表示</summary><div className="change-table"><div className="change-header"><span>項目</span><span>変更前</span><span>変更後</span></div>{item.changes.map((change) => <div className="change-row" key={change.field}><div><strong>{change.label}</strong><small>{change.field}</small></div><pre>{historyValue(change.before)}</pre><pre className="after">{historyValue(change.after)}</pre></div>)}</div>{item.can_revert && <div className="revert-actions"><span>後続の更新がある場合は、安全のため取り消しできません。</span><button className="revert-button" onClick={() => revertChange(item)}>この変更を取り消す</button></div>}</details>
        </article>)}
        {!loading && !result.items.length && <div className="empty">条件に一致する変更履歴がありません。</div>}
      </section>
      <footer className="audit-pagination"><span>{result.total.toLocaleString()}件</span><div><button disabled={page <= 1} onClick={() => setPage((value) => value - 1)}>← 前へ</button><span>{page} / {pages}</span><button disabled={page >= pages} onClick={() => setPage((value) => value + 1)}>次へ →</button></div></footer>
    </div>
  </div>;
}

const dataEditorRoot = document.getElementById("data-editor-root");
const auditLogRoot = document.getElementById("audit-log-root");
if (dataEditorRoot) createRoot(dataEditorRoot).render(<App />);
if (auditLogRoot) createRoot(auditLogRoot).render(<AuditLogApp />);
