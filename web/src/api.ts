import type {
  DashboardStats,
  DocumentFolder,
  Invoice,
  Issue,
  IssueStatus,
  MprReport,
  OrgStaffDetail,
  PortalDocument,
  PortalQueryTicket,
  Project,
  ProjectRateSummary,
  RateItem,
  SiteRfi,
  StaffMeta,
  TokenResponse,
  User,
  InventoryItem,
  InventorySheet,
  InventorySheetSummary,
  Vendor,
  VendorBill,
  VendorDocument,
} from "./types";

const API_URL = (import.meta.env.VITE_API_URL as string | undefined)?.replace(/\/$/, "") || "";

export type Notification = {
  id: number;
  user_id: number;
  issue_id: number | null;
  link?: string | null;
  title: string;
  message: string;
  is_read: boolean;
  created_at: string;
};

/** One item of the signed-in user's "today" to-do list. */
export type TaskItem = {
  key: string;
  title: string;
  detail: string;
  count: number;
  link: string;
  urgent: boolean;
};

// Road / highway photos bundled with the portal; stand in for old demo stock images.
const ROAD_PHOTOS = [
  "/packages/mahagaon-khawasa.jpg",
  "/packages/borkhedi-kelapur.jpg",
  "/packages/jabalpur-lakhnadon.jpg",
  "/dash-hero.jpg",
  "/landing-road.jpg",
];

export function mediaUrl(path?: string | null) {
  if (!path) return "";
  // Seeded demo defects point at stock photos (some show flowers): use a road photo instead.
  if (path.includes("images.unsplash.com")) {
    let h = 0;
    for (const ch of path) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
    return ROAD_PHOTOS[h % ROAD_PHOTOS.length];
  }
  if (path.startsWith("http://") || path.startsWith("https://")) return path;
  const name = path.split(/[/\\]/).pop() || path;
  return `${API_URL}/uploads/${name}`;
}

class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

async function request<T>(
  path: string,
  options: RequestInit & { token?: string | null } = {}
): Promise<T> {
  const headers = new Headers(options.headers || {});
  if (options.token) headers.set("Authorization", `Bearer ${options.token}`);
  if (options.body && !(options.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const res = await fetch(`${API_URL}${path}`, { ...options, headers });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const data = await res.json();
      detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
    } catch {
      /* ignore */
    }
    throw new ApiError(detail || "Request failed", res.status);
  }
  if (res.status === 204) return undefined as T;
  const type = res.headers.get("Content-Type") || "";
  if (type.includes("application/json")) return res.json();
  return res as unknown as T;
}

