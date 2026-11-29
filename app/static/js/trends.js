// 推移のグラフと、設定画面の選択肢。
(function () {
  const MAX_WIDTH = 1000;
  const HEIGHT = 280;
  const EDGE = { top: 22, right: 56, bottom: 34, left: 70 };
  const SVG = "http://www.w3.org/2000/svg";

  // 目盛りを、読みやすい数に合わせる。
  function ticks(low, high) {
    const span = high - low || Math.abs(high) || 1;
    const rough = span / 4;
    const power = 10 ** Math.floor(Math.log10(rough));
    const step = [1, 2, 2.5, 5, 10].map((item) => item * power).find((item) => item >= rough);
    const first = Math.floor(low / step) * step;
    const result = [];
    for (let index = 0; index < 12; index += 1) {
      const value = Number((first + index * step).toPrecision(12));
      result.push(value);
      if (value >= high) break;
    }
    return result;
  }

  // 値のない月で線を切る。
  function segments(values) {
    const result = [];
    let current = [];
    values.forEach((value, index) => {
      if (value === null) { if (current.length) result.push(current); current = []; return; }
      current.push(index);
    });
    if (current.length) result.push(current);
    return result;
  }

  // 標準の階段状の線。月の中心から半月ずつの幅で描き、変わる月の間で段にする。
  function steps(standards, x, left, right) {
    const edge = (index) => Math.min(right, Math.max(left, index));
    return segments(standards).map((indexes) => indexes.flatMap((index) => {
      const gap = standards.length > 1 ? (x(1) - x(0)) / 2 : right - left;
      return [[edge(x(index) - gap), standards[index]], [edge(x(index) + gap), standards[index]]];
    }));
  }

  globalThis.trendChart = { ticks, segments, steps };
  if (typeof document === "undefined") return;

  const node = (name, attributes, text) => {
    const element = document.createElementNS(SVG, name);
    Object.entries(attributes).forEach(([key, value]) => element.setAttribute(key, value));
    if (text !== undefined) element.textContent = text;
    return element;
  };

  function draw(panel, data) {
    const numbers = data.values.filter((value) => value !== null);
    const format = (value) => value.toLocaleString("ja-JP", { minimumFractionDigits: data.digits, maximumFractionDigits: data.digits });
    const percent = (value, standard) => `${value >= standard ? "+" : ""}${((value / standard - 1) * 100).toFixed(1)}%`;
    panel.hidden = false;
    panel.replaceChildren();
    // 狭い画面でも文字が小さくならないよう、表示する幅に合わせて描く。
    const style = getComputedStyle(panel);
    const WIDTH = Math.max(280, Math.min(MAX_WIDTH, panel.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight)));
    const head = document.createElement("div");
    head.className = "trend-chart-head";
    const title = document.createElement("h2");
    title.textContent = data.title;
    title.tabIndex = -1;
    const unit = document.createElement("span");
    unit.className = "muted";
    unit.textContent = data.unit;
    const close = document.createElement("button");
    close.type = "button";
    close.textContent = "閉じる";
    close.addEventListener("click", () => { panel.hidden = true; document.querySelectorAll(".trend-open[aria-expanded=true]").forEach((item) => { item.setAttribute("aria-expanded", "false"); item.focus(); }); });
    head.append(title, unit, close);
    panel.append(head);
    if (!numbers.length) {
      const empty = document.createElement("p");
      empty.className = "muted";
      empty.textContent = "この期間に、グラフにできる値がありません。";
      panel.append(empty);
      return;
    }
    const known = data.standards.filter((value) => value !== null);
    const compared = known.length > 0;
    const all = [...numbers, ...known];
    const margin = (Math.max(...all) - Math.min(...all)) * 0.1 || Math.abs(all[0]) * 0.1 || 1;
    const scale = ticks(Math.min(...all) - margin, Math.max(...all) + margin);
    const [low, high] = [scale[0], scale[scale.length - 1]];
    const innerWidth = WIDTH - EDGE.left - EDGE.right;
    const innerHeight = HEIGHT - EDGE.top - EDGE.bottom;
    const x = (index) => EDGE.left + (data.months.length === 1 ? innerWidth / 2 : index * innerWidth / (data.months.length - 1));
    const y = (value) => EDGE.top + (high - value) / (high - low) * innerHeight;
    const svg = node("svg", { viewBox: `0 0 ${WIDTH} ${HEIGHT}`, role: "img", "aria-label": `${data.title}の月ごとの推移。値は下の表にもあります。` });

    scale.forEach((value) => {
      svg.append(node("line", { x1: EDGE.left, x2: WIDTH - EDGE.right, y1: y(value), y2: y(value), class: "trend-grid" }));
      svg.append(node("text", { x: EDGE.left - 10, y: y(value) + 4, class: "trend-axis", "text-anchor": "end" }, value.toLocaleString("ja-JP", { maximumFractionDigits: 6 })));
    });
    const every = Math.ceil(data.months.length * 64 / innerWidth);
    data.months.forEach((month, index) => {
      if (index % every === 0) svg.append(node("text", { x: x(index), y: HEIGHT - 12, class: "trend-axis", "text-anchor": "middle" }, month));
    });
    const lastIndex = data.values.reduce((last, value, index) => value === null ? last : index, 0);
    const actualY = y(data.values[lastIndex]);
    if (compared) {
      const lines = steps(data.standards, x, EDGE.left, WIDTH - EDGE.right);
      lines.forEach((points) => svg.append(node("polyline", { points: points.map(([left, value]) => `${left},${y(value)}`).join(" "), class: "trend-standard-line" })));
      // 実績の名前と重ならない位置に置く。
      const [end, value] = lines.at(-1).at(-1);
      const position = y(value);
      const near = Math.abs(x(lastIndex) - end) < 40 && Math.abs(position - actualY) < 16;
      svg.append(node("text", { x: end + 10, y: position + 4 + (near ? (position >= actualY ? 12 : -12) : 0), class: "trend-label" }, "標準"));
    }
    segments(data.values).forEach((indexes) => {
      if (indexes.length > 1) svg.append(node("polyline", { points: indexes.map((index) => `${x(index)},${y(data.values[index])}`).join(" "), class: "trend-line" }));
    });
    data.values.forEach((value, index) => { if (value !== null) svg.append(node("circle", { cx: x(index), cy: y(value), r: 4.5, class: "trend-point" })); });
    svg.append(node("text", { x: x(lastIndex) + 10, y: actualY + 4, class: "trend-label is-actual" }, "実績"));

    const guide = node("line", { y1: EDGE.top, y2: HEIGHT - EDGE.bottom, class: "trend-guide", visibility: "hidden" });
    svg.append(guide);
    const tip = document.createElement("div");
    tip.className = "trend-tip";
    tip.hidden = true;
    const show = (index) => {
      const value = data.values[index];
      guide.setAttribute("x1", x(index));
      guide.setAttribute("x2", x(index));
      guide.setAttribute("visibility", "visible");
      tip.replaceChildren();
      const lines = [[data.months[index]], ["実績", value === null ? data.states[index] : format(value)]];
      const standard = data.standards[index];
      if (compared) lines.push(["標準", standard === null ? "なし" : `${format(standard)}${data.partial[index] ? "（月の途中で変わります）" : ""}`]);
      if (value !== null && standard) lines.push(["差異", percent(value, standard)]);
      lines.forEach(([label, text]) => {
        const line = document.createElement("div");
        line.textContent = text === undefined ? label : `${label}: ${text}`;
        tip.append(line);
      });
      tip.hidden = false;
      tip.style.left = `${x(index) / WIDTH * 100}%`;
      tip.classList.toggle("is-left", x(index) > WIDTH * 0.7);
    };
    const hide = () => { tip.hidden = true; guide.setAttribute("visibility", "hidden"); };
    const nearest = (event) => {
      const box = svg.getBoundingClientRect();
      const position = (event.clientX - box.left) / box.width * WIDTH;
      return data.months.reduce((best, _, index) => Math.abs(x(index) - position) < Math.abs(x(best) - position) ? index : best, 0);
    };
    svg.addEventListener("pointermove", (event) => show(nearest(event)));
    svg.addEventListener("pointerleave", hide);
    // キーボードでも、月を移りながら値を読めるようにする。
    let focused = lastIndex;
    svg.setAttribute("tabindex", "0");
    svg.addEventListener("focus", () => show(focused));
    svg.addEventListener("blur", hide);
    svg.addEventListener("keydown", (event) => {
      const move = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
      if (!move) return;
      event.preventDefault();
      focused = Math.min(data.months.length - 1, Math.max(0, focused + move));
      show(focused);
    });
    const body = document.createElement("div");
    body.className = "trend-chart-body";
    body.append(svg, tip);
    const legend = document.createElement("p");
    legend.className = "trend-chart-legend";
    legend.innerHTML = `<span><i class="is-actual"></i>実績</span>${compared ? '<span><i class="is-standard"></i><b></b></span>' : ""}<span class="muted">線の切れ目は、値のない月です。</span>`;
    if (compared) {
      legend.querySelector("b").replaceWith(data.standardName);
    }
    panel.append(legend, body);
  }

  document.addEventListener("click", (event) => {
    const button = event.target.closest(".trend-open");
    if (!button) return;
    const panel = document.querySelector("#trend-chart");
    document.querySelectorAll(".trend-open").forEach((item) => item.setAttribute("aria-expanded", String(item === button)));
    draw(panel, JSON.parse(button.dataset.trend));
    panel.scrollIntoView({ block: "nearest" });
    panel.querySelector("h2").focus({ preventScroll: true });
  });

  // 標準のテーブルを選んだら、その列を選べるようにする。
  const form = document.querySelector("#trend-form");
  if (form) {
    const tables = JSON.parse(document.querySelector("#trend-tables").textContent);
    const fill = (select, items, blank = "選択してください") => {
      select.replaceChildren(new Option(blank, ""), ...items.map((item) => new Option(`${item.label}（${item.name}）`, item.name)));
    };
    const refresh = () => { form.querySelectorAll("[name^=standard_]:not([name=standard_reference])").forEach((item) => { item.disabled = !form.elements.standard_reference.value; }); };
    form.elements.standard_table.addEventListener("change", () => {
      const columns = tables.find((item) => item.name === form.elements.standard_table.value)?.columns || [];
      const months = columns.filter((item) => item.family === "month");
      fill(form.elements.standard_key, columns.filter((item) => item.row));
      fill(form.elements.standard_result, columns.filter((item) => item.family === "number"));
      fill(form.elements.standard_from, months, "使わない（今の標準と比べる）");
      fill(form.elements.standard_to, months, "使わない（次の開始日まで）");
    });
    form.elements.standard_reference.addEventListener("change", refresh);
    refresh();
  }
})();
