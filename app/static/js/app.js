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
    const isEditing = Boolean(row.querySelector(".row-edit-grid"));
    const searchable = row.dataset.columnSearch;
    if (searchable !== undefined) total += 1;
    const matches = isEditing || !keyword || (searchable || "").toLocaleLowerCase().includes(keyword);
    row.hidden = !matches;
    if (matches && searchable !== undefined) visible += 1;
  });
  count.textContent = keyword ? `${visible} / ${total}件` : `${total}件`;
}

document.body.addEventListener("input", function (event) {
  if (event.target.matches("#column-filter")) applyColumnFilter();
});

document.body.addEventListener("htmx:afterSwap", applyColumnFilter);
document.body.addEventListener("showToast", function (event) {
  const detail = event.detail || {};
  showToast(detail.message, detail.type || "success");
});

const toastMessages = {
  "table-created": "テーブル情報を追加しました。",
  "table-updated": "テーブル情報を更新しました。",
  "table-disabled": "テーブル情報を無効化しました。",
};
const currentUrl = new URL(window.location.href);
const toastKey = currentUrl.searchParams.get("toast");
if (toastKey && toastMessages[toastKey]) {
  showToast(toastMessages[toastKey]);
  currentUrl.searchParams.delete("toast");
  window.history.replaceState({}, "", `${currentUrl.pathname}${currentUrl.search}${currentUrl.hash}`);
}

applyColumnFilter();
