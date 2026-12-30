// PIIPS API client
//
// In production the React build is served behind the same IIS site that
// reverse-proxies to the FastAPI backend, so a relative base ("") works.
// For local development (e.g. Vite/CRA on :3000) point this at the backend,
// e.g. "http://localhost:8000".

const API_BASE = import.meta?.env?.VITE_API_BASE ?? "";

// Session token issued by /api/login. Every API call sends it as a Bearer
// header; direct-navigation URLs (PDF iframe, downloads) carry it as
// ?access_token= since a browser can't attach headers to those.
const TOKEN_KEY = "piips_token";
export const getToken = () => {
  try { return localStorage.getItem(TOKEN_KEY) || ""; } catch { return ""; }
};
export const setToken = (t) => {
  try { t ? localStorage.setItem(TOKEN_KEY, t) : localStorage.removeItem(TOKEN_KEY); } catch { /* ignore */ }
};
export const clearSession = () => {
  setToken("");
  try { localStorage.removeItem("piips_user"); } catch { /* ignore */ }
};
const authHeaders = () => {
  const t = getToken();
  return t ? { Authorization: `Bearer ${t}` } : {};
};
const withToken = (url) => {
  const t = getToken();
  return t ? `${url}${url.includes("?") ? "&" : "?"}access_token=${encodeURIComponent(t)}` : url;
};

// An expired/invalid session (401 while a token was being sent) sends the
// user back to the sign-in screen instead of leaving a dead page.
let sessionEnding = false;
const endSessionIfExpired = (res, sentToken) => {
  if (res.status === 401 && sentToken && !sessionEnding) {
    sessionEnding = true;
    clearSession();
    window.location.reload();
  }
};

// 502/503/504 with no PIIPS message in the body come from the web server in
// front of PIIPS when it can't reach the PIIPS service (restarting, network
// drop) - its own text ("Bad Gateway") means nothing to a user. A PIIPS
// message sent with one of these codes is still shown as it is.
const NETWORK_ISSUE = "Network issue: could not connect to the PIIPS server. Please try again in a moment.";
const isGatewayError = (res) => [502, 503, 504].includes(res.status);

// Shared by request() and downloadBatchFile(): pull a clean message out of
// a non-ok response's {"detail": ...} body (FastAPI's error shape).
async function errorMessageFor(res) {
  let detail;
  try {
    detail = (await res.json()).detail;
  } catch {
    if (isGatewayError(res)) return NETWORK_ISSUE;
    detail = res.statusText;
  }
  const message =
    typeof detail === "string"
      ? detail
      : (detail && detail.message) || JSON.stringify(detail);
  return message || `Request failed (${res.status})`;
}

async function request(path, options = {}) {
  let res;
  try {
    res = await fetch(API_BASE + path, {
      ...options,
      headers: { "Content-Type": "application/json", ...authHeaders(), ...(options.headers || {}) },
    });
  } catch {
    // fetch() itself throwing (not the server returning an error status)
    // means the request never reached the server at all - a raw browser
    // message like "Failed to fetch" means nothing to an end user.
    throw new Error("Could not reach the server. Check your connection and try again.");
  }

  if (!res.ok) {
    if (path !== "/api/login") endSessionIfExpired(res, !!getToken());
    const err = new Error(await errorMessageFor(res));
    // Status is attached (not just the message) so a caller can tell a
    // real database/server failure (5xx) apart from a normal rejection
    // (e.g. 401 wrong password) without pattern-matching text - see
    // Login.jsx, which bounces back to Database Configuration on a 5xx.
    err.status = res.status;
    throw err;
  }

  return res.json();
}

export const getVersion = () => request("/api/version");

export const getConfig = () => request("/api/config");

export const saveConfig = (folderPath, userId) =>
  request("/api/config", {
    method: "POST",
    body: JSON.stringify({ folder_path: folderPath, user_id: userId }),
  });

export const setScannedPdfsEnabled = (enabled, user_id) =>
  request("/api/config/scanned-pdfs", {
    method: "POST",
    body: JSON.stringify({ enabled, user_id }),
  });

export const getApiConfig = () => request("/api/api-config");

export const saveApiConfig = (sfApiUrl, userId) =>
  request("/api/api-config", {
    method: "POST",
    body: JSON.stringify({ sf_api_url: sfApiUrl, user_id: userId }),
  });

export const getConfigHistory = (kind, userId) =>
  request(`/api/config/history?kind=${encodeURIComponent(kind)}&user_id=${encodeURIComponent(userId)}`);

