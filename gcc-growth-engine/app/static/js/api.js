/**
 * Centralized Fetch API client with timeout, retry on safe GETs, CSRF headers, and error normalization.
 */

function readCookie(name) {
  const prefix = `${name}=`;
  const parts = document.cookie ? document.cookie.split(";") : [];
  for (const raw of parts) {
    const trimmed = raw.trim();
    if (trimmed.startsWith(prefix)) {
      return decodeURIComponent(trimmed.slice(prefix.length));
    }
  }
  return "";
}

export class ApiError extends Error {
  constructor(message, status, detail) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

async function request(method, path, { body = null, timeoutMs = 15000, retries = 0 } = {}) {
  let attempt = 0;
  while (true) {
    attempt += 1;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    const headers = {
      Accept: "application/json",
      "X-Requested-With": "XMLHttpRequest",
    };
    const csrf = readCookie("gcc_csrf");
    if (csrf) {
      headers["X-CSRF-Token"] = csrf;
    }
    const opts = {
      method,
      headers,
      credentials: "same-origin",
      signal: controller.signal,
    };
    if (body !== null) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }

    try {
      const resp = await fetch(path, opts);
      clearTimeout(timer);
      const contentType = resp.headers.get("content-type") || "";
      const isJson = contentType.includes("application/json");
      const data = isJson ? await resp.json() : await resp.text();
      if (!resp.ok) {
        const msg = (isJson && data && data.detail) ? String(data.detail) : `HTTP ${resp.status}`;
        throw new ApiError(msg, resp.status, data);
      }
      return data;
    } catch (err) {
      clearTimeout(timer);
      const canRetry = method === "GET" && attempt <= retries && !(err instanceof ApiError && err.status < 500);
      if (!canRetry) {
        if (err.name === "AbortError") {
          throw new ApiError("Request timed out", 408, null);
        }
        throw err;
      }
      await new Promise((r) => setTimeout(r, 300 * attempt));
    }
  }
}

export const api = {
  get: (path) => request("GET", path, { retries: 1 }),
  post: (path, body = {}) => request("POST", path, { body }),
  patch: (path, body = {}) => request("PATCH", path, { body }),
};
