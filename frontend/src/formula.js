class FormulaParser {
  constructor(source, values, lookups = {}) {
    const pattern = /\s*(?:(\d+(?:\.\d+)?)|("(?:[^"\\]|\\.)*")|(\[[A-Za-z_][A-Za-z0-9_]*\])|(>=|<=|!=|==|=|[+\-*/><(),])|([A-Za-z_][A-Za-z0-9_]*))/gy;
    this.tokens = []; this.values = values; this.lookups = lookups;
    let position = 0;
    while (position < source.length) {
      pattern.lastIndex = position;
      const match = pattern.exec(source);
      if (!match) throw new Error("数式エラー");
      position = pattern.lastIndex;
      this.tokens.push(match[1] !== undefined ? ["number", match[1]] : match[2] !== undefined ? ["string", match[2]] : match[3] !== undefined ? ["reference", match[3].slice(1, -1)] : match[4] !== undefined ? ["operator", match[4]] : ["identifier", match[5]]);
    }
    this.tokens.push(["eof", ""]); this.index = 0;
  }
  current() { return this.tokens[this.index]; }
  accept(value) { if (this.current()[1] === value) { this.index += 1; return true; } return false; }
  parse() { const value = this.comparison(); if (this.current()[0] !== "eof") throw new Error("数式エラー"); return value; }
  comparison() {
    let left = this.additive();
    while (["=", "==", "!=", ">", ">=", "<", "<="].includes(this.current()[1])) {
      const op = this.current()[1]; this.index += 1; const right = this.additive();
      left = op === "=" || op === "==" ? left === right : op === "!=" ? left !== right : op === ">" ? left > right : op === ">=" ? left >= right : op === "<" ? left < right : left <= right;
    }
    return left;
  }
  additive() { let value = this.multiplicative(); while (["+", "-"].includes(this.current()[1])) { const op = this.current()[1]; this.index += 1; const right = this.multiplicative(); value = op === "+" ? this.number(value) + this.number(right) : this.number(value) - this.number(right); } return value; }
  multiplicative() { let value = this.unary(); while (["*", "/"].includes(this.current()[1])) { const op = this.current()[1]; this.index += 1; const right = this.number(this.unary()); if (op === "/" && right === 0) throw new Error("0除算"); value = op === "*" ? this.number(value) * right : this.number(value) / right; } return value; }
  unary() { if (this.accept("-")) return -this.number(this.unary()); if (this.accept("+")) return this.number(this.unary()); return this.primary(); }
  primary() {
    const [kind, token] = this.current();
    if (kind === "number") { this.index += 1; return Number(token); }
    if (kind === "string") { this.index += 1; return JSON.parse(token); }
    if (kind === "reference") { this.index += 1; return this.values[token]; }
    if (kind === "identifier") {
      this.index += 1; const name = token.toUpperCase(); if (!this.accept("(")) throw new Error("数式エラー");
      const args = []; if (!this.accept(")")) { do { args.push(this.comparison()); } while (this.accept(",")); if (!this.accept(")")) throw new Error("数式エラー"); }
      if (name === "IF" && args.length === 3) return args[0] ? args[1] : args[2];
      if (name === "LOOKUP" && args.length === 4) return this.lookups[`${args[0]}|${args[1]}|${args[3]}`]?.[String(args[2])] ?? null;
      if (name === "ROUND" && [1, 2].includes(args.length)) { const digits = args[1] || 0; const scale = 10 ** digits; return Math.round(this.number(args[0]) * scale) / scale; }
      if (name === "CONCAT") return args.map((item) => item ?? "").join("");
      if (name === "COALESCE") return args.find((item) => item !== null && item !== undefined && item !== "") ?? null;
      if (name === "ABS" && args.length === 1) return Math.abs(this.number(args[0]));
      if (name === "MIN" && args.length) return Math.min(...args.map((item) => this.number(item)));
      if (name === "MAX" && args.length) return Math.max(...args.map((item) => this.number(item)));
      throw new Error("未対応の関数");
    }
    if (this.accept("(")) { const value = this.comparison(); if (!this.accept(")")) throw new Error("数式エラー"); return value; }
    throw new Error("数式エラー");
  }
  number(value) { const result = value === null || value === undefined || value === "" ? 0 : Number(value); if (!Number.isFinite(result)) throw new Error("数値エラー"); return result; }
}

export const calculateRow = (row, columns, lookups = {}) => {
  const next = { ...row };
  columns.filter((column) => column.calculated).forEach((column) => {
    try { next[column.name] = new FormulaParser(column.formula, next, lookups).parse(); }
    catch { next[column.name] = "#CALC!"; }
  });
  return next;
};


