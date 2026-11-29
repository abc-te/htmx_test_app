// マスの幅に収まらないことがある長さ。これより短い値は、重ねて表示しない。
const LONG_TEXT = 10;

const displayText = (column, value) => {
  if (value === null || value === undefined) return "";
  const option = column.options?.find((item) => String(item.value) === String(value));
  return option ? `${option.label}（${option.value}）` : String(value);
};

// マスにマウスを重ねたときの文。直す必要のあることを先に、次に切れて読めない値を示す。
export const cellTitle = (column, value, error, violation) => {
  const text = displayText(column, value);
  return [
    error,
    violation && `入力ルールに違反しています: ${violation}`,
    text.length > LONG_TEXT && text,
    column.description,
  ].filter(Boolean).join("\n") || undefined;
};
