export const api = async (path, options = {}) => {
  const response = await fetch(path, {
    credentials: "same-origin",
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = body.detail;
    const error = new Error(typeof detail === "string" ? detail : detail?.message || "処理に失敗しました。");
    error.status = response.status;
    error.fields = detail?.fields || {};
    error.current = detail?.current;
    error.correction = detail?.correction;
    throw error;
  }
  return body;
};