export const api = {
  login: (email: string, password: string, mfaPin?: string) =>
    request<TokenResponse>("/api/v1/auth/login/json", {
      method: "POST",
      body: JSON.stringify({ email, password, mfa_pin: mfaPin || undefined }),
    }),

  /** Emails a reset link (same answer whether or not the email has an account). */
  forgotPassword: (email: string) =>
    request<{ ok: boolean; detail: string }>("/api/v1/auth/forgot-password", {
      method: "POST",
      body: JSON.stringify({ email }),
    }),
  resetPassword: (token: string, newPassword: string) =>
    request<{ ok: boolean }>("/api/v1/auth/reset-password", {
      method: "POST",
      body: JSON.stringify({ token, new_password: newPassword }),
    }),

  me: (token: string) => request<User>("/api/v1/auth/me", { token }),
  /** Report by month: defects, bills, work done, contractor-wise progress, attendance. */
  monthlyReport: (token: string, month: string, projectId?: number) =>
    request<Record<string, unknown>>(
      `/api/v1/analytics/monthly?month=${month}${projectId ? `&project_id=${projectId}` : ""}`,
      { token }
    ),
  /** Any signed-in user: change their own password. */
  changePassword: (token: string, currentPassword: string, newPassword: string) =>
    request<{ ok: boolean }>("/api/v1/auth/change-password", {
      method: "POST",
      token,
      body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
    }),

  /** KPIs for a project; `contractorId` narrows them to one vendor's contractor login. */
  dashboard: (token: string, projectId?: number | null, contractorId?: number | null) => {
    const qs = new URLSearchParams();
    if (projectId) qs.set("project_id", String(projectId));
    if (contractorId) qs.set("contractor_id", String(contractorId));
    const q = qs.toString();
    return request<DashboardStats>(`/api/v1/analytics/dashboard${q ? `?${q}` : ""}`, { token });
  },

  projects: (token: string) => request<Project[]>("/api/v1/projects", { token }),

  createProject: (
    token: string,
    body: {
      name: string;
      title?: string;
      short_name?: string;
      location: string;
      description?: string;
      chainage_from?: string;
      chainage_to?: string;
      contractor_ids?: number[];
      surveyor_ids?: number[];
    }
  ) =>
    request<Project>("/api/v1/projects", {
      method: "POST",
      token,
      body: JSON.stringify(body),
    }),

  updateProject: (
    token: string,
    id: number,
    body: Partial<{
      name: string;
      title: string | null;
      short_name: string | null;
      location: string;
      description: string | null;
      chainage_from: string | null;
      chainage_to: string | null;
      is_active: boolean;
      authority: string;
      project_impl_authority: string;
      concessionaire: string;
      gmc_name: string;
      epc_contractor: string;
      contractor_ids: number[];
      surveyor_ids: number[];
    }>
  ) =>
    request<Project>(`/api/v1/projects/${id}`, {
      method: "PATCH",
      token,
      body: JSON.stringify(body),
    }),

  projectInventory: (token: string, projectId: number) =>
    request<InventoryItem[]>(`/api/v1/projects/${projectId}/inventory`, { token }),

  /** Save the whole scope table in order (GMC Experts). */
  saveProjectInventory: (token: string, projectId: number, rows: { scope: string; description: string }[]) =>
    request<InventoryItem[]>(`/api/v1/projects/${projectId}/inventory`, {
      method: "PUT",
      token,
      body: JSON.stringify(rows),
    }),

  inventorySheets: (token: string, projectId: number) =>
    request<InventorySheetSummary[]>(`/api/v1/projects/${projectId}/inventory-sheets`, { token }),

  inventorySheet: (token: string, projectId: number, sheetId: number) =>
    request<InventorySheet>(`/api/v1/projects/${projectId}/inventory-sheets/${sheetId}`, { token }),

  saveInventorySheet: (
    token: string,
    projectId: number,
    sheetId: number,
    body: { name?: string; grid: string[][]; merges: number[][] }
  ) =>
    request<InventorySheet>(`/api/v1/projects/${projectId}/inventory-sheets/${sheetId}`, {
      method: "PUT",
      token,
      body: JSON.stringify(body),
    }),

  createInventorySheet: (token: string, projectId: number, body: { name: string; grid: string[][] }) =>
    request<InventorySheet>(`/api/v1/projects/${projectId}/inventory-sheets`, {
      method: "POST",
      token,
      body: JSON.stringify(body),
    }),

  renameInventorySheet: (token: string, projectId: number, sheetId: number, name: string) =>
    request<InventorySheetSummary>(`/api/v1/projects/${projectId}/inventory-sheets/${sheetId}`, {
      method: "PATCH",
      token,
      body: JSON.stringify({ name }),
    }),

  deleteInventorySheet: (token: string, projectId: number, sheetId: number) =>
    request<void>(`/api/v1/projects/${projectId}/inventory-sheets/${sheetId}`, { method: "DELETE", token }),

  /** Replace a package's inventory tabs with the visible sheets of an .xlsx file. */
  importInventoryWorkbook: (token: string, projectId: number, file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return request<InventorySheetSummary[]>(`/api/v1/projects/${projectId}/inventory-sheets/import`, {
      method: "POST",
      token,
      body: fd,
    });
  },

  uploadProjectImage: (token: string, id: number, file: File) => {
    const fd = new FormData();
    fd.append("photo", file);
    return request<Project>(`/api/v1/projects/${id}/image`, { method: "POST", token, body: fd });
  },

  users: (token: string, role?: string) =>
    request<User[]>(`/api/v1/users${role ? `?role=${role}` : ""}`, { token }),

  createUser: (
    token: string,
    body: {
      email: string;
      full_name: string;
      role: string;
      password: string;
      phone?: string;
      is_active?: boolean;
    }
  ) =>
    request<User>("/api/v1/users", {
      method: "POST",
      token,
      body: JSON.stringify(body),
    }),

  updateUser: (token: string, id: number, body: Record<string, unknown>) =>
    request<User>(`/api/v1/users/${id}`, {
      method: "PATCH",
      token,
      body: JSON.stringify(body),
    }),

  issues: (token: string, status?: IssueStatus | null, projectId?: number | null) => {
    const params = new URLSearchParams();
    if (status) params.set("status", status);
    if (projectId) params.set("project_id", String(projectId));
    const q = params.toString();
    return request<Issue[]>(`/api/v1/issues${q ? `?${q}` : ""}`, { token });
  },

  issue: (token: string, id: number) => request<Issue>(`/api/v1/issues/${id}`, { token }),

  startIssue: (token: string, id: number) =>
    request<Issue>(`/api/v1/issues/${id}/start`, { method: "POST", token }),

  reworkStart: (token: string, id: number) =>
    request<Issue>(`/api/v1/issues/${id}/rework/start`, { method: "POST", token }),

  completeIssue: (token: string, id: number, form: FormData) =>
    request<Issue>(`/api/v1/issues/${id}/complete`, { method: "POST", token, body: form }),

  /** NHIPMPL's check after GMC verification: approve (closed) or send back for rework. */
  nhipmplVerify: (token: string, id: number, action: "approve" | "reject", comments?: string) => {
    const fd = new FormData();
    fd.append("action", action);
    if (comments) fd.append("comments", comments);
    return request<Issue>(`/api/v1/issues/${id}/verify/nhipmpl`, { method: "POST", token, body: fd });
  },

  /** GMC Experts: delete a defect raised by mistake. */
  deleteIssue: (token: string, id: number) =>
    request<{ ok: boolean }>(`/api/v1/issues/${id}`, { method: "DELETE", token }),

  approveIssue: (token: string, id: number, form: FormData) =>
    request<Issue>(`/api/v1/issues/${id}/verify/approve`, { method: "POST", token, body: form }),

  rejectIssue: (token: string, id: number, form: FormData) =>
    request<Issue>(`/api/v1/issues/${id}/verify/reject`, { method: "POST", token, body: form }),

  adminUpdateIssue: (token: string, id: number, body: Record<string, unknown>) =>
    request<Issue>(`/api/v1/issues/${id}`, {
      method: "PATCH",
      token,
      body: JSON.stringify(body),
    }),

  exportExcel: async (
    token: string,
    params?: {
      project_id?: number;
      date_from?: string;
      date_to?: string;
      package_name?: string;
      report_title?: string;
      prepared_by?: string;
      remarks?: string;
      period_type?: "daily" | "weekly" | "custom";
    }
  ) => {
    const q = new URLSearchParams();
    if (params?.project_id != null) q.set("project_id", String(params.project_id));
    if (params?.date_from) q.set("date_from", params.date_from);
    if (params?.date_to) q.set("date_to", params.date_to);
    if (params?.package_name) q.set("package_name", params.package_name);
    if (params?.report_title) q.set("report_title", params.report_title);
    if (params?.prepared_by) q.set("prepared_by", params.prepared_by);
    if (params?.remarks) q.set("remarks", params.remarks);
    if (params?.period_type) q.set("period_type", params.period_type);
    const qs = q.toString();
    const res = await fetch(`${API_URL}/api/v1/analytics/export/excel${qs ? `?${qs}` : ""}`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!res.ok) throw new ApiError("Export failed", res.status);
    return res.blob();
  },

  importExcel: async (token: string, file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return request<{
      ok: boolean;
      updated: number;
      skipped: number;
      errors: string[];
      imported_by: string;
      filename: string;
    }>("/api/v1/analytics/import/excel", { method: "POST", token, body: fd });
  },

  /** Fetch a single-record PDF (issue / RFI / query) as a Blob. */
  downloadPdf: async (token: string, path: string) => {
    const res = await fetch(`${API_URL}${path}`, { headers: { Authorization: `Bearer ${token}` } });
    if (!res.ok) {
      let detail = "PDF download failed";
      try {
        detail = (await res.json()).detail || detail;
      } catch {
        /* not JSON */
      }
      throw new ApiError(detail, res.status);
    }
    return res.blob();
  },

  exportPdf: async (token: string) => {
    const res = await fetch(`${API_URL}/api/v1/analytics/export/pdf`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!res.ok) throw new ApiError("Export failed", res.status);
    return res.blob();
  },

  catalog: (token: string) =>
    request<{
      categories: { id: string; name: string }[];
      types: { id: string; label: string; category_id: string }[];
    }>("/api/v1/catalog/defects", { token }),

  notificationTasks: (token: string) => request<TaskItem[]>("/api/v1/notifications/tasks", { token }),

  notifications: (token: string, unreadOnly = false) =>
    request<Notification[]>(
      `/api/v1/notifications${unreadOnly ? "?unread_only=true" : ""}`,
      { token }
    ),

  markNotificationRead: (token: string, id: number) =>
    request<Notification>(`/api/v1/notifications/${id}/read`, { method: "POST", token }),

  markAllNotificationsRead: (token: string) =>
    request<{ marked: number }>("/api/v1/notifications/read-all", { method: "POST", token }),

  rateItems: (token: string, projectId?: number) =>
    request<RateItem[]>(
      `/api/v1/rates${projectId ? `?project_id=${projectId}` : ""}`,
      { token }
    ),

  createRateItem: (
    token: string,
    body: {
      project_id: number;
      vendor_id?: number | null;
      item_no: string;
      description: string;
      unit: string;
      boq_quantity: number;
      rate: number;
      completed_quantity?: number;
      remarks?: string;
    }
  ) =>
    request<RateItem>("/api/v1/rates", {
      method: "POST",
      token,
      body: JSON.stringify(body),
    }),

  addQuantity: (
    token: string,
    itemId: number,
    body: { quantity: number; note?: string }
  ) =>
    request<{ id: number; quantity: number; amount: number }>(`/api/v1/rates/${itemId}/quantity`, {
      method: "POST",
      token,
      body: JSON.stringify(body),
    }),

  updateRateItem: (
    token: string,
    id: number,
    body: Partial<{
      vendor_id: number | null;
      item_no: string;
      description: string;
      unit: string;
      boq_quantity: number;
      rate: number;
      completed_quantity: number;
      remarks: string | null;
    }>
  ) =>
    request<RateItem>(`/api/v1/rates/${id}`, { method: "PATCH", token, body: JSON.stringify(body) }),

  vendorBills: (token: string, projectId: number, vendorId?: number) =>
    request<VendorBill[]>(
      `/api/v1/rates/bills?project_id=${projectId}${vendorId ? `&vendor_id=${vendorId}` : ""}`,
      { token }
    ),

  /** Record a vendor bill; each line's quantity is capped at the item's remaining quantity. */
  createVendorBill: (
    token: string,
    body: {
      project_id: number;
      vendor_id: number;
      bill_no: string;
      bill_date: string;
      note?: string;
      lines: { rate_item_id: number; quantity: number }[];
    }
  ) => request<VendorBill>("/api/v1/rates/bills", { method: "POST", token, body: JSON.stringify(body) }),

  /** RA bill in the proforma-invoice layout (header + abstract sheet lines). */
  raBill: (token: string, projectId: number, vendorId: number, billNo: string) =>
    request<Record<string, unknown>>(
      `/api/v1/rates/bills/ra?project_id=${projectId}&vendor_id=${vendorId}&bill_no=${encodeURIComponent(billNo)}`,
      { token }
    ),

  /** GMC Experts: attach supporting documents to a vendor bill. */
  uploadBillDocuments: (token: string, projectId: number, vendorId: number, billNo: string, files: File[]) => {
    const fd = new FormData();
    fd.append("project_id", String(projectId));
    fd.append("vendor_id", String(vendorId));
    fd.append("bill_no", billNo);
    for (const f of files) fd.append("files", f);
    return request<{ ok: boolean }>("/api/v1/rates/bills/documents", { method: "POST", token, body: fd });
  },

  /** GMC Experts: invoice / recommendation details of a vendor bill. */
  saveBillDetails: (
    token: string,
    body: { project_id: number; vendor_id: number; bill_no: string; details: Record<string, string> }
  ) =>
    request<{ ok: boolean }>("/api/v1/rates/bills/details", { method: "PUT", token, body: JSON.stringify(body) }),

  deleteBillDocument: (token: string, docId: number) =>
    request<{ ok: boolean }>(`/api/v1/rates/bills/documents/${docId}`, { method: "DELETE", token }),

  /** GMC Experts: cancel a bill with comments; its quantities go back to the BOQ items. */
  cancelVendorBill: (token: string, body: { project_id: number; vendor_id: number; bill_no: string; comments: string }) =>
    request<{ ok: boolean }>("/api/v1/rates/bills/cancel", { method: "POST", token, body: JSON.stringify(body) }),

  /** Sample BOQ sheet (BOQ format with row formulas) to fill and import. */
  downloadBoqTemplate: async (token: string) => {
    const res = await fetch(`${API_URL}/api/v1/rates/template`, { headers: { Authorization: `Bearer ${token}` } });
    if (!res.ok) throw new ApiError("Could not download the BOQ sample", res.status);
    return res.blob();
  },

  /** Import BOQ items from the filled sample into a package (optionally for one vendor). */
  importBoq: (token: string, projectId: number, file: File, vendorId?: number | null) => {
    const fd = new FormData();
    fd.append("project_id", String(projectId));
    if (vendorId) fd.append("vendor_id", String(vendorId));
    fd.append("file", file);
    return request<{ created: number; updated: number; skipped: number; problems: string[] }>("/api/v1/rates/import", {
      method: "POST",
      token,
      body: fd,
    });
  },

  /** GMC Experts: replace a defect's before / completion / verification photo. */
  replaceIssuePhoto: (token: string, issueId: number, kind: "before" | "completion" | "verification", file: File) => {
    const fd = new FormData();
    fd.append("kind", kind);
    fd.append("photo", file);
    return request<Issue>(`/api/v1/issues/${issueId}/photos`, { method: "POST", token, body: fd });
  },

  deleteRateItem: (token: string, id: number) =>
    request<void>(`/api/v1/rates/${id}`, { method: "DELETE", token }),

  projectRateSummary: (token: string, projectId: number) =>
    request<ProjectRateSummary>(`/api/v1/rates/summary/${projectId}`, { token }),

  invoices: (token: string) => request<Invoice[]>("/api/v1/billing/invoices", { token }),

  createInvoice: (
    token: string,
    body: {
      project_id: number;
      invoice_no: string;
      invoice_date: string;
      payment_type: string;
      amount: number;
      chainage_from?: string;
      chainage_to?: string;
      notes?: string;
      piu?: string;
      faro?: string;
      bill_from?: string;
      bill_to?: string;
      project_title?: string;
      authority_engineer?: string;
      contractor_name?: string;
      contract_price?: number;
      summary?: Record<string, unknown>;
      signature_name?: string;
    }
  ) =>
    request<Invoice>("/api/v1/billing/invoices", {
      method: "POST",
      token,
      body: JSON.stringify(body),
    }),

  billingSummaryTemplate: (token: string) =>
    request<Record<string, unknown>>("/api/v1/billing/summary-template", { token }),

  updateInvoiceSummary: (
    token: string,
    id: number,
    body: {
      project_title?: string;
      authority_engineer?: string;
      contractor_name?: string;
      contract_price?: number;
      summary: Record<string, unknown>;
      signature_name?: string;
      amount?: number;
    }
  ) =>
    request<Invoice>(`/api/v1/billing/invoices/${id}/summary`, {
      method: "PUT",
      token,
      body: JSON.stringify(body),
    }),

  recommendInvoice: (
    token: string,
    id: number,
    body: {
      payment_mode: string;
      recommended_amount: number;
      calculation_note?: string;
      note?: string;
    }
  ) =>
    request<Invoice>(`/api/v1/billing/invoices/${id}/recommend`, {
      method: "POST",
      token,
      body: JSON.stringify(body),
    }),

  approveInvoice: (
    token: string,
    id: number,
    body: { upc: string; note?: string; approved_amount?: number; voucher_no?: string }
  ) =>
    request<Invoice>(`/api/v1/billing/invoices/${id}/approve`, {
      method: "POST",
      token,
      body: JSON.stringify(body),
    }),

  rejectInvoice: (token: string, id: number, body: { note?: string }) =>
    request<Invoice>(`/api/v1/billing/invoices/${id}/reject`, {
      method: "POST",
      token,
      body: JSON.stringify(body),
    }),

  seekInvoiceClarification: (token: string, id: number, body: { note?: string }) =>
    request<Invoice>(`/api/v1/billing/invoices/${id}/seek-clarification`, {
      method: "POST",
      token,
      body: JSON.stringify(body),
    }),

  submitInvoiceClarification: (token: string, id: number, body: { note?: string }) =>
    request<Invoice>(`/api/v1/billing/invoices/${id}/clarify`, {
      method: "POST",
      token,
      body: JSON.stringify(body),
    }),

  withdrawInvoice: (token: string, id: number, body: { note?: string }) =>
    request<Invoice>(`/api/v1/billing/invoices/${id}/withdraw`, {
      method: "POST",
      token,
      body: JSON.stringify(body),
    }),

  /** Edit a bill (GMC Experts: any; contractors: own bill still with GMC). */
  updateInvoice: (token: string, id: number, form: FormData) =>
    request<Invoice>(`/api/v1/billing/invoices/${id}`, { method: "PATCH", token, body: form }),

  deleteInvoice: (token: string, id: number) =>
    request<{ ok: boolean }>(`/api/v1/billing/invoices/${id}`, { method: "DELETE", token }),

  createInvoiceClaim: (token: string, form: FormData) =>
    request<Invoice>("/api/v1/billing/invoices/claim", { method: "POST", token, body: form }),

  gmcReviewInvoice: (
    token: string,
    id: number,
    status: "approved" | "not_approved",
    remark: string,
    files: File[] = []
  ) => {
    const fd = new FormData();
    fd.append("status", status);
    if (remark) fd.append("remark", remark);
    files.forEach((f) => fd.append("files", f));
    return request<Invoice>(`/api/v1/billing/invoices/${id}/gmc-review`, {
      method: "POST",
      token,
      body: fd,
    });
  },

  uploadFinalBill: (token: string, id: number, file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return request<Invoice>(`/api/v1/billing/invoices/${id}/final-bill`, {
      method: "POST",
      token,
      body: fd,
    });
  },

  uploadRecommendationDoc: (token: string, id: number, file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return request<Invoice>(`/api/v1/billing/invoices/${id}/recommendation-doc`, {
      method: "POST",
      token,
      body: fd,
    });
  },

  saveInvoiceDiary: (token: string, id: number, form: FormData) =>
    request<Invoice>(`/api/v1/billing/invoices/${id}/diary`, { method: "POST", token, body: form }),

  documents: (token: string, projectId?: number, folderId?: number) => {
    const qs = new URLSearchParams();
    if (projectId) qs.set("project_id", String(projectId));
    if (folderId != null) qs.set("folder_id", String(folderId));
    const q = qs.toString();
    return request<PortalDocument[]>(`/api/v1/documents${q ? `?${q}` : ""}`, { token });
  },

  documentFolders: (token: string) =>
    request<DocumentFolder[]>(`/api/v1/documents/folders`, { token }),

  seedDocumentFolders: (token: string) =>
    request<{ ok: boolean; message: string }>("/api/v1/documents/folders/seed", {
      method: "POST",
      token,
    }),

  createDocumentFolder: (token: string, name: string, parentId?: number | null) => {
    const fd = new FormData();
    fd.append("name", name);
    if (parentId != null) fd.append("parent_id", String(parentId));
    return request<DocumentFolder>("/api/v1/documents/folders", { method: "POST", token, body: fd });
  },

  renameDocumentFolder: (token: string, id: number, name: string) => {
    const fd = new FormData();
    fd.append("name", name);
    return request<DocumentFolder>(`/api/v1/documents/folders/${id}`, {
      method: "PATCH",
      token,
      body: fd,
    });
  },

  /** GMC Experts: delete a document (all versions). */
  deleteDocument: (token: string, docId: number) =>
    request<{ ok: boolean }>(`/api/v1/documents/${docId}`, { method: "DELETE", token }),

  /** Comment on a bill with optional attachments (GMC, NHIPMPL, own contractor). */
  commentInvoice: (token: string, id: number, note: string, files: File[] = []) => {
    const fd = new FormData();
    if (note) fd.append("note", note);
    files.forEach((f) => fd.append("files", f));
    return request<Invoice>(`/api/v1/billing/invoices/${id}/comment`, { method: "POST", token, body: fd });
  },
  /** NHIPMPL decision on a bill forwarded by GMC. */
  nhipmplReviewInvoice: (
    token: string,
    id: number,
    status: "approved" | "not_approved" | "clarification",
    remark: string,
    files: File[] = [],
    amount?: number
  ) => {
    const fd = new FormData();
    fd.append("status", status);
    if (remark) fd.append("remark", remark);
    if (amount != null && !Number.isNaN(amount)) fd.append("amount", String(amount));
    files.forEach((f) => fd.append("files", f));
    return request<Invoice>(`/api/v1/billing/invoices/${id}/nhipmpl-review`, { method: "POST", token, body: fd });
  },

  uploadDocument: (token: string, form: FormData) =>
    request<PortalDocument>("/api/v1/documents", { method: "POST", token, body: form }),

  vendors: (token: string) => request<Vendor[]>("/api/v1/vendors", { token }),

  vendorDocuments: (token: string, vendorId: number) =>
    request<VendorDocument[]>(`/api/v1/vendors/${vendorId}/documents`, { token }),

  /** Attach several files of one type (work_order, loa, boq, eot, bill). */
  uploadVendorDocuments: (token: string, vendorId: number, docType: string, files: File[]) => {
    const fd = new FormData();
    fd.append("doc_type", docType);
    for (const f of files) fd.append("files", f);
    return request<VendorDocument[]>(`/api/v1/vendors/${vendorId}/documents`, { method: "POST", token, body: fd });
  },

  deleteVendorDocument: (token: string, vendorId: number, docId: number) =>
    request<{ ok: boolean }>(`/api/v1/vendors/${vendorId}/documents/${docId}`, { method: "DELETE", token }),

  /** Update vendor details (JSON); files go through uploadVendorDocuments. */
  updateVendor: (token: string, id: number, body: Record<string, string | number | null>) =>
    request<Vendor>(`/api/v1/vendors/${id}`, {
      method: "PATCH",
      token,
      body: JSON.stringify(body),
    }),

  /** Import a WO/PO register + BOQ quantity tracker workbook into a package. */
  importVendorTracker: (token: string, projectId: number, file: File, sync = false) => {
    const fd = new FormData();
    fd.append("project_id", String(projectId));
    fd.append("file", file);
    if (sync) fd.append("sync", "true");
    return request<{
      orders: number;
      added_orders: number;
      skipped_orders?: number;
      added_items?: number;
      updated_orders?: number;
      removed_orders?: number;
      items_updated?: number;
      items_added?: number;
      items_removed?: number;
    }>(
      "/api/v1/vendors/import-tracker",
      { method: "POST", token, body: fd }
    );
  },

  /** GMC Experts: delete a vendor with its BOQ items. */
  deleteVendor: (token: string, id: number) =>
    request<{ ok: boolean }>(`/api/v1/vendors/${id}`, { method: "DELETE", token }),

  createVendor: (token: string, form: FormData) =>
    request<Vendor>("/api/v1/vendors", {
      method: "POST",
      token,
      body: form,
    }),

  listMpr: (token: string, projectId?: number) =>
    request<MprReport[]>(`/api/v1/mpr${projectId ? `?project_id=${projectId}` : ""}`, { token }),

  createMpr: (token: string, form: FormData) =>
    request<MprReport>("/api/v1/mpr", { method: "POST", token, body: form }),

  /** MIS Report Excel layout. */
  downloadMisTemplate: async (token: string) => {
    const res = await fetch(`${API_URL}/api/v1/mpr/template`, { headers: { Authorization: `Bearer ${token}` } });
    if (!res.ok) throw new ApiError("Could not download the template", res.status);
    return res.blob();
  },

  /** Upload MIS reports from Excel (one row per package / vendor / day). */
  importMis: (token: string, file: File, projectId?: number) => {
    const fd = new FormData();
    fd.append("file", file);
    if (projectId) fd.append("project_id", String(projectId));
    return request<{ added: number; updated: number; errors: string[]; error_count: number }>("/api/v1/mpr/import", {
      method: "POST",
      token,
      body: fd,
    });
  },

  uploadMprPdf: (token: string, id: number, file: File) => {
    const fd = new FormData();
    fd.append("pdf_file", file);
    return request<MprReport>(`/api/v1/mpr/${id}/pdf`, { method: "POST", token, body: fd });
  },

  reviewMpr: (
    token: string,
    id: number,
    body: { review_status: "pending" | "approved" | "not_approved"; review_remark?: string }
  ) => {
    const fd = new FormData();
    fd.append("review_status", body.review_status);
    if (body.review_remark != null) fd.append("review_remark", body.review_remark);
    return request<MprReport>(`/api/v1/mpr/${id}/review`, { method: "POST", token, body: fd });
  },

  staffMeta: (token: string) => request<StaffMeta>("/api/v1/staff-details/meta", { token }),

  staffDetails: (token: string, organization?: string) =>
    request<OrgStaffDetail[]>(
      `/api/v1/staff-details${organization ? `?organization=${encodeURIComponent(organization)}` : ""}`,
      { token }
    ),

  createStaffDetail: (
    token: string,
    body: {
      project_name: string;
      position: string;
      name: string;
      date_of_joining: string;
      mobile_no: string;
      alternate_mobile_no?: string;
      email_id: string;
      organization?: string;
    }
  ) =>
    request<OrgStaffDetail>("/api/v1/staff-details", {
      method: "POST",
      token,
      body: JSON.stringify(body),
    }),

  updateStaffDetail: (
    token: string,
    id: number,
    body: {
      project_name: string;
      position: string;
      name: string;
      date_of_joining: string;
      mobile_no: string;
      alternate_mobile_no?: string;
      email_id: string;
      organization?: string;
    }
  ) =>
    request<OrgStaffDetail>(`/api/v1/staff-details/${id}`, {
      method: "PUT",
      token,
      body: JSON.stringify(body),
    }),

  /** GMC Experts: Excel template for GMC, NHIPMPL and Contractor staff. */
  downloadStaffTemplate: async (token: string) => {
    const res = await fetch(`${API_URL}/api/v1/staff-details/template`, { headers: { Authorization: `Bearer ${token}` } });
    if (!res.ok) throw new ApiError("Could not download the template", res.status);
    return res.blob();
  },

  /** GMC Experts: upload all staff (three sections) from one Excel file. */
  importStaff: (token: string, file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return request<{ added: number; updated: number; errors: string[]; error_count: number }>(
      "/api/v1/staff-details/import",
      { method: "POST", token, body: fd }
    );
  },

  deleteStaffDetail: (token: string, id: number) =>
    request<{ ok: boolean }>(`/api/v1/staff-details/${id}`, { method: "DELETE", token }),

  queryMeta: (token: string) =>
    request<{ module_areas: string[]; priorities: string[]; statuses: string[] }>(
      "/api/v1/queries/meta",
      { token }
    ),

  queries: (token: string, status?: string, moduleArea?: string, projectId?: number | null) => {
    const qs = new URLSearchParams();
    if (status) qs.set("status", status);
    if (moduleArea) qs.set("module_area", moduleArea);
    if (projectId) qs.set("project_id", String(projectId));
    const q = qs.toString();
    return request<PortalQueryTicket[]>(`/api/v1/queries${q ? `?${q}` : ""}`, { token });
  },

  getQuery: (token: string, id: number) =>
    request<PortalQueryTicket>(`/api/v1/queries/${id}`, { token }),

  raiseQuery: (token: string, form: FormData) =>
    request<PortalQueryTicket>("/api/v1/queries", {
      method: "POST",
      token,
      body: form,
    }),

  startQuery: (token: string, id: number, note?: string) =>
    request<PortalQueryTicket>(`/api/v1/queries/${id}/start`, {
      method: "POST",
      token,
      body: JSON.stringify({ status: "in_progress", note }),
    }),

  resolveQuery: (
    token: string,
    id: number,
    body: { resolution_note: string; status?: string }
  ) =>
    request<PortalQueryTicket>(`/api/v1/queries/${id}/resolve`, {
      method: "POST",
      token,
      body: JSON.stringify(body),
    }),

  reopenQuery: (token: string, id: number, body: { note: string }) =>
    request<PortalQueryTicket>(`/api/v1/queries/${id}/reopen`, {
      method: "POST",
      token,
      body: JSON.stringify(body),
    }),

  commentQuery: (token: string, id: number, body: { note: string }) =>
    request<PortalQueryTicket>(`/api/v1/queries/${id}/comments`, {
      method: "POST",
      token,
      body: JSON.stringify(body),
    }),

  rfis: (
    token: string,
    params?: { status?: string; project_id?: number; ae_name?: string; contractor?: string }
  ) => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set("status", params.status);
    if (params?.project_id) qs.set("project_id", String(params.project_id));
    if (params?.ae_name) qs.set("ae_name", params.ae_name);
    if (params?.contractor) qs.set("contractor", params.contractor);
    const q = qs.toString();
    return request<SiteRfi[]>(`/api/v1/rfis${q ? `?${q}` : ""}`, { token });
  },

  getRfi: (token: string, id: number) => request<SiteRfi>(`/api/v1/rfis/${id}`, { token }),

  raiseRfi: (token: string, form: FormData) =>
    request<SiteRfi>("/api/v1/rfis", {
      method: "POST",
      token,
      body: form,
    }),

  answerRfi: (token: string, id: number, body: { answer_text: string }) =>
    request<SiteRfi>(`/api/v1/rfis/${id}/answer`, {
      method: "POST",
      token,
      body: JSON.stringify(body),
    }),

  closeRfi: (token: string, id: number) =>
    request<SiteRfi>(`/api/v1/rfis/${id}/close`, { method: "POST", token }),

  nhitGet: <T>(token: string, path: string) => request<T>(`/api/v1/nhit${path}`, { token }),

  nhitPost: <T>(token: string, path: string, body?: unknown) =>
    request<T>(`/api/v1/nhit${path}`, {
      method: "POST",
      token,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    }),

  nhitPatch: <T>(token: string, path: string, body?: unknown) =>
    request<T>(`/api/v1/nhit${path}`, {
      method: "PATCH",
      token,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    }),

  nhitForm: <T>(token: string, path: string, form: FormData) =>
    request<T>(`/api/v1/nhit${path}`, { method: "POST", token, body: form }),

  nhitDelete: <T>(token: string, path: string) =>
    request<T>(`/api/v1/nhit${path}`, { method: "DELETE", token }),

  nhitPut: <T>(token: string, path: string, body?: unknown) =>
    request<T>(`/api/v1/nhit${path}`, {
      method: "PUT",
      token,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    }),

  /** POST a FormData body to an /api/v1/nhit path. */
  nhitPostForm: <T>(token: string, path: string, form: FormData) =>
    request<T>(`/api/v1/nhit${path}`, { method: "POST", token, body: form }),

  tollPerfImport: <T>(token: string, reportType: string, file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return request<T>(`/api/v1/nhit/toll-perf/${reportType}/import`, {
      method: "POST",
      token,
      body: fd,
    });
  },

  seedNhitDemo: (token: string) =>
    request<{ ok: boolean; message: string }>("/api/v1/nhit/seed-demo", { method: "POST", token }),
};

export { ApiError, API_URL };
