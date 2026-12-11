/**
 * Safe DOM helpers, status badges, accessible modals, and toast notifications.
 * Never constructs HTML from untrusted strings via innerHTML.
 */

export function clearEl(el) {
  while (el.firstChild) {
    el.removeChild(el.firstChild);
  }
}

export function el(tag, className = "", text = null) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== null && text !== undefined) node.textContent = String(text);
  return node;
}

export function isSafeExternalUrl(url) {
  if (typeof url !== "string" || !url.trim()) return false;
  try {
    const parsed = new URL(url.trim());
    return parsed.protocol === "http:" || parsed.protocol === "https:";
  } catch {
    return false;
  }
}

export function safeExternalLink(url, label = "Open Source") {
  if (!isSafeExternalUrl(url)) {
    return el("span", "kpi-meta", "No valid URL");
  }
  const a = el("a", "link-ext", label);
  a.href = url.trim();
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}

export function statusBadge(status) {
  const val = String(status || "unknown").toLowerCase();
  const map = {
    verified: "badge-success",
    approved: "badge-success",
    passed: "badge-success",
    completed: "badge-success",
    high: "badge-success",
    ok: "badge-success",
    needs_review: "badge-warn",
    medium: "badge-warn",
    partially_completed: "badge-warn",
    partial: "badge-warn",
    generated: "badge-info",
    running: "badge-info",
    queued: "badge-info",
    pending: "badge-neutral",
    low: "badge-neutral",
    not_found: "badge-neutral",
    rejected: "badge-danger",
    failed: "badge-danger",
    cancelled: "badge-danger",
    error: "badge-danger",
  };
  return el("span", `status-badge ${map[val] || "badge-neutral"}`, val);
}

export function showToast(message, isError = false) {
  const region = document.getElementById("toast-region");
  if (!region) return;
  const toast = el("div", `toast ${isError ? "toast-error" : ""}`, message);
  region.appendChild(toast);
  setTimeout(() => {
    if (toast.parentNode) toast.parentNode.removeChild(toast);
  }, 4200);
}

export function openConfirmModal({ title, message, confirmLabel = "Confirm", onConfirm }) {
  const backdrop = document.getElementById("modal-backdrop");
  const titleEl = document.getElementById("modal-title");
  const bodyEl = document.getElementById("modal-body");
  const footerEl = document.getElementById("modal-footer");
  const closeBtn = document.getElementById("modal-close-btn");

  titleEl.textContent = title;
  clearEl(bodyEl);
  bodyEl.appendChild(el("p", "", message));
  clearEl(footerEl);

  const cancelBtn = el("button", "btn btn-secondary", "Cancel");
  cancelBtn.type = "button";
  const okBtn = el("button", "btn btn-primary", confirmLabel);
  okBtn.type = "button";

  const close = () => backdrop.classList.add("hidden");
  cancelBtn.addEventListener("click", close);
  closeBtn.onclick = close;
  okBtn.addEventListener("click", async () => {
    okBtn.disabled = true;
    try {
      await onConfirm();
      close();
    } finally {
      okBtn.disabled = false;
    }
  });

  footerEl.append(cancelBtn, okBtn);
  backdrop.classList.remove("hidden");
  okBtn.focus();
}

export function renderBarGroup(items) {
  const wrap = el("div");
  const maxVal = Math.max(1, ...items.map((i) => Number(i.count || 0)));
  for (const item of items) {
    const row = el("div", "bar-row");
    row.appendChild(el("div", "bar-label", item.label));
    const prog = document.createElement("progress");
    prog.className = "bar-progress";
    prog.max = maxVal;
    prog.value = Number(item.count || 0);
    row.appendChild(prog);
    row.appendChild(el("div", "bar-count", String(item.count || 0)));
    wrap.appendChild(row);
  }
  return wrap;
}

export function emptyStateCard(title, description, actionBtn = null) {
  const box = el("div", "empty-state");
  box.appendChild(el("h3", "", title));
  box.appendChild(el("p", "", description));
  if (actionBtn) box.appendChild(actionBtn);
  return box;
}