// `templates`: the Dashboard's chosen templates (empty = all).
const templatesQuery = (templates) =>
  templates && templates.length ? `templates=${encodeURIComponent(JSON.stringify(templates))}` : "";

export const getStatusCounts = (templates, userId) =>
  request(`/api/stats/status-counts?${templatesQuery(templates)}&user_id=${encodeURIComponent(userId || "")}`);

export const getInvoicesByStatus = (statusId, templates, userId) =>
  request(`/api/invoices/by-status?status_id=${encodeURIComponent(statusId)}&${templatesQuery(templates)}&user_id=${encodeURIComponent(userId || "")}`);

export const getInvoicesByBatch = (batch) =>
  request(`/api/invoices/by-batch?batch=${encodeURIComponent(batch)}`);

export const getInvoiceFieldCheck = (headerId) =>
  request(`/api/invoices/${encodeURIComponent(headerId)}/fields`);

export const getInvoiceDetails = (headerId) =>
  request(`/api/invoices/${encodeURIComponent(headerId)}/details`);

export const searchInvoices = (q) =>
  request(`/api/invoices/search?q=${encodeURIComponent(q)}`);

export const getCompletedInvoices = () => request("/api/invoices/completed");

export const getInvoiceHistory = (headerId) =>
  request(`/api/invoices/${encodeURIComponent(headerId)}/history`);

export const invoicePdfUrl = (file, page, pageEnd) =>
  withToken(
    `${API_BASE}/api/invoices/pdf?file=${encodeURIComponent(file)}` +
    (page ? `&page=${encodeURIComponent(page)}` : "") +
    (pageEnd && pageEnd !== page ? `&page_end=${encodeURIComponent(pageEnd)}` : ""));

export const setInvoiceExcluded = (header_id, exclude, user_id) =>
  request("/api/invoices/exclude", {
    method: "POST",
    body: JSON.stringify({ header_id, exclude, user_id }),
  });

export const getBuyerOrderMissing = () =>
  request("/api/invoices/buyer-order-missing");

export const setBuyerOrder = (header_id, buyer_order_no, user_id) =>
  request("/api/invoices/buyer-order", {
    method: "POST",
    body: JSON.stringify({ header_id, buyer_order_no, user_id }),
  });

export const markAsNewTemplate = (header_id, user_id) =>
  request("/api/invoices/mark-new-template", {
    method: "POST",
    body: JSON.stringify({ header_id, user_id }),
  });

export const revertNewTemplate = (header_id, user_id) =>
  request("/api/invoices/revert-new-template", {
    method: "POST",
    body: JSON.stringify({ header_id, user_id }),
  });

export const getVendorCodeMissing = () =>
  request("/api/invoices/vendor-code-missing");

export const setVendorCode = (header_id, vendor_code, user_id) =>
  request("/api/invoices/vendor-code", {
    method: "POST",
    body: JSON.stringify({ header_id, vendor_code, user_id }),
  });

export const getRoleMenus = () => request("/api/role-menus");

export const saveRoleMenus = (mapping, user_id) =>
  request("/api/role-menus", {
    method: "POST",
    body: JSON.stringify({ mapping, user_id }),
  });

export const getLifecycleInvoices = (stage) =>
  request(`/api/lifecycle/invoices?stage=${encodeURIComponent(stage)}`);

export const getPartDescriptionUpdateItems = () =>
  request("/api/part-description-update/items");

export const savePartDescription = (part_no_map_id, description, purchase_order_no, user_id) =>
  request("/api/part-description-update/save", {
    method: "POST",
    body: JSON.stringify({ part_no_map_id, description, purchase_order_no, user_id }),
  });

export const revalidateAllDataMismatch = (user_id) =>
  request("/api/part-description-update/revalidate-all", {
    method: "POST",
    body: JSON.stringify({ user_id }),
  });

export const advanceLifecycle = (stage, header_ids, user_id) =>
  request("/api/lifecycle/advance", {
    method: "POST",
    body: JSON.stringify({ stage, header_ids, user_id }),
  });

export const rejectInvoice = (header_id, remark, user_id) =>
  request("/api/lifecycle/reject", {
    method: "POST",
    body: JSON.stringify({ header_id, remark, user_id }),
  });

export const getDbConfig = (user_id) =>
  request(`/api/db-config${user_id != null ? `?user_id=${user_id}` : ""}`);

export const saveDbConfig = (payload) =>
  request("/api/db-config", {
    method: "POST",
    body: JSON.stringify(payload),
  });

