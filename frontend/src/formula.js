// app/services/formula_engine.py と同じ仕様。変更時は両方を直し、tests/formula_cases.json に例を追加する。
const TOKEN = /\s*(?:(\d+(?:\.\d+)?)|("(?:[^"\\]|\\.)*")|(\[[A-Za-z_][A-Za-z0-9_]*\])|(>=|<=|!=|==|=|[+\-*/><(),])|([A-Za-z_][A-Za-z0-9_]*))/y;
const NUMBER = /^\s*[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?\s*$/i;
const COMPARISONS = ["=", "==", "!=", ">", ">=", "<", "<="];

const fail = (message) => { throw new Error(message); };
const isBlank = (value) => value === null || value === undefined || value === "";
// 0.1 + 0.2 のような2進数の誤差を、比較や表示へ持ち込まない。
const tidy = (value) => Number.isFinite(value) ? Number(value.toPrecision(15)) + 0 : fail("数値エラー");

const toNumber = (value) => {
  if (isBlank(value)) return 0;
  if (typeof value === "boolean") return value ? 1 : 0;
  if (typeof value === "number") return Number.isFinite(value) ? value : fail("数値エラー");
  return NUMBER.test(value) ? Number(value) : fail("数値エラー");
};

const toTruth = (value) => {
  if (isBlank(value)) return null;
  if (typeof value === "boolean") return value;
  return typeof value === "number" ? value !== 0 : fail("条件エラー");
};

// 入力欄の値は文字列なので、列の型へ変換してから評価する。
const coerce = (value, type) => {
  if (isBlank(value)) return null;
  if (type === "number" || type === "integer") return toNumber(value);
  if (type === "boolean") return value === true || value === "true";
  return value;
};

const compare = (operator, left, right) => {
  const equality = ["=", "==", "!="].includes(operator);
  let same;
  if (isBlank(left) || isBlank(right)) {
    if (!equality) return null;
    same = isBlank(left) && isBlank(right);
  } else {
    if (typeof left !== typeof right) fail("型の異なる値は比較できません");
    if (operator === ">") return left > right;
    if (operator === ">=") return left >= right;
    if (operator === "<") return left < right;
    if (operator === "<=") return left <= right;
    same = left === right;
  }
  return operator === "!=" ? !same : same;
};

const shift = (value, exponent) => {
  const [mantissa, current = "0"] = String(value).split("e");
  return Number(`${mantissa}e${Number(current) + exponent}`);
};

const round = (value, digitsValue) => {
  const digits = Math.trunc(toNumber(digitsValue));
  if (Math.abs(digits) > 15) fail("桁数エラー");
  const number = toNumber(value);
  return tidy(Math.sign(number) * shift(Math.round(shift(Math.abs(number), digits)), -digits));
};

class Parser {
  constructor(source) {
    const text = source.trim();
    this.tokens = []; this.index = 0;
    let position = 0;
    while (position < text.length) {
      TOKEN.lastIndex = position;
      const match = TOKEN.exec(text) || fail("数式エラー");
      position = TOKEN.lastIndex;
      const kind = ["number", "string", "reference", "operator", "identifier"][match.slice(1).findIndex((item) => item !== undefined)];
      const value = match[0].trim();
      this.tokens.push([kind, kind === "reference" ? value.slice(1, -1) : value]);
    }
    this.tokens.push(["eof", ""]);
  }
  current() { return this.tokens[this.index]; }
  accept(value) { if (this.current()[1] !== value) return false; this.index += 1; return true; }
  parse() { const node = this.comparison(); if (this.current()[0] !== "eof") fail("数式エラー"); return node; }
  binary(operators, next) {
    let node = next();
    while (operators.includes(this.current()[1])) {
      const operator = this.current()[1]; this.index += 1;
      node = ["binary", operator, node, next()];
    }
    return node;
  }
  comparison() { return this.binary(COMPARISONS, () => this.additive()); }
  additive() { return this.binary(["+", "-"], () => this.multiplicative()); }
  multiplicative() { return this.binary(["*", "/"], () => this.unary()); }
  unary() {
    if (this.accept("-")) return ["unary", "-", this.unary()];
    if (this.accept("+")) return ["unary", "+", this.unary()];
    return this.primary();
  }
  primary() {
    const [kind, value] = this.current();
    if (kind === "number") { this.index += 1; return ["literal", Number(value)]; }
    if (kind === "string") { this.index += 1; return ["literal", JSON.parse(value)]; }
    if (kind === "reference") { this.index += 1; return ["reference", value]; }
    if (kind === "identifier") {
      this.index += 1;
      if (!this.accept("(")) fail("数式エラー");
      const args = [];
      if (!this.accept(")")) {
        do { args.push(this.comparison()); } while (this.accept(","));
        if (!this.accept(")")) fail("数式エラー");
      }
      return ["call", value.toUpperCase(), args];
    }
    if (this.accept("(")) {
      const node = this.comparison();
      if (!this.accept(")")) fail("数式エラー");
      return node;
    }
    return fail("数式エラー");
  }
}

// 解釈は計算より時間がかかるため、構文木を使い回す。
const PARSE_CACHE_SIZE = 512;
const parsed = new Map();
const parse = (source) => {
  let tree = parsed.get(source);
  if (!tree) {
    tree = new Parser(source).parse();
    if (parsed.size >= PARSE_CACHE_SIZE) parsed.clear();
    parsed.set(source, tree);
  }
  return tree;
};

export const evaluateFormula = (source, values, types = {}, lookups = {}) => {
  const evaluate = (node) => {
    const [kind, name, left, right] = node;
    if (kind === "literal") return name;
    if (kind === "reference") return coerce(values[name], types[name]);
    if (kind === "unary") return name === "-" ? tidy(-toNumber(evaluate(left))) : toNumber(evaluate(left));
    if (kind === "call") return call(name, left);
    const leftValue = evaluate(left);
    const rightValue = evaluate(right);
    if (COMPARISONS.includes(name)) return compare(name, leftValue, rightValue);
    const a = toNumber(leftValue);
    const b = toNumber(rightValue);
    if (name === "+") return tidy(a + b);
    if (name === "-") return tidy(a - b);
    if (name === "*") return tidy(a * b);
    return b === 0 ? fail("0除算") : tidy(a / b);
  };

  // 基準日に有効な版の値。app/services/period_versions.py と同じ選び方にする。
  const asOf = (nodes) => {
    const [table, result, basis, ...rest] = nodes;
    const conditions = rest.filter((_, index) => index % 2 === 0).map((column, index) => [column[1], rest[index * 2 + 1]]);
    const id = ["LOOKUPASOF", table[1], result[1], ...conditions.map(([column, node]) => node[0] === "reference" ? column : `${column}=${node[1]}`)].join("|");
    const versions = lookups[id] || fail("参照先エラー");
    const keys = conditions.filter(([, node]) => node[0] === "reference").map(([, node]) => evaluate(node));
    const day = String(evaluate(basis) ?? "").slice(0, 10);
    if (keys.some(isBlank) || !/^\d{4}-\d{2}-\d{2}$/.test(day)) return null;
    const valid = (versions[JSON.stringify(keys.map(String))] || []).filter(([start, end]) => start <= day && (end === null || end >= day));
    return valid.reduce((best, item) => best === null || item[0] > best[0] ? item : best, null)?.[2] ?? null;
  };

  const call = (name, nodes) => {
    if (name === "IF" && nodes.length === 3) return evaluate(toTruth(evaluate(nodes[0])) ? nodes[1] : nodes[2]);
    if (name === "LOOKUPASOF") return asOf(nodes);
    const args = nodes.map(evaluate);
    if (name === "LOOKUP" && args.length === 4) return lookups[`${args[0]}|${args[1]}|${args[3]}`]?.[String(args[2])] ?? null;
    if ((name === "AND" || name === "OR") && args.length) {
      const truths = args.map(toTruth);
      const decisive = name === "OR";
      if (truths.includes(decisive)) return decisive;
      return truths.includes(null) ? null : !decisive;
    }
    if (name === "NOT" && args.length === 1) { const truth = toTruth(args[0]); return truth === null ? null : !truth; }
    if (name === "ISBLANK" && args.length === 1) return isBlank(args[0]);
    if (name === "ROUND" && [1, 2].includes(args.length)) return round(args[0], args[1] ?? 0);
    if (name === "CONCAT") return args.map((item) => item ?? "").join("");
    if (name === "COALESCE") return args.find((item) => !isBlank(item)) ?? null;
    if (name === "ABS" && args.length === 1) return Math.abs(toNumber(args[0]));
    if (name === "MIN" && args.length) return Math.min(...args.map(toNumber));
    if (name === "MAX" && args.length) return Math.max(...args.map(toNumber));
    return fail("未対応の関数");
  };

  return evaluate(parse(source));
};

// app/services/data_editor_service.py と同じ表示にする。
const RESTRICTED_VALUE = "（閲覧権限なし）";

export const calculateRow = (row, columns, lookups = {}) => {
  const next = { ...row };
  const types = Object.fromEntries(columns.map((column) => [column.name, column.type]));
  columns.filter((column) => column.calculated).forEach((column) => {
    if (column.restricted) { next[column.name] = RESTRICTED_VALUE; return; }
    try { next[column.name] = evaluateFormula(column.formula, next, types, lookups); }
    catch { next[column.name] = "#CALC!"; }
  });
  return next;
};
