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
      const basis = currentKind(form) === "lookup" && $(body, "[name=lookup_basis]");
      if (basis?.value) operand += `（${basis.selectedOptions[0].textContent.trim().replace("の日に有効な値", "の時点")}）`;
      const calc = family === "number" ? $(body, "[name=calc]").value : "";
      if (calc) operand = `（${operand}${calcWords[calc]}${$(body, "[name=calc_value]").value || "？"}）`;
      parts.push(`${operand}${words[$(body, "[name=operator]").value]}`);
    }
    return parts.length ? `保存できる条件：「${target}」は${parts.join("、")}` : "";
  }

  // ---- 計算結果の範囲
  const calculations = new WeakMap();
  const calcText = { "+": "＋ 足す", "-": "－ 引く", "*": "× 掛ける", "/": "÷ 割る" };

  function calculation(form, options) {
    if (!calculations.has(form)) {
      const state = JSON.parse($(form, "#rule-calculation").textContent);
      state.options = options;
      if (!state.terms.length) state.terms = [{ kind: "column", value: "" }];
      calculations.set(form, state);
      renderCalculation(form);
    }
    return calculations.get(form);
  }

  function element(tag, properties = {}, children = []) {
    const node = Object.assign(document.createElement(tag), properties);
    node.append(...children);
    return node;
  }

  function choose(label, items, value, onChange) {
    const select = element("select", { ariaLabel: label }, [new Option(label, ""), ...items.map((item) => new Option(item.label, item.name))]);
    select.value = items.some((item) => item.name === value) ? value : "";
    select.addEventListener("change", () => onChange(select.value));
    return select;
  }

  function termInputs(form, term, rerender) {
    const { options } = calculations.get(form);
    const numbers = (columns) => columns.filter((column) => column.family === "number");
    const update = (values) => { Object.assign(term, values); rerender(); };
    if (term.kind === "number") {
      const input = element("input", { value: term.value || "", inputMode: "decimal", placeholder: "数", ariaLabel: "数" });
      input.addEventListener("input", () => { term.value = input.value.trim(); syncCalculation(form); });
      return [input];
    }
    if (term.kind === "column") return [choose("列を選ぶ", numbers(options.columns), term.value, (value) => update({ value }))];
    if (term.kind === "sum" || term.kind === "count") return aggregateInputs(form, term, options, update, rerender);
    if (term.kind === "asof") return asofInputs(form, term, options, update, rerender);
    if (term.kind !== "lookup") return [];
    const table = options.tables.find((item) => item.name === term.table);
    const reference = options.columns.find((column) => column.name === term.reference);
    const keys = (table?.columns || []).filter((column) => column.unique && (!reference || column.family === reference.family));
    return [
      choose("この表の列で探す", options.columns, term.reference, (value) => {
        const column = options.columns.find((item) => item.name === value);
        update({ reference: value, ...(column?.foreign_table ? { table: column.foreign_table, key: column.foreign_column } : {}) });
      }),
      choose("別の表", options.tables, term.table, (value) => {
        const unique = (options.tables.find((item) => item.name === value)?.columns || []).filter((column) => column.unique && (!reference || column.family === reference.family));
        update({ table: value, key: unique.length === 1 ? unique[0].name : "", result: "" });
      }),
      choose("別の表で探す列", keys, term.key, (value) => update({ key: value })),
      choose("使う値の列", numbers(table?.columns || []), term.result, (value) => update({ result: value })),
    ];
  }

  // 適用期間を設定した表の、ある日に有効な値。
  function asofInputs(form, term, options, update, rerender) {
    const tables = options.tables.filter((item) => item.period_keys.length);
    const dates = options.columns.filter((column) => column.family === "date");
    if (!tables.length) return [element("small", { className: "muted", textContent: "適用期間を設定した表がありません。その表の「テーブル定義」の「概要」で設定してください。" })];
    if (!dates.length) return [element("small", { className: "muted", textContent: "この表には、日付の列がありません。" })];
    if (!term.basis && dates.length === 1) term.basis = dates[0].name;
    const table = tables.find((item) => item.name === term.table);
    const inputs = [
      choose("いつの値か（日付の列）", dates, term.basis, (value) => update({ basis: value })),
      choose("別の表", tables, term.table, (value) => {
        const chosen = tables.find((item) => item.name === value);
        // 同じ参照先を持つ列、なければ同じ名前の列を初期値にする。
        const conditions = (chosen?.period_keys || []).map((name) => {
          const key = chosen.columns.find((column) => column.name === name);
          const own = options.columns.find((column) => key?.foreign_table && column.foreign_table === key.foreign_table && column.foreign_column === key.foreign_column)
            || options.columns.find((column) => column.name === name && column.family === key?.family);
          return { column: name, kind: "column", value: own?.name || "" };
        });
        update({ table: value, result: "", conditions });
      }),
      choose("使う値の列", (table?.columns || []).filter((column) => column.family === "number"), term.result, (value) => update({ result: value })),
    ];
    const box = element("div", { className: "rule-conditions" });
    (term.conditions || []).forEach((condition) => {
      const column = table?.columns.find((item) => item.name === condition.column);
      const row = element("div", { className: "rule-term" });
      row.append(
        element("span", { textContent: `「${column?.label || condition.column}」` }),
        kindSelect(condition, [["column", "がこの表の列と同じ"], ["value", "が決まった値"]], (kind) => { Object.assign(condition, { kind, value: "" }); rerender(); }),
      );
      if (condition.kind === "value") {
        const input = element("input", { value: condition.value || "", placeholder: "値", ariaLabel: "版を区別する値" });
        input.addEventListener("input", () => { condition.value = input.value.trim(); syncCalculation(form); });
        row.append(input);
      } else {
        row.append(choose("この表の列", options.columns.filter((item) => !column || item.family === column.family), condition.value, (value) => { condition.value = value; rerender(); }));
      }
      box.append(row);
    });
    if (box.children.length) inputs.push(box);
    return inputs;
  }

  // 別の表（この表自身も可）の合計・件数。
  function aggregateInputs(form, term, options, update, rerender) {
    const table = options.tables.find((item) => item.name === term.table);
    term.conditions = term.conditions || [];
    const tables = options.tables.map((item) => item.name === options.own_table ? { ...item, label: `${item.label}（この表）` } : item);
    const inputs = [choose("集計する表", tables, term.table, (value) => {
      // この表を参照する列があれば、それを条件の初期値にする。
      const columns = options.tables.find((item) => item.name === value)?.columns || [];
      const link = columns.find((column) => column.foreign_table === options.own_table && options.columns.some((item) => item.name === column.foreign_column));
      update({ table: value, result: "", conditions: link && value !== options.own_table ? [{ column: link.name, kind: "column", value: link.foreign_column }] : [] });
    })];
    if (term.kind === "sum") inputs.push(choose("合計する列", (table?.columns || []).filter((column) => column.family === "number"), term.result, (value) => update({ result: value })));
    const box = element("div", { className: "rule-conditions" });
    if (table && !term.conditions.length) box.append(element("small", { className: "muted", textContent: "条件がないので、表全体を集計します。" }));
    term.conditions.forEach((condition, index) => {
      const column = table?.columns.find((item) => item.name === condition.column);
      const row = element("div", { className: "rule-term" });
      row.append(
        choose("条件の列", table?.columns || [], condition.column, (value) => {
          // この表自身を集計するときは、同じ列の値が同じ行を初期値にする。
          const same = options.columns.some((item) => item.name === value);
          Object.assign(condition, { column: value, kind: "column", value: term.table === options.own_table && same ? value : condition.value });
          rerender();
        }),
        kindSelect(condition, [["column", "がこの表の列と同じ"], ["value", "が決まった値"]], (kind) => { Object.assign(condition, { kind, value: "" }); rerender(); }),
      );
      if (condition.kind === "value") {
        const input = element("input", { value: condition.value || "", placeholder: "値", ariaLabel: "条件の値" });
        input.addEventListener("input", () => { condition.value = input.value.trim(); syncCalculation(form); });
        row.append(input);
      } else {
        row.append(choose("この表の列", options.columns.filter((item) => !column || item.family === column.family), condition.value, (value) => { condition.value = value; rerender(); }));
      }
      const remove = element("button", { type: "button", className: "danger-button", textContent: "×", ariaLabel: "この条件を外す" });
      remove.addEventListener("click", () => { term.conditions.splice(index, 1); rerender(); });
      row.append(remove);
      box.append(row);
    });
    if (table && term.conditions.length < 3) {
      const add = element("button", { type: "button", textContent: "＋ 条件を追加" });
      add.addEventListener("click", () => { term.conditions.push({ column: "", kind: "column", value: "" }); rerender(); });
      box.append(add);
    }
    inputs.push(box);
    return inputs;
  }

  function kindSelect(term, kinds, rerender) {
    const select = element("select", { ariaLabel: "値の種類" }, kinds.map(([value, label]) => new Option(label, value)));
    select.value = term?.kind || "";
    select.addEventListener("change", () => rerender(select.value));
    return select;
  }

  const TERM_KINDS = [["column", "この表の列"], ["lookup", "別の表の値（今）"], ["asof", "別の表の値（その日）"], ["sum", "別の表の合計"], ["count", "別の表の件数"], ["number", "決まった数"]];

  function renderCalculation(form) {
    const state = calculations.get(form);
    const rerender = () => renderCalculation(form);
    $(form, "[data-terms]").replaceChildren(...state.terms.map((term, index) => {
      const row = element("div", { className: "rule-term" });
      if (index) {
        term.operator = term.operator || "*";
        const operator = element("select", { ariaLabel: "計算の種類" }, Object.entries(calcText).map(([value, label]) => new Option(label, value)));
        operator.value = term.operator;
        operator.addEventListener("change", () => { term.operator = operator.value; syncCalculation(form); });
        row.append(operator);
      }
      row.append(kindSelect(term, TERM_KINDS, (kind) => { state.terms[index] = { kind, operator: term.operator }; rerender(); }), ...termInputs(form, term, rerender));
      if (index) {
        const remove = element("button", { type: "button", className: "danger-button", textContent: "×", ariaLabel: "この計算を外す" });
        remove.addEventListener("click", () => { state.terms.splice(index, 1); rerender(); });
        row.append(remove);
      }
      return row;
    }));
    $(form, "[data-add-term]").hidden = state.terms.length >= 8;
    ["limit_min", "limit_max"].forEach((name) => {
      const row = element("div", { className: "rule-term" });
      row.append(kindSelect(state[name], [["", "指定しない"], ["number", "決まった数"], ["column", "この表の列"], ["lookup", "別の表の値（今）"], ["asof", "別の表の値（その日）"], ["sum", "別の表の合計"], ["count", "別の表の件数"]], (kind) => { state[name] = kind ? { kind } : null; rerender(); }));
      if (state[name]) row.append(...termInputs(form, state[name], rerender));
      $(form, `[data-limit-term="${name}"]`).replaceChildren(row);
    });
    syncCalculation(form);
  }

  function syncCalculation(form) {
    const state = calculations.get(form);
    $(form, "[name=terms]").value = JSON.stringify(state.terms);
    ["limit_min", "limit_max"].forEach((name) => { $(form, `[name=${name}]`).value = JSON.stringify(state[name]); });
    showCalculationPreview(form);
  }

  function termText(state, term) {
    if (!term) return "";
    if (term.kind === "number") return term.value || "？";
    if (term.kind === "column") return `「${state.options.columns.find((column) => column.name === term.value)?.label || "？"}」`;
    const table = state.options.tables.find((item) => item.name === term.table);
    const columnLabel = (name) => table?.columns.find((column) => column.name === name)?.label || "？";
    if (term.kind === "sum" || term.kind === "count") {
      const own = (name) => state.options.columns.find((column) => column.name === name)?.label || "？";
      const matches = (term.conditions || []).map((condition) => condition.kind === "column" && columnLabel(condition.column) === own(condition.value)
        ? `${columnLabel(condition.column)}が同じ`
        : `${columnLabel(condition.column)}が「${condition.kind === "column" ? own(condition.value) : condition.value || "？"}」`);
      const text = term.kind === "sum" ? `${table?.label || "？"}の「${columnLabel(term.result)}」の合計` : `${table?.label || "？"}の件数`;
      return matches.length ? `${text}（${matches.join("、")}）` : text;
    }
    if (term.kind === "asof") {
      const basis = state.options.columns.find((column) => column.name === term.basis)?.label || "？";
      const notes = [`「${basis}」の時点`, ...(term.conditions || []).filter((condition) => condition.kind === "value").map((condition) => `${columnLabel(condition.column)}が「${condition.value || "？"}」`)];
      return `${table?.label || "？"}の「${columnLabel(term.result)}」（${notes.join("、")}）`;
    }
    return `${table?.label || "？"}の「${table?.columns.find((column) => column.name === term.result)?.label || "？"}」`;
  }

  function showCalculationPreview(form) {
    if (currentKind(form) !== "calculate") return;
    const state = calculations.get(form);
    let text = "計算式の結果";
    if ($(form, "[name=calc_mode]:checked").value === "terms") {
      text = state.terms.reduce((current, term, index) => {
        if (!index) return termText(state, term);
        const wrap = "*/".includes(term.operator) && state.terms.slice(1, index).some((item) => "+-".includes(item.operator));
        return `${wrap ? `（${current}）` : current}${calcWords[term.operator]}${termText(state, term)}`;
      }, "");
      text += " の計算結果";
    }
    const limits = [state.limit_min && `${termText(state, state.limit_min)}以上`, state.limit_max && `${termText(state, state.limit_max)}以下`].filter(Boolean);
    $(form, "[data-preview]").textContent = limits.length ? `保存できる条件：${text}は${limits.join("、")}` : "";
  }

  document.addEventListener("click", function (event) {
    const form = event.target.closest("[data-add-term]")?.closest("#rule-form");
    if (!form) return;
    calculations.get(form).terms.push({ kind: "column", operator: "*", value: "" });
    renderCalculation(form);
  });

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
      const basis = $(body, "[name=lookup_basis]").value;
      // ある日の値と比べるときは、版を1つの列で区別する表だけを選べる。
      fill(table, options.tables.filter((item) => !basis || item.period_keys.length === 1), basis ? "適用期間を設定した表" : "選択してください");
      // 参照の設定がある列を選んだら、参照先を自動で選ぶ。
      if (changed?.name === "lookup_reference" && reference?.foreign_table && [...table.options].some((option) => option.value === reference.foreign_table)) table.value = reference.foreign_table;
      const chosen = options.tables.find((item) => item.name === table.value);
      const usable = (column) => basis ? chosen.period_keys.includes(column.name) : column.unique;
      fill(key, (chosen?.columns || []).filter((column) => usable(column) && (!reference || column.family === reference.family)), "選択してください");
      if (!basis && changed?.name === "lookup_reference" && reference?.foreign_column) key.value = reference.foreign_column;
      if (!key.value && key.options.length === 2) key.selectedIndex = 1;
      fill(result, (chosen?.columns || []).filter((column) => !family || column.family === family), "選択してください");
    }
    if (kind === "calculate") {
      const state = calculation(form, options);
      // 最初の値は、制限する列を初期値にする。
      if (changed?.name === "target_column_id" && family === "number" && state.terms[0].kind === "column" && !state.terms[0].value) {
        state.terms[0].value = target.dataset.name;
        renderCalculation(form);
      }
      const mode = $(form, "[name=calc_mode]:checked").value;
      form.querySelectorAll("[data-calc-mode]").forEach((element) => { element.hidden = element.dataset.calcMode !== mode; });
      syncCalculation(form);
      return;
    }
    const calc = $(body, "[name=calc]");
    if (calc) $(body, "[name=calc_value]").hidden = !calc.value;
    $(form, "[data-preview]").textContent = kind === "formula" ? "" : preview(form, body, target?.value ? target.textContent.trim() : "", family, words);
  }

  const refreshFrom = (event) => {
    const form = event.target.closest("#rule-form");
    if (form && event.target.name) refresh(form, event.target);
  };
  document.addEventListener("change", refreshFrom);
  document.addEventListener("input", (event) => { if (event.target.matches("#rule-form input[type=text], #rule-form input:not([type])")) refreshFrom(event); });
  document.body.addEventListener("htmx:afterSettle", () => { const form = document.querySelector("#rule-form"); if (form) refresh(form); });

  // 長い式の表示と編集。
  const countFormula = (input) => {
    const label = input?.closest("label")?.querySelector("[data-formula-count]");
    if (label) label.textContent = `${input.value.length.toLocaleString()} / ${input.maxLength.toLocaleString()}文字`;
  };
  const showFormulas = () => {
    document.querySelectorAll("code[data-formula]").forEach((code) => {
      code.textContent = formatFormula(code.textContent);
      code.removeAttribute("data-formula");
    });
    document.querySelectorAll("[data-formula-input]").forEach(countFormula);
  };
  document.addEventListener("input", (event) => { if (event.target.matches("[data-formula-input]")) countFormula(event.target); });
  document.addEventListener("click", (event) => {
    if (!event.target.matches("[data-format-formula]")) return;
    const input = event.target.closest("label").querySelector("[data-formula-input]");
    const formatted = formatFormula(input.value);
    if (formatted.length <= input.maxLength) input.value = formatted;
    countFormula(input);
    if (formatted.length > input.maxLength) input.closest("label").querySelector("[data-formula-count]").textContent += "（改行すると上限を超えるため、そのままにしました）";
  });
  document.body.addEventListener("htmx:afterSettle", showFormulas);
  showFormulas();
})();
