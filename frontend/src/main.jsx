import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { api } from "./api";
import { AuditLogApp } from "./audit_log";
import { countErrors, groupErrors } from "./error_list";
import { calculateRow } from "./formula";
import { askCorrection, correctionLines, impactLines, impactQuestion } from "./impact";
import { linkFilters } from "./link_filters.js";
import { Cell, ColumnFilterPanel, ConflictCell, filterDescription } from "./grid_components";
import { changedValues, mergeRow, resolveConflict } from "./merge";
import { describeRecheck, replaceErrors, validationItem } from "./validation";
import "./styles.css";


const GRID_ROW_HEIGHT = 45;
const GRID_COLUMN_WIDTH = 150;
const GRID_ROW_NUMBER_WIDTH = 46;
const GRID_ACTION_WIDTH = 80;
const GRID_ROW_OVERSCAN = 5;
const GRID_COLUMN_OVERSCAN = 2;
const GRID_PAGE_SIZE = 200;
const GRID_PAGE_CACHE_LIMIT = 12;
const GRID_PAGE_PREFETCH = 1;
const GRID_SCROLL_LOAD_DELAY = 150;
const GRID_MAX_CONCURRENT_LOADS = 2;
const GRID_POOL_RETRY_DELAY = 1000;
const MAX_MERGE_ATTEMPTS = 3;
const UPDATED_MESSAGE = "他の利用者がデータを更新しました。編集中の行を保存すると、最新の内容を表示します。";
const DATA_BUSY_MESSAGE = "データ取得が混み合っています。少し待って自動的に再試行します。";

