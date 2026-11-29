// 実データ権限管理。ページ内のフォームはhtmxで差し替わるため、イベントは親で受ける。
(function () {
  const boxes = (card, kind) => Array.from(card.querySelectorAll(`input[type=checkbox][name^="${kind}_"]`));
  const level = (card) => card.querySelector('input[type=radio]:checked')?.value || "none";
  const state = (card) => JSON.stringify([
    level(card),
    ...["visible", "editable"].map((kind) => boxes(card, kind).filter((box) => box.checked && !box.disabled).map((box) => box.value)),
  ]);

  function refresh(card) {
    const current = level(card);
    boxes(card, "visible").forEach((box) => { box.disabled = current === "none"; });
    boxes(card, "editable").forEach((box) => { box.disabled = current !== "edit"; });
    const total = card.querySelectorAll("tbody tr").length;
    const required = total - boxes(card, "visible").length;
    const visible = required + boxes(card, "visible").filter((box) => box.checked).length;
    const editable = boxes(card, "editable").filter((box) => box.checked).length;
    card.querySelector("[data-permission-summary]").textContent =
      current === "none" ? "" : current === "view" ? `${total}列のうち${visible}列を表示` : `${total}列のうち${visible}列を表示、${editable}列を編集可`;
  }

  function changedCards() {
    return Array.from(document.querySelectorAll("[data-permission-card]")).filter((card) => state(card) !== card.dataset.initial);
  }

  function refreshStatus() {
    const status = document.querySelector("[data-permission-status]");
    if (!status) return;
    const count = changedCards().length;
    status.textContent = count ? `${count}件のテーブルを変更中（未保存）` : "変更はありません";
    document.querySelector("#permission-form [type=submit]").disabled = !count;
  }

  function initialize() {
    document.querySelectorAll("[data-permission-card]").forEach((card) => {
      refresh(card);
      // エラーで差し戻されたときは、入力済みの変更を未保存として扱う。
      if (!card.dataset.initial) card.dataset.initial = state(card);
    });
    refreshStatus();
  }

  document.addEventListener("change", function (event) {
    const picker = event.target.closest("[data-permission-user]");
    if (picker) {
      if (changedCards().length && !window.confirm("保存していない変更があります。破棄して切り替えますか？")) {
        picker.value = Array.from(picker.options).find((option) => option.defaultSelected)?.value;
        return;
      }
      leaving = true;
      picker.form.submit();
      return;
    }
    const card = event.target.closest("[data-permission-card]");
    if (!card) return;
    const { name, value, checked, type } = event.target;
    if (type === "radio") {
      // 列を個別に選んでいなければ、選んだ権限に合わせてすべての列を対象にする。
      if (value !== "none" && !boxes(card, "visible").some((box) => box.checked)) boxes(card, "visible").forEach((box) => { box.checked = true; });
      if (value === "edit" && !boxes(card, "editable").some((box) => box.checked)) {
        const hidden = new Set(boxes(card, "visible").filter((box) => !box.checked).map((box) => box.value));
        boxes(card, "editable").forEach((box) => { box.checked = !hidden.has(box.value); });
      }
    } else if (name.startsWith("editable_") && checked) {
      boxes(card, "visible").filter((box) => box.value === value).forEach((box) => { box.checked = true; });
    } else if (name.startsWith("visible_") && !checked) {
      boxes(card, "editable").filter((box) => box.value === value).forEach((box) => { box.checked = false; });
    }
    refresh(card);
    refreshStatus();
  });

  document.addEventListener("input", function (event) {
    if (!event.target.matches(".permission-filter")) return;
    const keyword = event.target.value.trim().toLocaleLowerCase();
    document.querySelectorAll("[data-permission-card]").forEach((card) => {
      card.hidden = !card.dataset.name.toLocaleLowerCase().includes(keyword);
    });
  });

  document.addEventListener("keydown", function (event) {
    if (event.target.matches?.(".permission-filter") && event.key === "Enter") event.preventDefault();
  });

  let leaving = false;
  window.addEventListener("beforeunload", function (event) {
    if (!leaving && changedCards().length) event.preventDefault();
  });
  document.body.addEventListener("htmx:afterSettle", initialize);
  initialize();
})();