// Super Admin: turn automatic database-schema updates on/off.
export const setAutoSchema = (payload) =>
  request("/api/db-config/auto-schema", {
    method: "POST",
    body: JSON.stringify(payload),
  });

// template_keys [] = every template's PDFs; else only those templates'.
export const startProcessing = (user_id, template_keys = []) =>
  request("/api/process/start", {
    method: "POST",
    body: JSON.stringify({ user_id, template_keys }),
  });

export const getActiveTemplates = () => request("/api/templates/active");

// Files in Input per template: waiting / being processed now.
export const getInputWaiting = (userId) =>
  request(`/api/input/waiting${userId ? `?user_id=${encodeURIComponent(userId)}` : ""}`);

// Scheduler menu (Super Admin / Admin).
export const getSchedules = (userId) => request(`/api/schedules?user_id=${encodeURIComponent(userId)}`);
export const saveSchedule = (schedule) =>
  request("/api/schedules", { method: "POST", body: JSON.stringify(schedule) });
export const setScheduleActive = (id, userId, active) =>
  request(`/api/schedules/${id}/active`, { method: "POST", body: JSON.stringify({ user_id: userId, active }) });
export const deleteSchedule = (id, userId) =>
  request(`/api/schedules/${id}/delete`, { method: "POST", body: JSON.stringify({ user_id: userId }) });
export const runScheduleNow = (id, userId) =>
  request(`/api/schedules/${id}/run-now`, { method: "POST", body: JSON.stringify({ user_id: userId }) });

export const startTraining = (user_id) =>
  request(`/api/train${user_id != null ? `?user_id=${user_id}` : ""}`, { method: "POST" });

export const getTrainFiles = () => request("/api/train/files");

export const trainFileUrl = (name) =>
  withToken(`${API_BASE}/api/train/file?name=${encodeURIComponent(name)}`);

// `brief` leaves out the per-file result list - use it for progress polling
// (every signed-in user's screen polls while a run is going).
// A process job is the given user's own (users process side by side).
export const getActiveJob = (mode, brief = false, user_id = null) =>
  request(`/api/job/active?${mode ? `mode=${mode}&` : ""}${brief ? "brief=1&" : ""}${user_id ? `user_id=${user_id}` : ""}`);

// Progress bars: a user's own runs; a Super Admin gets every user's.
export const getActiveJobs = (user_id) => request(`/api/jobs/active?user_id=${user_id || ""}`);

export const getStatus = (jobId, brief = false) =>
  request(`/api/process/status/${jobId}${brief ? "?brief=1" : ""}`);

export const getResult = (jobId) =>
  request(`/api/process/result/${jobId}`);

export const getBatches = (templates) => request(`/api/batches?${templatesQuery(templates)}`);

export const manualDownloadUrl = (userId, kind = "user") =>
  withToken(`${API_BASE}/api/manual/download?user_id=${encodeURIComponent(userId)}&kind=${kind}`);

export const batchDownloadUrl = (batch, docNo, entryNo) => {
  let url = `${API_BASE}/api/batches/download?batch=${encodeURIComponent(batch)}`;
  if (docNo) url += `&doc_no=${encodeURIComponent(docNo)}`;
  if (entryNo) url += `&entry_no=${encodeURIComponent(entryNo)}`;
  return withToken(url);
};

// A plain <a href> to this URL can't show a clean error - a failed
// download (e.g. a Document No. collision) just navigates the browser to
// the raw JSON. Fetch it instead so a rejection surfaces the same clean
// message a normal API error would, and only save the file on success.
export const downloadBatchFile = async (batch, docNo, entryNo) => {
  let res;
  try {
    res = await fetch(batchDownloadUrl(batch, docNo, entryNo), { headers: authHeaders() });
  } catch {
    throw new Error("Could not reach the server. Check your connection and try again.");
  }
  if (!res.ok) {
    endSessionIfExpired(res, !!getToken());
    throw new Error(await errorMessageFor(res));
  }

  const blob = await res.blob();
  const disposition = res.headers.get("Content-Disposition") || "";
  const match = disposition.match(/filename="?([^"]+)"?/);
  return { blob, filename: match ? match[1] : `${batch}.xlsx` };
};

// Super Admin only - who/when downloaded this batch, and the Document
// No./Entry No. each download produced.
export const getBatchHistory = (batch, userId) =>
  request(`/api/batches/history?batch=${encodeURIComponent(batch)}&user_id=${encodeURIComponent(userId)}`);

