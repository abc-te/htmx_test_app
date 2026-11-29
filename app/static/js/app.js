document.body.addEventListener("htmx:configRequest", function (event) {
  const meta = document.querySelector('meta[name="csrf-token"]');
  if (meta && meta.content) {
    event.detail.headers["X-CSRF-Token"] = meta.content;
  }
});

// htmx 2は既定で4xxの応答を画面へ反映しない。入力エラー（400）は、エラー付きのフォームを表示する。
document.body.addEventListener("htmx:beforeSwap", function (event) {
  if (event.detail.xhr.status === 400) {
    event.detail.shouldSwap = true;
    event.detail.isError = false;
  }
});

const inlineFormSelector = ".column-edit-card, .row-edit-grid, .table-edit-card, .rule-form";

function revealForm(form, field) {
  form.scrollIntoView({ block: "center" });
  const input = field || form.querySelector("input:not([type=hidden]):not([disabled]), select, textarea");
  if (input) input.focus({ preventScroll: true });
}

// 開いた入力欄や入力エラーが画面の外にあると気付けないため、その位置へ移動する。
document.body.addEventListener("htmx:afterSettle", function (event) {
  const root = event.target;
  const error = root.querySelector(".field-error, .error-box, p.error");
  if (error && event.detail.xhr.status === 400) {
    const field = error.closest("label")?.querySelector("input, select, textarea");
    revealForm(field || error, field);
    return;
  }
  if (event.detail.requestConfig.verb !== "get") return;
  const form = root.matches(inlineFormSelector) ? root : root.querySelector(inlineFormSelector);
  if (form) revealForm(form);
});

// 追加用の入力欄を二重に開かない。
document.body.addEventListener("htmx:beforeRequest", function (event) {
  const path = event.detail.requestConfig.path;
  const selector = path.endsWith("/columns/new") ? "#column-row-new"
    : path.endsWith("/representative-values/new") ? "#value-row-new" : null;
  const existing = selector && document.querySelector(selector);
  if (!existing) return;
  event.preventDefault();
  revealForm(existing);
});

document.body.addEventListener("htmx:responseError", function (event) {
  const xhr = event.detail.xhr;
  if (xhr.getResponseHeader("HX-Trigger")) return;
  const messages = { 401: "ログインし直してください。", 403: "この操作を行う権限がありません。", 404: "対象のデータが見つかりません。", 409: "他の利用者が更新しました。画面を開き直してください。", 413: "ファイルが大きすぎます。" };
  showToast(messages[xhr.status] || "処理に失敗しました。時間をおいて、もう一度お試しください。", "error");
});

document.body.addEventListener("htmx:sendError", function () {
  showToast("サーバーに接続できませんでした。", "error");
});

function showToast(message, type = "success") {
  if (!message) return;
  const region = document.querySelector("#toast-region");
  if (!region) return;

  const toast = document.createElement("div");
  toast.className = `toast toast-${type}`;
  toast.setAttribute("role", type === "error" ? "alert" : "status");

  const text = document.createElement("span");
  text.textContent = message;
  toast.appendChild(text);

  const close = document.createElement("button");
  close.type = "button";
  close.className = "toast-close";
  close.setAttribute("aria-label", "通知を閉じる");
  close.textContent = "×";
  close.addEventListener("click", () => toast.remove());
  toast.appendChild(close);

  region.appendChild(toast);
  requestAnimationFrame(() => toast.classList.add("is-visible"));
  window.setTimeout(() => {
    toast.classList.remove("is-visible");
    window.setTimeout(() => toast.remove(), 180);
  }, 3500);
}

function applyColumnFilter() {
  const input = document.querySelector("#column-filter");
  const body = document.querySelector("#column-table-body");
  const count = document.querySelector("#column-filter-count");
  if (!input || !body || !count) return;

  const keyword = input.value.trim().toLocaleLowerCase();
  const rows = Array.from(body.querySelectorAll(":scope > tr"));
  let visible = 0;
  let total = 0;
  rows.forEach((row) => {
    const isEditing = Boolean(row.querySelector(".row-edit-grid, .column-edit-card"));
    const searchable = row.dataset.columnSearch;
    if (searchable !== undefined) total += 1;
    const matches = isEditing || !keyword || (searchable || "").toLocaleLowerCase().includes(keyword);
    row.hidden = !matches;
    if (matches && searchable !== undefined) visible += 1;
  });
  count.textContent = keyword ? `${visible} / ${total}件` : `${total}件`;
}

function proposalInputValue(input) {
  const type = input.dataset.fieldType;
  if (type === "checkbox") return input.checked;
  if (type === "number") return input.value === "" ? null : Number(input.value);
  return input.value.trim() === "" ? null : input.value.trim();
}

function collectProposalFields(container, selector) {
  const result = {};
  container.querySelectorAll(selector).forEach((input) => {
    result[input.dataset.field] = proposalInputValue(input);
  });
  return result;
}

function serializeChangeProposal() {
  const form = document.querySelector("#change-proposal-form");
  const output = document.querySelector("#proposal-json");
  if (!form || !output) return;
  const tableEditor = form.querySelector(".proposal-table-editor");
  const columns = Array.from(form.querySelectorAll(".proposal-column-editor")).map((editor) => ({
    // 名前を変えても同じ列とわかるように、今ある列のIDを送る。
    id: editor.dataset.columnId ? Number(editor.dataset.columnId) : null,
    ...collectProposalFields(editor, ".proposal-column-input"),
  }));
  output.value = JSON.stringify(
    {
      table: collectProposalFields(tableEditor, ".proposal-table-input"),
      columns,
    },
    null,
    2
  );
}

