// 長い式を、入れ子に合わせて改行する。意味は変えない（空白と改行だけを変える）。
(function (root) {
  const TOKEN = /\s*("(?:[^"\\]|\\.)*"|\[[^\]]*\]|>=|<=|!=|==|[A-Za-z_][A-Za-z0-9_]*|\d+(?:\.\d+)?|[^\s])/y;
  const WIDTH = 88;

  const tokenize = (source) => {
    const text = source.trim();
    const tokens = [];
    for (let position = 0; position < text.length;) {
      TOKEN.lastIndex = position;
      const match = TOKEN.exec(text);
      if (!match) return null;
      tokens.push(match[1]);
      position = TOKEN.lastIndex;
    }
    return tokens;
  };

  // 括弧ごとにまとめる。{ name, parts } の parts は、カンマで区切った並び。
  const group = (tokens) => {
    let index = 0;
    const read = (closing) => {
      const parts = [[]];
      while (index < tokens.length) {
        const token = tokens[index];
        index += 1;
        const current = parts[parts.length - 1];
        if (token === ")" && closing) return parts;
        if (token === "," && closing) { parts.push([]); continue; }
        if (token === "(") {
          const name = /^[A-Za-z_]/.test(current[current.length - 1] || "") ? current.pop() : "";
          current.push({ name, parts: read(true) });
          continue;
        }
        current.push(token);
      }
      if (closing) throw new Error("括弧が閉じていません");
      return parts;
    };
    return read(false)[0];
  };

  const flat = (items) => items.map((item) => typeof item === "string" ? item : `${item.name}(${item.parts.map(flat).join(", ")})`).join(" ");

  const isIf = (item) => typeof item === "object" && item.name.toUpperCase() === "IF";

  const render = (items, indent) => {
    const line = flat(items);
    if (indent + line.length <= WIDTH) return line;
    const space = " ".repeat(indent + 2);
    return items.map((item) => {
      if (typeof item === "string" || indent + flat([item]).length <= WIDTH) return flat([item]);
      const [last] = item.parts.slice(-1);
      // IFの続き（それ以外の場合）は、字下げせずに次の行に並べる。
      if (isIf(item) && item.parts.length === 3 && last.length === 1 && isIf(last[0])) {
        const head = `${item.name}(${flat(item.parts[0])}, ${flat(item.parts[1])},`;
        const start = indent + head.length <= WIDTH ? head : `${item.name}(\n${item.parts.slice(0, 2).map((part) => space + render(part, indent + 2)).join(",\n")},`;
        return `${start}\n${" ".repeat(indent)}${render(last, indent)})`;
      }
      return `${item.name}(\n${item.parts.map((part) => space + render(part, indent + 2)).join(",\n")})`;
    }).join(" ");
  };

  // 読み取れない式は、そのまま返す。
  root.formatFormula = (source) => {
    const tokens = tokenize(source);
    if (!tokens || tokens.includes("'")) return source;
    try { return render(group(tokens), 0); } catch { return source; }
  };
})(globalThis);