// Super Admin only - exports a batch's EXISTING data (no minting, no
// locking, no marking downloaded - see app.py's export_batch).
export const batchExportUrl = (batch, userId) =>
  withToken(`${API_BASE}/api/batches/export?batch=${encodeURIComponent(batch)}&user_id=${encodeURIComponent(userId)}`);

export const exportBatchFile = async (batch, userId) => {
  let res;
  try {
    res = await fetch(batchExportUrl(batch, userId), { headers: authHeaders() });
  } catch {
    throw new Error("Could not reach the server. Check your connection and try again.");
  }
  if (!res.ok) {
    endSessionIfExpired(res, !!getToken());
    throw new Error(await errorMessageFor(res));
  }

  const blob = await res.blob();
  const disposition = res.headers.get("Content-Disposition") || "";
  const match = disposition.match(/filename="?([^"]+)"?/);
  return { blob, filename: match ? match[1] : `${batch}_export.xlsx` };
};

// Super Admin only - soft-deletes one batch (marks its tracker rows
// deleted rather than removing any record - see database.soft_delete_batch).
export const deleteBatch = (batch, user_id) =>
  request("/api/batches/delete", {
    method: "POST",
    body: JSON.stringify({ batch, user_id }),
  });

// Super Admin only - soft-deletes every batch currently on the Dashboard.
export const deleteAllBatches = (user_id) =>
  request("/api/batches/delete-all", {
    method: "POST",
    body: JSON.stringify({ user_id }),
  });

// Super Admin only - the Reports menu. Each report runs a parameterless
// stored procedure server-side (see database.REPORTS/run_report); this
// file never knows a report's own columns, just passes its key through.
export const getReports = (userId) =>
  request(`/api/reports?user_id=${encodeURIComponent(userId)}`);

export const runReport = (key, userId) =>
  request(`/api/reports/${encodeURIComponent(key)}/run?user_id=${encodeURIComponent(userId)}`);

const _reportExportFile = async (key, format, userId, fallbackExt) => {
  const url = withToken(
    `${API_BASE}/api/reports/${encodeURIComponent(key)}/export/${format}` +
    `?user_id=${encodeURIComponent(userId)}`);
  let res;
  try {
    res = await fetch(url, { headers: authHeaders() });
  } catch {
    throw new Error("Could not reach the server. Check your connection and try again.");
  }
  if (!res.ok) {
    endSessionIfExpired(res, !!getToken());
    throw new Error(await errorMessageFor(res));
  }
  const blob = await res.blob();
  const disposition = res.headers.get("Content-Disposition") || "";
  const match = disposition.match(/filename="?([^"]+)"?/);
  return { blob, filename: match ? match[1] : `${key}.${fallbackExt}` };
};

export const exportReportExcel = (key, userId) => _reportExportFile(key, "excel", userId, "xlsx");
export const exportReportPdf = (key, userId) => _reportExportFile(key, "pdf", userId, "pdf");

export const getFormats = () => request("/api/formats");

export const getMapping = () => request("/api/mapping");

export const saveMapping = (mapping, user_id) =>
  request("/api/mapping", {
    method: "POST",
    body: JSON.stringify({ mapping, user_id }),
  });

export const getFields = () => request("/api/fields");

export const saveFields = (columns, user_id) =>
  request("/api/fields", {
    method: "POST",
    body: JSON.stringify({ columns, user_id }),
  });

export const getTemplates = () => request("/api/templates");

export const saveTemplate = (payload) =>
  request("/api/templates", {
    method: "POST",
    body: JSON.stringify(payload),
  });

export const deleteTemplate = (key, user_id) =>
  request("/api/templates/delete", {
    method: "POST",
    body: JSON.stringify({ key, user_id }),
  });

export const activateTemplate = (key, user_id) =>
  request("/api/templates/activate", {
    method: "POST",
    body: JSON.stringify({ key, user_id }),
  });

export const getTemplateHistory = (key) =>
  request(`/api/templates/history?key=${encodeURIComponent(key)}`);

export const login = async (username, password) => {
  const user = await request("/api/login", {
    method: "POST",
    body: JSON.stringify({ username, password }),
  });
  // The token is kept apart from the user record App.jsx persists.
  const { token, ...rest } = user;
  setToken(token);
  return rest;
};

export const forgotPassword = (username, email) =>
  request("/api/forgot-password", {
    method: "POST",
    body: JSON.stringify({ username, email }),
  });

