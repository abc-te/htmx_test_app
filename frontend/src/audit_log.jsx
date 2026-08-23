import React, { useEffect, useState } from "react";

import { api } from "./api";

const historyValue = (value) => {
  if (value === null || value === undefined || value === "") return "（空）";
  if (typeof value === "object") return JSON.stringify(value, null, 2);
  if (typeof value === "boolean") return value ? "はい" : "いいえ";
  return String(value);
};

export function AuditLogApp() {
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


