document.body.addEventListener("htmx:configRequest", function (event) {
  const meta = document.querySelector('meta[name="csrf-token"]');
  if (meta && meta.content) {
    event.detail.headers["X-CSRF-Token"] = meta.content;
  }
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
  const columns = Array.from(form.querySelectorAll(".proposal-column-editor")).map((editor) =>
    collectProposalFields(editor, ".proposal-column-input")
  );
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

applyColumnFilter();
refreshProposalColumns();
refreshColumnMetadataEditors();