export const changePassword = (user_id, current_password, new_password) =>
  request("/api/change-password", {
    method: "POST",
    body: JSON.stringify({ user_id, current_password, new_password }),
  });

export const getUsers = () => request("/api/users");

export const getUserLoginHistory = (targetUserId, callerUserId) =>
  request(`/api/users/${encodeURIComponent(targetUserId)}/login-history?user_id=${encodeURIComponent(callerUserId)}`);

// Sign out on the server too (stamps the logout time, cancels the token).
export const logoutSession = () => request("/api/logout", { method: "POST", body: "{}" });

export const createUser = (username, email, user_type_id, created_by, password, full_name) =>
  request("/api/users", {
    method: "POST",
    body: JSON.stringify({ username, email, user_type_id, created_by, password, full_name }),
  });

export const setUserActive = (user_id, is_active, modified_by) =>
  request("/api/users/active", {
    method: "POST",
    body: JSON.stringify({ user_id, is_active, modified_by }),
  });

export const adminResetPassword = (user_id, target_user_id, new_password) =>
  request("/api/users/reset-password", {
    method: "POST",
    body: JSON.stringify({ user_id, target_user_id, new_password: new_password || null }),
  });

// new_password blank = keep the user's current password.
export const adminUpdateUser = (user_id, target_user_id, { full_name, email, user_type_id, new_password }) =>
  request("/api/users/update", {
    method: "POST",
    body: JSON.stringify({ user_id, target_user_id, full_name, email, user_type_id,
                           new_password: new_password || null }),
  });

export const adminChangeUserType = (user_id, target_user_id, new_user_type_id) =>
  request("/api/users/change-type", {
    method: "POST",
    body: JSON.stringify({ user_id, target_user_id, new_user_type_id }),
  });

// Performance Settings (Super Admin only): readers, OCR threads, RAM budget.
export const getPerformance = (user_id) => request(`/api/performance?user_id=${user_id || ""}`);
const perfPost = (path, payload) => request(path, { method: "POST", body: JSON.stringify(payload) });
export const planPerformance = (payload) => perfPost("/api/performance/plan", payload);
export const testPerformance = (payload) => perfPost("/api/performance/test", payload);
export const savePerformance = (payload) => perfPost("/api/performance/save", payload);
export const getSqlMemory = (user_id) => request(`/api/performance/sql-memory?user_id=${user_id || ""}`);
export const downloadSqlMemoryExcel = async (user_id) => {
  let res;
  try {
    res = await fetch(withToken(`${API_BASE}/api/performance/sql-memory/excel?user_id=${encodeURIComponent(user_id || "")}`),
                      { headers: authHeaders() });
  } catch {
    throw new Error("Could not reach the server. Check your connection and try again.");
  }
  if (!res.ok) {
    endSessionIfExpired(res, !!getToken());
    throw new Error(await errorMessageFor(res));
  }
  const blob = await res.blob();
  const match = (res.headers.get("Content-Disposition") || "").match(/filename="?([^"]+)"?/);
  return { blob, filename: match ? match[1] : "SQL_Server_Memory.xlsx" };
};

export const getMailSettings = (user_id) =>
  request(`/api/mail-settings${user_id != null ? `?user_id=${user_id}` : ""}`);

export const saveMailSettings = (payload) =>
  request("/api/mail-settings", {
    method: "POST",
    body: JSON.stringify(payload),
  });

export const getActiveAnnouncements = () => request("/api/announcements/active");

export const getAnnouncements = (user_id) =>
  request(`/api/announcements${user_id != null ? `?user_id=${user_id}` : ""}`);

export const createAnnouncement = async ({ title, body_text, video_url, end_datetime, user_id, image }) => {
  const form = new FormData();
  form.append("title", title);
  form.append("body_text", body_text || "");
  form.append("video_url", video_url || "");
  form.append("end_datetime", end_datetime);
  if (user_id != null) form.append("user_id", user_id);
  if (image) form.append("image", image);

  let res;
  try {
    res = await fetch(API_BASE + "/api/announcements", { method: "POST", body: form, headers: authHeaders() });
  } catch {
    throw new Error("Could not reach the server. Check your connection and try again.");
  }
  if (!res.ok) {
    endSessionIfExpired(res, !!getToken());
    let detail;
    try { detail = (await res.json()).detail; } catch {
      if (isGatewayError(res)) throw new Error(NETWORK_ISSUE);
      detail = res.statusText;
    }
    throw new Error((typeof detail === "string" ? detail : detail?.message) || `Request failed (${res.status})`);
  }
  return res.json();
};

