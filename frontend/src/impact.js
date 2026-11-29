// 保存やCSV取込で、他の行が入力ルールに合わなくなることを知らせる文。
export const impactLines = (entries = []) => entries.map((entry) => {
  if (entry.hidden) return "見る権限のない表にも、合わなくなる行があります。";
  if (entry.too_many) return `${entry.table}「${entry.rule}」: 関係する行が多いため、件数は調べていません。`;
  const more = entry.count > entry.samples.length ? " ほか" : "";
  return `${entry.table}「${entry.rule}」: ${entry.count}行（${entry.samples.join(" / ")}${more}）`;
});

export const impactQuestion = (entries) => [
  "この変更で、次の行が入力ルールに合わなくなります。",
  ...impactLines(entries).map((line) => `・${line}`),
  "",
  "保存すると「違反一覧」に出ます。保存しますか？",
].join("\n");

// 適用が始まった版を訂正するときに示す文。
export const correctionLines = (correction) => [
  `${correction.from} 以降の過去の計算と判定が変わります。`,
  ...correction.rows.map((item) => `${item.table}: 最大${item.count}行に影響します。`),
];

// 訂正の理由をたずねる。取りやめたらnull。
export const askCorrection = (correction, message, ask = (text) => window.prompt(text)) => {
  const text = [...(message ? [message] : []), ...correctionLines(correction).map((line) => `・${line}`), "", "訂正の理由を入力してください（変更履歴に残ります）。"].join("\n");
  return ask(text)?.trim() || null;
};