function refreshProposalColumn(editor) {
  const logicalName = editor.querySelector('[data-field="logical_column_name"]')?.value.trim();
  const physicalName = editor.querySelector('[data-field="physical_column_name"]')?.value.trim();
  const title = editor.querySelector(".proposal-column-title");
  if (title) title.textContent = logicalName || physicalName || "名称未入力";

  const columnKind = editor.querySelector('[data-field="column_kind"]')?.value;
  const calculationField = editor.querySelector(".proposal-field-calculation_formula");
  if (calculationField) calculationField.hidden = columnKind !== "calculated";

  const isForeignKey = editor.querySelector('[data-field="is_foreign_key"]')?.checked;
  editor.querySelectorAll(".proposal-field-foreign_table_name, .proposal-field-foreign_column_name").forEach((field) => {
    field.hidden = !isForeignKey;
  });
}

function refreshProposalColumns() {
  document.querySelectorAll("#proposal-column-list .proposal-column-editor").forEach((editor, index) => {
    const number = editor.querySelector(".proposal-column-number");
    if (number) number.textContent = `列 ${index + 1}`;
    refreshProposalColumn(editor);
  });
}

function refreshColumnMetadataEditor(editor) {
  const columnKind = editor.querySelector('[name="column_kind"]')?.value;
  const calculation = editor.querySelector(".column-edit-calculation");
  if (calculation) calculation.hidden = columnKind !== "calculated";

  const isForeignKey = editor.querySelector('[name="is_foreign_key"]')?.checked;
  const foreignKeyFields = editor.querySelector(".column-edit-foreign");
  if (foreignKeyFields) foreignKeyFields.hidden = !isForeignKey;
}

function refreshColumnMetadataEditors() {
  document.querySelectorAll(".column-edit-card").forEach(refreshColumnMetadataEditor);
}

document.body.addEventListener("input", function (event) {
  if (event.target.matches("#column-filter")) applyColumnFilter();
  const proposalColumn = event.target.closest(".proposal-column-editor");
  if (proposalColumn) refreshProposalColumn(proposalColumn);
  const columnEditor = event.target.closest(".column-edit-card");
  if (columnEditor) refreshColumnMetadataEditor(columnEditor);
});

document.body.addEventListener("change", function (event) {
  const proposalColumn = event.target.closest(".proposal-column-editor");
  if (proposalColumn) refreshProposalColumn(proposalColumn);
  const columnEditor = event.target.closest(".column-edit-card");
  if (columnEditor) refreshColumnMetadataEditor(columnEditor);
});

document.body.addEventListener("click", function (event) {
  const addButton = event.target.closest("#proposal-add-column");
  if (addButton) {
    const template = document.querySelector("#proposal-column-template");
    const list = document.querySelector("#proposal-column-list");
    if (!template || !list) return;
    const editor = template.content.firstElementChild.cloneNode(true);
    list.appendChild(editor);
    refreshProposalColumns();
    editor.querySelector('[data-field="physical_column_name"]')?.focus();
    return;
  }

  const removeButton = event.target.closest(".proposal-remove-column");
  if (removeButton) {
    const editor = removeButton.closest(".proposal-column-editor");
    if (!editor) return;
    if (
      editor.dataset.existing === "true" &&
      !window.confirm("この列を削除候補にしますか？ 保存後も実際のDBには自動適用されません。")
    ) {
      return;
    }
    editor.remove();
    refreshProposalColumns();
  }
});

document.body.addEventListener("submit", function (event) {
  if (event.target.matches("#change-proposal-form")) serializeChangeProposal();
}, true);

document.body.addEventListener("htmx:afterSwap", applyColumnFilter);
document.body.addEventListener("htmx:afterSwap", refreshColumnMetadataEditors);
document.body.addEventListener("htmx:afterSwap", refreshProposalColumns);
document.body.addEventListener("showToast", function (event) {
  const detail = event.detail || {};
  showToast(detail.message, detail.type || "success");
});

const toastMessages = {
  "table-created": "テーブル情報を追加しました。",
  "table-updated": "テーブル情報を更新しました。",
  "table-disabled": "テーブル定義を管理対象から外しました。",
};
const currentUrl = new URL(window.location.href);
const toastKey = currentUrl.searchParams.get("toast");
if (toastKey && toastMessages[toastKey]) {
  showToast(toastMessages[toastKey]);
  currentUrl.searchParams.delete("toast");
  window.history.replaceState({}, "", `${currentUrl.pathname}${currentUrl.search}${currentUrl.hash}`);
}

// サーバーはUTCで返すため、利用者の地域の時刻で表示する。
function localizeTimes() {
  document.querySelectorAll("time[datetime]").forEach((element) => {
    // タイムゾーンのない値（SQLite）は変換しない。
    if (!/(Z|[+-]\d\d:\d\d)$/.test(element.dateTime)) return;
    element.textContent = new Intl.DateTimeFormat("ja-JP", { dateStyle: "medium", timeStyle: "short" }).format(new Date(element.dateTime));
  });
}
document.body.addEventListener("htmx:afterSettle", localizeTimes);

localizeTimes();
applyColumnFilter();
refreshProposalColumns();
refreshColumnMetadataEditors();
