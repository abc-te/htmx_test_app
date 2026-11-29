// テーブル詳細のタブ。JavaScriptが使えない場合は、すべての内容を縦に並べて表示する。
(function () {
  const tabs = Array.from(document.querySelectorAll("[data-tab]"));
  if (!tabs.length) return;
  const panel = (tab) => document.getElementById(`panel-${tab.dataset.tab}`);

  function select(tab, focus) {
    tabs.forEach((item) => {
      const selected = item === tab;
      item.setAttribute("aria-selected", String(selected));
      item.tabIndex = selected ? 0 : -1;
      panel(item).hidden = !selected;
    });
    if (focus) tab.focus();
  }

  function selectFromHash() {
    select(tabs.find((tab) => `#${tab.dataset.tab}` === window.location.hash) || tabs[0]);
  }

  tabs.forEach((tab, index) => {
    tab.addEventListener("click", function () {
      select(tab);
      window.history.replaceState(null, "", `#${tab.dataset.tab}`);
    });
    tab.addEventListener("keydown", function (event) {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
      if (!step) return;
      event.preventDefault();
      tabs[(index + step + tabs.length) % tabs.length].click();
      tabs[(index + step + tabs.length) % tabs.length].focus();
    });
  });
  window.addEventListener("hashchange", selectFromHash);
  document.querySelector(".detail-tabs").hidden = false;
  selectFromHash();

  // 追加や取り込みの後も、タブの件数を合わせる。
  document.body.addEventListener("htmx:afterSettle", function () {
    const counts = {
      columns: document.querySelectorAll("#column-table-body [data-column-search]").length,
      rules: Number(document.querySelector("#input-rules")?.dataset.count),
    };
    Object.entries(counts).forEach(([name, count]) => {
      const badge = document.querySelector(`[data-tab="${name}"] [data-tab-count]`);
      if (badge && !Number.isNaN(count)) badge.textContent = count;
    });
  });
})();

// 式を書かずに入力ルールを作るフォーム。フォームはhtmxで差し替わるため、イベントは親で受ける。
(function () {
  const $ = (form, selector) => form.querySelector(selector);
  const currentKind = (form) => $(form, "input[name=kind]:checked")?.value || "range";
  const optionText = (select) => select?.selectedOptions[0]?.value ? select.selectedOptions[0].textContent.trim() : "";
  const numberWords = { ">=": "以上", "<=": "以下", ">": "より大きい値", "<": "未満", "=": "と同じ値", "!=": "と異なる値" };
  const dateWords = { ">=": "以降", "<=": "以前", ">": "より後", "<": "より前", "=": "と同じ日", "!=": "と異なる日" };
  const calcWords = { "*": "×", "/": "÷", "+": "＋", "-": "－" };

  function fill(select, items, placeholder) {
    const selected = select.value || select.dataset.selected || "";
    select.replaceChildren(new Option(placeholder, ""), ...items.map((item) => new Option(item.label, item.name)));
    select.value = items.some((item) => item.name === selected) ? selected : "";
    select.dataset.selected = "";
  }

  function preview(form, body, target, family, words) {
    if (!target) return "";
    const parts = $(form, "[name=required_value]").checked ? ["空欄以外"] : [];
    if (currentKind(form) === "range") {
      const [min, max] = ["min", "max"].map((name) => $(form, `[name=${name}]`).value.trim());
      if (min) parts.push(`${min}${words[">="]}`);
      if (max) parts.push(`${max}${words["<="]}`);
    } else {
      const column = optionText($(body, "[name=other_column], [name=lookup_result]"));
      if (!column) return "";
      let operand = currentKind(form) === "compare" ? `「${column}」` : `${optionText($(body, "[name=lookup_table]"))}の「${column}」`;
      const calc = family === "number" ? $(body, "[name=calc]").value : "";
      if (calc) operand = `（${operand}${calcWords[calc]}${$(body, "[name=calc_value]").value || "？"}）`;
      parts.push(`${operand}${words[$(body, "[name=operator]").value]}`);
    }
    return parts.length ? `保存できる条件：「${target}」は${parts.join("、")}` : "";
  }

  function refresh(form, changed) {
    const options = JSON.parse($(form, "#rule-options").textContent);
    const kind = currentKind(form);
    const target = $(form, "[data-target]").selectedOptions[0];
    const family = target?.dataset.family || "";
    const words = family === "date" ? dateWords : numberWords;
    // 使わない入力欄は送らない（同じ名前の欄が複数あるため）。
    form.querySelectorAll(".rule-body[data-kind]").forEach((body) => {
      const active = body.dataset.kind === kind;
      body.hidden = !active;
      body.querySelectorAll("input, select, textarea").forEach((input) => { input.disabled = !active; });
    });
    form.querySelectorAll("[data-not-formula]").forEach((element) => { element.hidden = kind === "formula"; });
    if (changed?.name === "kind" && kind === "formula") $(form, "[data-names]").open = true;
    const body = $(form, `.rule-body[data-kind="${kind}"]`);

    form.querySelectorAll("[data-limit]").forEach((input) => { input.type = family === "date" ? "date" : "text"; input.inputMode = "decimal"; });
    form.querySelectorAll("[data-operators] option").forEach((option) => {
      option.textContent = words[option.value];
      // 文字や「はい・いいえ」は大小を比べない。
      option.disabled = !["number", "date", ""].includes(family) && !["=", "!="].includes(option.value);
    });
    form.querySelectorAll("[data-operators]").forEach((select) => { if (select.selectedOptions[0]?.disabled) select.value = "="; });
    form.querySelectorAll("[data-number-only]").forEach((element) => {
      element.hidden = family !== "number";
      if (family !== "number") element.querySelectorAll("select, input").forEach((input) => { input.disabled = true; });
    });
    form.querySelectorAll("[data-comparable] option[value]:not([value=''])").forEach((option) => {
      option.disabled = Boolean(family) && (option.dataset.family !== family || option.value === target?.dataset.name);
    });

    if (kind === "lookup") {
      const reference = options.columns.find((column) => column.name === $(body, "[name=lookup_reference]").value);
      const [table, key, result] = ["lookup_table", "lookup_key", "lookup_result"].map((name) => $(body, `[name=${name}]`));
      fill(table, options.tables, "選択してください");
      // 参照の設定がある列を選んだら、参照先を自動で選ぶ。
      if (changed?.name === "lookup_reference" && reference?.foreign_table) table.value = reference.foreign_table;
      const chosen = options.tables.find((item) => item.name === table.value);
      fill(key, (chosen?.columns || []).filter((column) => column.unique && (!reference || column.family === reference.family)), "選択してください");
      if (changed?.name === "lookup_reference" && reference?.foreign_column) key.value = reference.foreign_column;
      if (!key.value && key.options.length === 2) key.selectedIndex = 1;
      fill(result, (chosen?.columns || []).filter((column) => !family || column.family === family), "選択してください");
    }
    const calc = $(body, "[name=calc]");
    if (calc) $(body, "[name=calc_value]").hidden = !calc.value;
    $(form, "[data-preview]").textContent = kind === "formula" ? "" : preview(form, body, target?.value ? target.textContent.trim() : "", family, words);
  }

  const refreshFrom = (event) => {
    const form = event.target.closest("#rule-form");
    if (form) refresh(form, event.target);
  };
  document.addEventListener("change", refreshFrom);
  document.addEventListener("input", (event) => { if (event.target.matches("#rule-form input[type=text], #rule-form input:not([type])")) refreshFrom(event); });
  document.body.addEventListener("htmx:afterSettle", () => { const form = document.querySelector("#rule-form"); if (form) refresh(form); });
})();