export const stopAnnouncement = (announcement_id, user_id) =>
  request(`/api/announcements/${announcement_id}/stop`, {
    method: "POST",
    body: JSON.stringify({ user_id }),
  });

export const announcementImageUrl = (path) => `${API_BASE}/announcement_media/${encodeURIComponent(path)}`;

export const clearFormats = (user_id) =>
  request(`/api/formats${user_id != null ? `?user_id=${user_id}` : ""}`, { method: "DELETE" });

const sub = (subpath) =>
  subpath ? `?subpath=${encodeURIComponent(subpath)}` : "";

export const getInputFiles = (subpath = "") =>
  request(`/api/input/files${sub(subpath)}`);

export const uploadInputFiles = async (fileList, subpath = "", user_id) => {
  const form = new FormData();
  for (const f of fileList) form.append("files", f);

  const q = sub(subpath);
  const url =
    `/api/input/upload${q}` +
    (user_id != null ? `${q ? "&" : "?"}user_id=${user_id}` : "");

  let res;
  try {
    res = await fetch(API_BASE + url, {
      method: "POST",
      body: form, // let the browser set the multipart Content-Type/boundary
      headers: authHeaders(),
    });
  } catch {
    throw new Error("Could not reach the server. Check your connection and try again.");
  }

  if (!res.ok) {
    endSessionIfExpired(res, !!getToken());
    let detail;
    try {
      detail = (await res.json()).detail;
    } catch {
      if (isGatewayError(res)) throw new Error(NETWORK_ISSUE);
      detail = res.statusText;
    }
    throw new Error(
      (typeof detail === "string" ? detail : detail?.message) ||
        `Upload failed (${res.status})`
    );
  }
  return res.json();
};

// File Explorer's retry tabs (Unsupported / Pending in SF / Deleted) - list
// the files sitting in that status folder, and retry one or more of them
// (move back into Input, mark re-initiated, start a processing run).
export const getStatusFiles = (status, user_id) =>
  request(`/api/input/status-files?status=${encodeURIComponent(status)}`
    + (user_id != null ? `&user_id=${encodeURIComponent(user_id)}` : ""));

export const retryInputFiles = (status, filenames, user_id) =>
  request("/api/input/retry", {
    method: "POST",
    body: JSON.stringify({ status, filenames, user_id }),
  });

export const getPublishConfig = (user_id) =>
  request(`/api/publish-config${user_id != null ? `?user_id=${user_id}` : ""}`);

export const savePublishConfig = (publish_root, user_id) =>
  request("/api/publish-config", {
    method: "POST",
    body: JSON.stringify({ publish_root, user_id }),
  });

export const getPublishStatus = (environment, user_id) =>
  request(`/api/deploy/status?environment=${environment}${user_id != null ? `&user_id=${user_id}` : ""}`);

export const publishDeploy = (environment, user_id) =>
  request("/api/deploy/publish", {
    method: "POST",
    body: JSON.stringify({ environment, user_id }),
  });

export const getBackups = () => request("/api/backups");

export const restoreBackup = (name, user_id) =>
  request("/api/backups/restore", {
    method: "POST",
    body: JSON.stringify({ name, user_id }),
  });

// Cortex chat (the PIIPS server asks the separate Cortex application with PIIPS's access key).
export const askGpt = (text, chat) =>
  request("/api/gpt/ask", { method: "POST", body: JSON.stringify({ text, chat }) });

// Open a chat: Cortex mints a fresh chat id for this logged-in user (one live chat per user).
export const newGptChat = () =>
  request("/api/gpt/new", { method: "POST", body: JSON.stringify({}) });

// New chat: Cortex refreshes (replaces) this user's chat id; the old one is expired.
export const refreshGptChat = () =>
  request("/api/gpt/refresh", { method: "POST", body: JSON.stringify({}) });

// A Cortex topic picture, proxied by the PIIPS server (which adds the access key). Used by the chat's
// details drawer. withToken() carries the login token in the URL, since an <img> can't send a header.
export const gptPictureUrl = (name) =>
  withToken(`${API_BASE}/api/gpt/picture/${encodeURIComponent(name)}`);

// Is the PIIPS GPT chat switched on (Super Admin controls it)?
export const gptConfig = () => request("/api/gpt/config");
// opts: { enabled?, url?, key?, user_id }
export const setGptConfig = (opts) =>
  request("/api/gpt/config", { method: "POST", body: JSON.stringify(opts) });