function App() {
  const [boot, setBoot] = useState(null);
  const [selectedId, setSelectedId] = useState("");
  const [dataset, setDataset] = useState(null);
  const [pageCache, setPageCache] = useState({});
  const [draftRows, setDraftRows] = useState([]);
  const [dirty, setDirty] = useState({});
  const [errors, setErrors] = useState({});
  const [saving, setSaving] = useState({});
  const [flash, setFlash] = useState(new Set());
  const [keyword, setKeyword] = useState("");
  const [search, setSearch] = useState("");
  const [columnFilters, setColumnFilters] = useState({});
  const [openFilter, setOpenFilter] = useState(null);
  const [loading, setLoading] = useState(true);
  const [message, setMessage] = useState("");
  const [refreshVersion, setRefreshVersion] = useState(0);
  const [importFile, setImportFile] = useState(null);
  const [importPreview, setImportPreview] = useState(null);
  const inputRefs = useRef({});
  const dirtyRef = useRef({});
  const userIdRef = useRef(null);
  const softRefreshRef = useRef(() => {});
  const refreshingRef = useRef(false);
  const pendingRefreshRef = useRef(null);
  const flashTimerRef = useRef(null);
  const validationRef = useRef({ rows: new Map(), timer: null, sequence: 0, generation: 0, recheck: null });
  const errorsRef = useRef({});
  const recheckRef = useRef(() => {});
  const fileInputRef = useRef(null);
  const gridRef = useRef(null);
  const scrollFrameRef = useRef(null);
  const pendingFocusRef = useRef(null);
  const getRowAtRef = useRef(() => undefined);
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
  const queryKey = `${selectedId}|${search}|${filterQuery}|${refreshVersion}`;

  useEffect(() => {
    api("/api/data-editor/bootstrap").then((data) => {
      setBoot(data);
      userIdRef.current = data.user.id;
      const requestedId = new URLSearchParams(window.location.search).get("table");
      const requested = data.tables.find((table) => String(table.id) === requestedId);
      const first = requested?.available ? requested : data.tables.find((table) => table.available);
      if (first) setSelectedId(String(first.id));
      // 違反一覧や推移から、特定の行を開く。
      try {
        const row = JSON.parse(new URLSearchParams(window.location.search).get("row") || "null");
        if (row && requested?.available) setColumnFilters(linkFilters(row));
      } catch { /* 行の指定が壊れていれば、全体を表示する。 */ }
      if (requestedId && !requested?.available) setMessage(requested ? `${requested.logical_name}は開けません（${requested.unavailable_reason}）。` : "指定されたテーブルは利用できません。");
    }).catch((error) => setMessage(error.message)).finally(() => setLoading(false));
  }, []);

  useEffect(() => { if (selectedId) window.history.replaceState(null, "", `?table=${selectedId}`); }, [selectedId]);
  useEffect(() => { dirtyRef.current = dirty; }, [dirty]);
  useEffect(() => { draftRowsRef.current = draftRows; }, [draftRows]);
  useEffect(() => { errorsRef.current = errors; }, [errors]);
  useEffect(() => {
    const warn = (event) => { if (Object.values(dirtyRef.current).some(Boolean)) event.preventDefault(); };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, []);
  useEffect(() => {
    if (!selectedId) return undefined;
    let events = null;
    let timer;
    let opened = false;
    let ownOnly = true;
    const schedule = (own) => {
      ownOnly = ownOnly && own;
      window.clearTimeout(timer);
      timer = window.setTimeout(() => { const quiet = ownOnly; ownOnly = true; softRefreshRef.current(quiet); }, 400);
    };
    const disconnect = () => { events?.close(); events = null; };
    const connect = () => {
      if (events) return;
      events = new EventSource(`/api/data-editor/events?table_id=${selectedId}`);
      // つながり直したときは、切れていた間の更新を取り込む。
      events.onopen = () => { if (opened) schedule(true); opened = true; };
      events.addEventListener("data-change", (event) => schedule(JSON.parse(event.data).changed_by === userIdRef.current));
      events.addEventListener("resync", () => schedule(true));
      events.addEventListener("access-changed", () => { disconnect(); setMessage("ログインの有効期限が切れたか、権限が変わりました。画面を開き直してください。"); });
    };
    // 見えていないタブは接続を切る（ブラウザーの同時接続数には上限がある）。
    const onVisibility = () => { if (document.hidden) disconnect(); else connect(); };
    document.addEventListener("visibilitychange", onVisibility);
    onVisibility();
    return () => { window.clearTimeout(timer); document.removeEventListener("visibilitychange", onVisibility); disconnect(); };
  }, [selectedId]);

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
      const params = new URLSearchParams({ page: String(pageNumber), page_size: String(GRID_PAGE_SIZE), keyword: search });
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
  }, [filterQuery, queryKey, search, selectedId]);

  useEffect(() => {
    queryKeyRef.current = queryKey;
    pageControllersRef.current.forEach(({ controller }) => controller.abort());
    pageControllersRef.current.clear();
    loadingPagesRef.current.clear();
    window.clearTimeout(scrollLoadTimerRef.current);
    scrollTargetRef.current = "";
    retryNotBeforeRef.current = 0;
    pageAccessRef.current.clear();
    setDataset(null); setPageCache({}); setDraftRows([]); setDirty({}); setErrors({}); setSaving({}); setFlash(new Set());
    pendingRefreshRef.current = null;
    window.clearTimeout(validationRef.current.timer);
    validationRef.current.rows.clear();
    validationRef.current.sequence += 1;
    validationRef.current.generation += 1;
    validationRef.current.recheck = null;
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
  const isSaving = Object.values(saving).some(Boolean);
  const confirmDiscard = () => !Object.values(dirty).some(Boolean) || window.confirm("未保存の入力があります。破棄して続けますか？");
  const applyColumnFilter = (column, filter) => {
    if (!confirmDiscard()) return;
    setColumnFilters((current) => ({ ...current, [column.name]: filter }));
    setOpenFilter(null);
  };
  const clearColumnFilter = (name) => {
    if (!confirmDiscard()) return;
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

  // 入力は変えずに、計算に使う参照先の値を最新にし、未保存の行を判定し直す。
  const recheckEditing = async (quiet) => {
    const state = validationRef.current;
    const generation = state.generation;
    const startedQuery = queryKeyRef.current;
    const params = new URLSearchParams({ page: String(Math.floor(Math.max(0, visibleGrid.rowStart - draftRows.length) / GRID_PAGE_SIZE) + 1), page_size: String(GRID_PAGE_SIZE), keyword: search, include_total: "false" });
    if (filterQuery) params.set("filters", filterQuery);
    let maps = dataset.lookup_maps || {};
    let hasRules = dataset.has_rules;
    try {
      const latest = await api(`/api/data-editor/tables/${selectedId}?${params}`);
      if (queryKeyRef.current !== startedQuery) return;
      maps = Object.fromEntries(Object.entries({ ...maps, ...latest.lookup_maps }).map(([key]) => [key, { ...maps[key], ...latest.lookup_maps?.[key] }]));
      hasRules = latest.has_rules;
      setDataset((current) => current && { ...current, lookup_maps: maps, has_rules: latest.has_rules, has_dependents: latest.has_dependents });
    } catch { /* 取得できなければ、今の値のまま判定する。 */ }
    if (queryKeyRef.current !== startedQuery) return;
    // 取得中に行が増減していれば、番号がずれているため、最新の状態でやり直す。
    if (state.generation !== generation) { window.setTimeout(() => recheckRef.current(quiet), 600); return; }
    Object.entries(dirtyRef.current).filter(([, value]) => value).forEach(([key]) => {
      const index = Number(key);
      const row = getRowAtRef.current(index);
      if (!row || row.__conflicts) return;
      updateRowAt(index, (current) => calculateRow(current, columns, maps));
      if (hasRules) state.rows.set(index, row);
    });
    if (!hasRules || !state.rows.size) return;
    state.recheck = { quiet: quiet && (state.recheck?.quiet ?? true) };
    startValidation();
  };

  const rowKey = (row) => (dataset?.primary_keys || []).map((name) => row[name]).join("|");

  // 表示位置と入力中の内容を保ったまま、見えている範囲を最新にする。
  const softRefresh = async (quiet) => {
    if (!selectedId || !dataset) return;
    const hasDirty = () => Object.values(dirtyRef.current).some(Boolean);
    const postpone = () => { pendingRefreshRef.current = { quiet: quiet && (pendingRefreshRef.current?.quiet ?? true) }; };
    if (hasDirty()) {
      postpone();
      if (!quiet) setMessage(UPDATED_MESSAGE);
      recheckEditing(quiet);
      return;
    }
    if (refreshingRef.current) { postpone(); return; }
    refreshingRef.current = true;
    pendingRefreshRef.current = null;
    const startedQuery = queryKeyRef.current;
    try {
      const firstPage = Math.floor(Math.max(0, visibleGrid.rowStart - draftRows.length) / GRID_PAGE_SIZE) + 1;
      const lastPage = Math.floor(Math.max(0, visibleGrid.rowEnd - draftRows.length - 1) / GRID_PAGE_SIZE) + 1;
      const pages = {};
      let latest = null;
      for (let pageNumber = firstPage; pageNumber <= lastPage; pageNumber += 1) {
        const params = new URLSearchParams({ page: String(pageNumber), page_size: String(GRID_PAGE_SIZE), keyword: search });
        if (filterQuery) params.set("filters", filterQuery);
        if (latest) { params.set("include_metadata", "false"); params.set("include_total", "false"); }
        const data = await api(`/api/data-editor/tables/${selectedId}?${params}`);
        pages[pageNumber] = data.rows;
        if (!latest) latest = data;
        else Object.entries(data.lookup_maps || {}).forEach(([key, values]) => { latest.lookup_maps[key] = { ...latest.lookup_maps[key], ...values }; });
      }
      if (queryKeyRef.current !== startedQuery) return;
      if (hasDirty()) { postpone(); return; }
      pageControllersRef.current.forEach(({ controller }) => controller.abort());
      if (!quiet) {
        const before = new Map(Object.values(pageCache).flat().map((row) => [rowKey(row), JSON.stringify(row)]));
        const changed = Object.values(pages).flat().filter((row) => before.has(rowKey(row)) ? before.get(rowKey(row)) !== JSON.stringify(row) : Object.keys(pageCache).length > 0);
        setFlash(new Set(changed.map(rowKey)));
        window.clearTimeout(flashTimerRef.current);
        flashTimerRef.current = window.setTimeout(() => setFlash(new Set()), 4000);
        setMessage("他の利用者の変更を反映しました。");
      }
      const element = gridRef.current;
      if (element && draftRows.length && element.scrollTop > 0) element.scrollTop -= draftRows.length * GRID_ROW_HEIGHT;
      setDataset({ ...latest, rows: [] });
      setPageCache(pages);
      setDraftRows([]); setDirty({}); setErrors({});
    } catch (error) {
      if (queryKeyRef.current === startedQuery) setMessage(error.message);
    } finally {
      refreshingRef.current = false;
      if (pendingRefreshRef.current && !hasDirty()) softRefreshRef.current(pendingRefreshRef.current.quiet);
    }
  };
  useEffect(() => { softRefreshRef.current = softRefresh; recheckRef.current = recheckEditing; getRowAtRef.current = getRowAt; });
  // 編集中に届いた更新は、保存が終わってから取り込む。
  useEffect(() => {
    if (!pendingRefreshRef.current || Object.values(dirty).some(Boolean)) return undefined;
    const timer = window.setTimeout(() => { if (pendingRefreshRef.current) softRefreshRef.current(pendingRefreshRef.current.quiet); }, 600);
    return () => window.clearTimeout(timer);
  }, [dirty]);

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

  // 入力ルールを、保存する前にサーバーで判定して知らせる。
  const cancelValidation = () => {
    const state = validationRef.current;
    const pending = state.rows.size > 0 || Boolean(state.recheck);
    window.clearTimeout(state.timer);
    state.rows.clear();
    state.sequence += 1;
    state.generation += 1;
    state.recheck = null;
    return pending;
  };
  // 行の番号が変わる操作の後に、取りやめた判定をやり直す。
  const resumeValidation = (pending) => { if (pending) window.setTimeout(() => recheckRef.current(true), 600); };
  const startValidation = () => {
    const state = validationRef.current;
    state.sequence += 1;
    window.clearTimeout(state.timer);
    state.timer = window.setTimeout(async () => {
      const { sequence, generation, recheck } = state;
      const targets = [...state.rows];
      state.rows.clear();
      const results = [];
      try {
        for (let start = 0; start < targets.length; start += GRID_PAGE_SIZE) {
          const rows = targets.slice(start, start + GRID_PAGE_SIZE).map(([, row]) => validationItem(row, columns, dataset.primary_keys));
          const result = await api(`/api/data-editor/tables/${selectedId}/validate`, { method: "POST", headers: { "X-CSRF-Token": boot.csrf_token }, body: JSON.stringify({ rows }) });
          results.push(...result.rows);
        }
      } catch { state.recheck = null; return; /* 保存時に判定されるため、ここでは知らせない。 */ }
      if (state.generation !== generation) return;
      if (state.sequence !== sequence) {
        // 判定中に入力があれば、古い結果は捨てて、次の判定に含める。
        targets.forEach(([index, row]) => { if (!state.rows.has(index)) state.rows.set(index, row); });
        return;
      }
      state.recheck = null;
      const before = errorsRef.current;
      const after = replaceErrors(before, targets, results);
      setErrors((current) => replaceErrors(current, targets, results));
      const change = recheck && describeRecheck(before, after);
      if (change) setMessage(recheck.quiet ? change : `他の利用者がデータを更新しました。${change}`);
    }, 500);
  };
  const scheduleValidation = (rowIndex, row) => {
    if (!dataset?.has_rules || row.__conflicts) return;
    validationRef.current.rows.set(rowIndex, row);
    startValidation();
  };

  // 保存で他の行が入力ルールに合わなくなるなら、保存してよいか確かめる。
  const confirmImpact = async (item) => {
    if (!dataset.has_dependents) return true;
    let impact = [];
    try {
      ({ impact } = await api(`/api/data-editor/tables/${selectedId}/impact`, { method: "POST", headers: { "X-CSRF-Token": boot.csrf_token }, body: JSON.stringify({ rows: [item] }) }));
    } catch { return true; /* 調べられなくても、保存後に違反一覧で分かる。 */ }
    return !impact.length || window.confirm(impactQuestion(impact));
  };

  // 適用が始まった版の訂正なら、理由をたずねて保存し直す。取りやめたらnullを返す。
  const withCorrection = async (send) => {
    let reason = "";
    for (;;) {
      try { return await send(reason); }
      catch (error) {
        if (!error.correction) throw error;
        reason = askCorrection(error.correction, reason ? error.message : "過去の日に影響する変更です。");
        if (reason === null) return null;
      }
    }
  };

  const changeCell = (rowIndex, name, value) => {
    const original = getRowAt(rowIndex);
    if (original) scheduleValidation(rowIndex, { ...original, [name]: value, __base: original.__base || original });
    updateRowAt(rowIndex, (row) => calculateRow({ ...row, [name]: value, __base: row.__base || row }, columns, dataset?.lookup_maps));
    setDirty((current) => ({ ...current, [rowIndex]: true }));
    setErrors((current) => ({ ...current, [`${rowIndex}:${name}`]: undefined }));
  };

  const addRow = () => {
    resumeValidation(cancelValidation());
    const blank = Object.fromEntries(columns.map((column) => [column.name, column.type === "boolean" ? true : ""]));
    blank.__new = true;
    const calculated = calculateRow(blank, columns, dataset?.lookup_maps);
    setDraftRows((current) => [calculated, ...current]);
    setDirty((current) => Object.fromEntries([[0, true], ...Object.keys(current).map((key) => [Number(key) + 1, current[key]])]));
    setErrors((current) => Object.fromEntries(Object.entries(current).map(([key, value]) => { const [index, name] = key.split(":"); return [`${Number(index) + 1}:${name}`, value]; })));
    gridRef.current?.scrollTo({ top: 0, left: gridRef.current.scrollLeft });
  };

  const saveRow = async (row, rowIndex) => {
    if (saving[rowIndex] || !dirty[rowIndex]) return;
    if (row.__conflicts) { setMessage("競合している項目の値を選んでから保存してください。"); return; }
    resumeValidation(cancelValidation());
    const startedQuery = queryKey;
    const isCurrent = () => queryKeyRef.current === startedQuery;
    const finish = (next, text) => {
      if (!isCurrent()) return;
      updateRowAt(rowIndex, () => next);
      setDirty((current) => ({ ...current, [rowIndex]: false }));
      setMessage(text);
    };
    const headers = { "X-CSRF-Token": boot.csrf_token };
    let working = row;
    let combined = false;
    const stop = () => { if (isCurrent()) { updateRowAt(rowIndex, () => working); setMessage("保存を取りやめました。入力した内容はそのままです。"); } };
    setSaving((current) => ({ ...current, [rowIndex]: true }));
    setErrors((current) => Object.fromEntries(Object.entries(current).filter(([key]) => Number(key.split(":")[0]) !== rowIndex)));
    try {
      if (row.__new) {
        const values = Object.fromEntries(columns.filter((column) => column.editable).map((column) => [column.name, row[column.name]]));
        if (!await confirmImpact({ key: null, values })) { stop(); return; }
        const created = await withCorrection((reason) => api(`/api/data-editor/tables/${selectedId}/rows`, { method: "POST", headers, body: JSON.stringify({ values, reason }) }));
        if (!created) { stop(); return; }
        finish(created, "保存しました。");
        return;
      }
      const key = Object.fromEntries((dataset.primary_keys || []).map((name) => [name, row[name]]));
      let askedFor = null;
      for (let attempt = 0; ; attempt += 1) {
        const base = working.__base || working;
        const values = changedValues(base, working, columns);
        if (!Object.keys(values).length) { finish(base, combined ? "他の利用者の更新と同じ内容のため、最新の値を表示しました。" : "変更はありません。"); return; }
        // 競合して内容が変わったときは、改めて調べる。
        if (askedFor !== JSON.stringify(values)) {
          if (!await confirmImpact({ key, values })) { stop(); return; }
          askedFor = JSON.stringify(values);
        }
        try {
          const saved = await withCorrection((reason) => api(`/api/data-editor/tables/${selectedId}/rows`, { method: "PUT", headers, body: JSON.stringify({ key, values, version: base.version, reason }) }));
          if (!saved) { stop(); return; }
          finish(saved, combined ? "他の利用者の変更と統合して保存しました。" : "保存しました。");
          return;
        } catch (error) {
          if (error.status === 503 && attempt < MAX_MERGE_ATTEMPTS) {
            // 同時更新で処理が重なっただけなので、少し待ってやり直す。
            await new Promise((resolve) => window.setTimeout(resolve, 200 + Math.random() * 300));
            continue;
          }
          if (error.status !== 409 || !error.current) throw error;
          combined = true;
          const { row: merged, conflicts } = mergeRow(base, working, error.current, columns);
          working = calculateRow(merged, columns, dataset?.lookup_maps);
          const names = Object.keys(conflicts);
          if (!names.length && attempt < MAX_MERGE_ATTEMPTS) continue;
          if (!isCurrent()) return;
          updateRowAt(rowIndex, () => names.length ? { ...working, __conflicts: conflicts } : working);
          setMessage(names.length
            ? `他の利用者と同じ項目を変更しました。残す値を選んでから保存してください: ${names.map((name) => columns.find((column) => column.name === name)?.label || name).join("、")}`
            : "他の利用者の更新が続いています。少し待ってから、もう一度保存してください。");
          return;
        }
      }
    } catch (error) {
      if (!isCurrent()) return;
      if (working !== row) updateRowAt(rowIndex, () => working);
      const mapped = Object.fromEntries(Object.entries(error.fields || {}).map(([name, text]) => [`${rowIndex}:${name}`, text]));
      setErrors((current) => ({ ...current, ...mapped })); setMessage(error.message);
    } finally {
      if (isCurrent()) setSaving((current) => ({ ...current, [rowIndex]: false }));
    }
  };

  const chooseConflict = (rowIndex, name, value) => {
    updateRowAt(rowIndex, (row) => calculateRow({ ...row, [name]: value, __conflicts: resolveConflict(row.__conflicts, name) }, columns, dataset?.lookup_maps));
  };

  const scrollToConflict = (row) => {
    const index = columns.findIndex((column) => row.__conflicts?.[column.name]);
    if (index >= 0) gridRef.current?.scrollTo({ top: gridRef.current.scrollTop, left: Math.max(0, (index - 1) * GRID_COLUMN_WIDTH), behavior: "smooth" });
  };

  const cancelDraftRow = (row, rowIndex) => {
    resumeValidation(cancelValidation());
    setDraftRows((current) => current.filter((item) => item !== row));
    setDirty((current) => Object.fromEntries(Object.entries(current).filter(([key]) => Number(key) !== rowIndex).map(([key, value]) => [Number(key) > rowIndex ? Number(key) - 1 : key, value])));
    setErrors((current) => Object.fromEntries(Object.entries(current).filter(([key]) => Number(key.split(":")[0]) !== rowIndex).map(([key, value]) => { const [index, name] = key.split(":"); return [`${Number(index) > rowIndex ? Number(index) - 1 : index}:${name}`, value]; })));
  };

  const uploadCsv = async (file, dryRun, reason = "") => {
    const form = new FormData(); form.append("file", file); form.append("reason", reason);
    const response = await fetch(`/api/data-editor/tables/${selectedId}/import?dry_run=${dryRun}`, { method: "POST", credentials: "same-origin", headers: { "X-CSRF-Token": boot.csrf_token }, body: form });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : body.detail?.message || "CSVの処理に失敗しました。");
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
    if (!importFile || importPreview?.errors?.length || !confirmDiscard()) return;
    const reason = importPreview?.correction ? askCorrection(importPreview.correction, `適用が始まった版を${importPreview.correction.count}件変更します。`) : "";
    if (reason === null) return;
    setLoading(true);
    try {
      const result = await uploadCsv(importFile, false, reason); setImportPreview(result);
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
      if (!original || saving[rowIndex]) return;
      const next = { ...original, __base: original.__base || original };
      cells.forEach((value, columnOffset) => {
        const column = columns[startColumn + columnOffset];
        if (column?.editable) {
          next[column.name] = column.type === "boolean" ? ["true", "1", "yes", "はい"].includes(value.toLowerCase()) : value;
          if (next.__conflicts) next.__conflicts = resolveConflict(next.__conflicts, column.name);
          changedCells.push([rowIndex, column.name]);
        }
      });
      if (changedCells.some(([index]) => index === rowIndex)) changedRows.set(rowIndex, calculateRow(next, columns, dataset?.lookup_maps));
    });
    if (!changedRows.size) return;
    changedRows.forEach((row, rowIndex) => scheduleValidation(rowIndex, row));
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

  const errorGroups = useMemo(() => groupErrors(errors, columns), [errors, columns]);
  const goToCell = (rowIndex, columnIndex) => {
    if (columnIndex < 0) return;
    gridRef.current?.scrollTo({ top: Math.max(0, (rowIndex - 1) * GRID_ROW_HEIGHT), left: Math.max(0, (columnIndex - 1) * GRID_COLUMN_WIDTH) });
    const key = `${rowIndex}:${columnIndex}`;
    if (inputRefs.current[key]) { inputRefs.current[key].focus({ preventScroll: true }); return; }
    pendingFocusRef.current = key;
    updateGridViewport();
  };

  const currentTable = useMemo(() => boot?.tables.find((table) => String(table.id) === selectedId), [boot, selectedId]);
  const exportParams = new URLSearchParams({ keyword: search });
  if (filterQuery) exportParams.set("filters", filterQuery);
  const visiblePositionStart = rowCount ? Math.min(rowCount, Math.floor(Math.max(0, gridViewport.top - GRID_ROW_HEIGHT) / GRID_ROW_HEIGHT) + 1) : 0;
  const visiblePositionEnd = rowCount ? Math.min(rowCount, Math.ceil((Math.max(0, gridViewport.top - GRID_ROW_HEIGHT) + gridViewport.height) / GRID_ROW_HEIGHT)) : 0;
  const cachedRowCount = Object.values(pageCache).reduce((count, pageRows) => count + pageRows.length, 0);

  if (!boot && loading) return <div className="initial-loading">データ編集画面を読み込んでいます…</div>;
  return <div className="app-shell">
    <main>
      <aside><label>管理するテーブル</label><select value={selectedId} onChange={(event) => { if (!confirmDiscard()) return; setDataset(null); setPageCache({}); setDraftRows([]); setSelectedId(event.target.value); setColumnFilters({}); setOpenFilter(null); setImportPreview(null); }}>
        <option value="">選択してください</option>{boot?.tables.map((table) => <option key={table.id} value={table.id} disabled={!table.available}>{table.logical_name}{!table.available ? `（${table.unavailable_reason}）` : ""}</option>)}</select>
        {currentTable && <div className="table-info"><b>{currentTable.logical_name}</b><span className="access-badge">{currentTable.can_edit ? "編集できます" : "閲覧のみ"}</span><code>{currentTable.schema_name}.{currentTable.physical_name}</code><p>{currentTable.description}</p>{dataset?.period_protected && currentTable.can_edit && <p className="period-note">適用が始まった版は守られています。値を変えるときは、新しい適用開始日の行を足してください。{boot.user.role === "admin" && "誤りは、理由を付けて訂正できます。"}</p>}</div>}
        <a className="metadata-link" href={selectedId ? `/tables/${selectedId}` : "/tables"}>テーブル定義を見る →</a>
      </aside>
      <section className="workspace">
        <div className="toolbar"><form onSubmit={(event) => { event.preventDefault(); if (keyword !== search && confirmDiscard()) setSearch(keyword); }}><input className="search" placeholder="キーワード検索" value={keyword} onChange={(event) => setKeyword(event.target.value)} /><button>検索</button></form><div className="toolbar-actions">{dataset && <a className="toolbar-link" href={`/api/data-editor/tables/${selectedId}/export?${exportParams}`}>CSV出力</a>}{dataset && canEdit && <><input ref={fileInputRef} hidden type="file" accept=".csv,text/csv" onChange={previewCsv} /><button onClick={() => fileInputRef.current?.click()}>CSV取込</button></>}{dataset && boot?.user.role === "admin" && <a className="toolbar-link" href={`/audit-logs?entity_type=${encodeURIComponent(`data:${dataset.table.physical_name}`)}`}>変更履歴</a>}{dataset?.violation_count > 0 && <a className="toolbar-link violation-link" href={`/violations?table_id=${selectedId}`}>違反 {dataset.violation_count}件</a>}<button onClick={() => { if (confirmDiscard()) reloadRows(); }}>再読み込み</button>{canEdit && <button className="primary" disabled={!dataset || isSaving} onClick={addRow}>＋ 行を追加</button>}</div></div>
        {filterItems.length > 0 && <div className="filter-summary"><span>列フィルター</span>{filterItems.map((filter) => { const column = columns.find((item) => item.name === filter.column); return <button type="button" key={filter.column} onClick={() => clearColumnFilter(filter.column)} title="クリックして解除"><b>{column?.label || filter.column}</b> {filterDescription(filter, column)} <i>×</i></button>; })}<button type="button" className="clear-all-filters" onClick={() => { if (!confirmDiscard()) return; setColumnFilters({}); setOpenFilter(null); }}>すべて解除</button></div>}
        {message && <div className="message" role="status" onClick={() => setMessage("")}>{message}<span>×</span></div>}
        {importPreview && <section className={`import-preview ${importPreview.errors.length ? "has-errors" : ""}`}><div><strong>CSV取込プレビュー</strong><span>登録 {importPreview.insert_count}件・更新 {importPreview.update_count}件</span></div>{importPreview.errors.length ? <div className="import-errors">{importPreview.errors.map((item, index) => <p key={`${item.line}-${index}`}><b>{item.line ? `${item.line}行目` : "CSV"}</b>{item.message}{item.fields && Object.entries(item.fields).map(([name, text]) => <small key={name}>{name}: {text}</small>)}</p>)}</div> : <p>入力チェックに合格しました。全件をまとめて反映できます。</p>}{importPreview.correction && !importPreview.applied && <div className="import-impact"><strong>適用が始まった版を{importPreview.correction.count}件変更します。反映するときに、訂正の理由を入力します。</strong>{correctionLines(importPreview.correction).map((line) => <p key={line}>{line}</p>)}</div>}{importPreview.impact?.length > 0 && <div className="import-impact"><strong>反映すると、次の行が入力ルールに合わなくなります（違反一覧に出ます）。</strong>{impactLines(importPreview.impact).map((line) => <p key={line}>{line}</p>)}</div>}<div className="import-actions"><button onClick={() => { setImportPreview(null); setImportFile(null); }}>キャンセル</button>{!importPreview.errors.length && !importPreview.applied && <button className="primary" onClick={applyCsv}>一括反映する</button>}</div></section>}
        {!selectedId ? <div className="empty">{boot && !boot.tables.some((table) => table.available) ? "利用できるテーブルがありません。管理者に権限の設定を依頼してください。" : "左の「管理するテーブル」から選択してください。"}</div> : <div ref={gridRef} onScroll={onGridScroll} className={`grid-wrap ${loading ? "loading" : ""}`}>
          <table className="sheet virtual-sheet" style={{ width: Math.max(gridWidth, gridViewport.width) }}><thead><tr><th className="row-number">#</th>{leadingColumnWidth > 0 && <th className="column-spacer" style={{ width: leadingColumnWidth, minWidth: leadingColumnWidth }} aria-hidden="true" />}{renderedColumns.map((column) => <th key={column.name} className={openFilter === column.name ? "filter-open" : ""} title={[column.formula || column.description, column.restricted && "参照先を閲覧する権限がないため、値を表示できません。", column.options_restricted && "参照先を閲覧する権限がないため、選択肢を表示できません。", ...(column.rules || []).map((rule) => `入力ルール: ${rule}`)].filter(Boolean).join("\n")}>{column.calculated && <span className="formula-badge">ƒx</span>}{column.rules?.length > 0 && <span className="formula-badge">規則</span>}{column.label}{!column.nullable && <em>*</em>}<small>{column.name}{column.formula ? ` = ${column.formula}` : ""}</small>{!column.calculated && <button type="button" className={`column-filter-button ${columnFilters[column.name] ? "active" : ""}`} aria-label={`${column.label}をフィルター`} title="列フィルター" onClick={(event) => { event.stopPropagation(); setOpenFilter((current) => current === column.name ? null : column.name); }}>▼</button>}{openFilter === column.name && <ColumnFilterPanel key={column.name} column={column} initial={columnFilters[column.name]} onApply={(filter) => applyColumnFilter(column, filter)} onClear={() => clearColumnFilter(column.name)} onClose={() => setOpenFilter(null)} />}</th>)}{trailingColumnWidth > 0 && <th className="column-spacer" style={{ width: trailingColumnWidth, minWidth: trailingColumnWidth }} aria-hidden="true" />}{canEdit && <th className="actions">操作</th>}</tr></thead>
          <tbody>{visibleGrid.rowStart > 0 && <tr className="row-spacer" aria-hidden="true"><td colSpan={renderedColumns.length + 3} style={{ height: visibleGrid.rowStart * GRID_ROW_HEIGHT }} /></tr>}{renderedRows.map(({ row, rowIndex }) => row ? <tr key={row.__new ? `new-${rowIndex}` : dataset.primary_keys.map((name) => row[name]).join("|")} className={dirty[rowIndex] ? "dirty" : flash.has(rowKey(row)) ? "row-updated" : ""}><th className="row-number">{row.__new ? "新" : rowIndex - draftRows.length + 1}</th>{leadingColumnWidth > 0 && <td className="column-spacer" style={{ width: leadingColumnWidth, minWidth: leadingColumnWidth }} aria-hidden="true" />}{renderedColumns.map((column, renderedColumnIndex) => { const columnIndex = visibleGrid.columnStart + renderedColumnIndex; const conflict = row.__conflicts?.[column.name]; if (conflict) return <td key={column.name}><ConflictCell column={column} conflict={conflict} onChoose={(value) => chooseConflict(rowIndex, column.name, value)} /></td>; const violation = !errors[`${rowIndex}:${column.name}`] && row.__violations?.[column.name]; return <td key={column.name} className={errors[`${rowIndex}:${column.name}`] ? "has-error" : violation ? "has-violation" : undefined}><Cell column={column} value={row[column.name]} disabled={!canEdit || !column.editable || saving[rowIndex]} error={errors[`${rowIndex}:${column.name}`]} violation={violation} onChange={(value) => changeCell(rowIndex, column.name, value)} onPaste={(event) => pasteGrid(event, rowIndex, columnIndex)} onKeyDown={(event) => onCellKey(event, row, rowIndex, columnIndex)} inputRef={(element) => { inputRefs.current[`${rowIndex}:${columnIndex}`] = element; }} />{errors[`${rowIndex}:${column.name}`] && <span className="cell-error">{errors[`${rowIndex}:${column.name}`]}</span>}</td>; })}{trailingColumnWidth > 0 && <td className="column-spacer" style={{ width: trailingColumnWidth, minWidth: trailingColumnWidth }} aria-hidden="true" />}{canEdit && <td className="actions">{row.__conflicts ? <button className="conflict" onClick={() => scrollToConflict(row)}>競合 {Object.keys(row.__conflicts).length}件</button> : <button className="save" disabled={!dirty[rowIndex] || saving[rowIndex]} onClick={() => saveRow(row, rowIndex)}>保存</button>}{row.__new && <button className="cancel" disabled={isSaving} onClick={() => cancelDraftRow(row, rowIndex)}>取消</button>}</td>}</tr> : <tr key={`loading-${rowIndex}`} className="loading-row" aria-busy="true"><th className="row-number">{rowIndex - draftRows.length + 1}</th>{leadingColumnWidth > 0 && <td className="column-spacer" style={{ width: leadingColumnWidth, minWidth: leadingColumnWidth }} aria-hidden="true" />}{renderedColumns.map((column) => <td key={column.name}><span className="cell-skeleton" /></td>)}{trailingColumnWidth > 0 && <td className="column-spacer" style={{ width: trailingColumnWidth, minWidth: trailingColumnWidth }} aria-hidden="true" />}{canEdit && <td className="actions"><span className="loading-label">読込中</span></td>}</tr>)}{visibleGrid.rowEnd < rowCount && <tr className="row-spacer" aria-hidden="true"><td colSpan={renderedColumns.length + 3} style={{ height: (rowCount - visibleGrid.rowEnd) * GRID_ROW_HEIGHT }} /></tr>}</tbody></table>
          {!loading && dataset?.total === 0 && draftRows.length === 0 && <div className="empty">該当するデータがありません。</div>}
        </div>}
        {errorGroups.length > 0 && <section className="error-panel" aria-label="入力エラー">
          <strong>入力エラー {countErrors(errorGroups)}件<small>押すと、そのマスへ移動します。</small></strong>
          <div>{errorGroups.map(({ rowIndex, items }) => <p key={rowIndex}><b>{rowIndex < draftRows.length ? `追加した行（上から${rowIndex + 1}番目）` : `${rowIndex - draftRows.length + 1}行目`}</b>{items.map((item) => <button type="button" key={item.name} onClick={() => goToCell(rowIndex, item.columnIndex)}><i>{item.label}</i>{item.text}</button>)}</p>)}</div>
        </section>}
        {dataset && <footer><span>{dataset.total.toLocaleString()} 件中 {visiblePositionStart.toLocaleString()}–{visiblePositionEnd.toLocaleString()} 件付近</span><div><span className="cache-status">連続スクロール・{cachedRowCount.toLocaleString()}件取得済み</span><button disabled={gridViewport.top <= GRID_ROW_HEIGHT} onClick={() => gridRef.current?.scrollTo({ top: 0, left: gridRef.current.scrollLeft, behavior: "smooth" })}>先頭へ</button></div></footer>}
      </section>
    </main>
  </div>;
}

const dataEditorRoot = document.getElementById("data-editor-root");
const auditLogRoot = document.getElementById("audit-log-root");
if (dataEditorRoot) createRoot(dataEditorRoot).render(<App />);
if (auditLogRoot) createRoot(auditLogRoot).render(<AuditLogApp />);
