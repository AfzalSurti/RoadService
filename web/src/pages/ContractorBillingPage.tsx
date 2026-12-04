import { VendorRaBills } from "../components/VendorRaBills";
import { FormEvent, useEffect, useMemo, useState } from "react";
import { api, mediaUrl } from "../api";
import { useAuth } from "../auth";
import { formatLabel } from "../components/StatusBadge";
import { InvoiceThread, ReviewAttachments } from "../components/InvoiceThread";
import type { Invoice, Project, Vendor } from "../types";
import { usePackageScope } from "../lib/projectScope";

const PAYMENT_TYPES = [
  "Stage Payment Statement for Works",
  "IPC (Interim Payment Certificate)",
  "Other",
  "Mobilisation Advance",
  "Price Adjustment",
  "Final Bill",
];

const GMC_LABEL: Record<string, string> = {
  pending: "Awaiting GMC review",
  approved: "Approved by GMC · at NHIPMPL",
  not_approved: "Not approved by GMC",
};

function money(n: number | null | undefined) {
  if (n == null || Number.isNaN(n)) return "0.00";
  return Number(n).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function fmtDate(v?: string | null) {
  if (!v) return "—";
  const d = new Date(v);
  if (Number.isNaN(d.getTime())) return String(v);
  return d.toLocaleDateString("en-GB");
}

function gmTeamRecommendation(inv: Invoice) {
  const gmc = inv.gmc_review_status || "approved";
  if (gmc === "pending") return "—";
  const decision = gmc === "approved" ? "Approved" : "Not approved";
  return inv.gmc_remark ? `${decision} — ${inv.gmc_remark}` : decision;
}

function nhipmplRecommendation(inv: Invoice) {
  if (inv.authority_engineer) return inv.authority_engineer;
  if (inv.recommended_piu_amount != null) return `₹ ${money(inv.recommended_piu_amount)}`;
  if ((inv.gmc_review_status || "approved") === "approved") return "At NHIPMPL";
  return "—";
}

function netAmountReleased(inv: Invoice) {
  if (inv.net_amount_released != null) return money(inv.net_amount_released);
  if (inv.status === "approved") return money(inv.approved_amount);
  return "Yet to receive";
}

export function ContractorBillingPage() {
  const { token, fullName, role, isReadonly } = useAuth();
  // Contractors submit their own bills; GMC Experts can also enter a bill for a contractor.
  const canEdit = (role === "contractor" || role === "admin") && !isReadonly;
  const isGmc = role === "admin";
  const canReview = role === "admin" && !isReadonly;
  // NHIPMPL acts on bills the GMC MIS Expert has forwarded (approve / not approve / clarification).
  const canNhipmplReview = role === "government";
  const canComment = role === "government" || role === "contractor" || (role === "admin" && !isReadonly);

  const [allProjects, setProjects] = useState<Project[]>([]);
  const [allInvoices, setInvoices] = useState<Invoice[]>([]);
  // Sidebar package scope: only the chosen packages' rows are shown.
  const { inScope } = usePackageScope();
  const projects = useMemo(() => allProjects.filter((x) => inScope(x.id)), [allProjects, inScope]);
  // Contractor bills only (GMC's own consolidated bills are on GMC Billing).
  const invoices = useMemo(
    () => allInvoices.filter((x) => x.submitted_by_role === "contractor" && inScope(x.project_id)),
    [allInvoices, inScope]
  );
  const [vendors, setVendors] = useState<Vendor[]>([]);
  const [contractorName, setContractorName] = useState("");
  const [editingId, setEditingId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [pageSize, setPageSize] = useState(10);
  const [page, setPage] = useState(1);
  const [gmcFilter, setGmcFilter] = useState<"all" | "pending" | "approved" | "not_approved">("all");

  const [showCreate, setShowCreate] = useState(false);
  const [projectId, setProjectId] = useState("");
  const [invoiceNo, setInvoiceNo] = useState("");
  const [invoiceDate, setInvoiceDate] = useState(new Date().toISOString().slice(0, 10));
  const [paymentType, setPaymentType] = useState(PAYMENT_TYPES[0]);
  const [thisBill, setThisBill] = useState("");
  const [cumulative, setCumulative] = useState("");
  const [contractAmount, setContractAmount] = useState("");
  const [billFrom, setBillFrom] = useState("");
  const [billTo, setBillTo] = useState("");
  const [notes, setNotes] = useState("");
  const [pdf, setPdf] = useState<File | null>(null);

  const [reviewInv, setReviewInv] = useState<Invoice | null>(null);
  const [reviewRemark, setReviewRemark] = useState("");
  const [reviewFiles, setReviewFiles] = useState<File[]>([]);
  const [govInv, setGovInv] = useState<Invoice | null>(null);
  const [govRemark, setGovRemark] = useState("");
  const [govAmount, setGovAmount] = useState("");
  const [govFiles, setGovFiles] = useState<File[]>([]);
  const [selected, setSelected] = useState<Invoice | null>(null);
  const [viewMode, setViewMode] = useState<"submission" | "activity">("submission");

  const load = async () => {
    if (!token) return;
    try {
      const [inv, proj] = await Promise.all([api.invoices(token), api.projects(token)]);
      if (role === "admin") api.vendors(token).then(setVendors).catch(() => setVendors([]));
      setInvoices(inv);
      setProjects(proj);
      if (!projectId && proj[0]) setProjectId(String(proj[0].id));
      setSelected((cur) => (cur ? inv.find((i) => i.id === cur.id) || null : null));
      setError(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to load");
    }
  };

  useEffect(() => {
    const el = document.getElementById("page-title");
    if (el) el.textContent = "Contractor Billing";
    void load();
  }, [token]);

  const projectName = (id: number | null) =>
    id == null ? "All packages (consolidated)" : projects.find((p) => p.id === id)?.name || `#${id}`;

  const counts = useMemo(
    () => ({
      pending: invoices.filter((i) => (i.gmc_review_status || "approved") === "pending").length,
      approved: invoices.filter((i) => (i.gmc_review_status || "approved") === "approved").length,
      not_approved: invoices.filter((i) => (i.gmc_review_status || "approved") === "not_approved").length,
    }),
    [invoices]
  );

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return invoices.filter((inv) => {
      const gmc = inv.gmc_review_status || "approved";
      if (gmcFilter !== "all" && gmc !== gmcFilter) return false;
      if (!q) return true;
      return [inv.transaction_id, inv.invoice_no, inv.contractor_name, inv.payment_type, inv.status_detail]
        .filter(Boolean)
        .some((v) => String(v).toLowerCase().includes(q));
    });
  }, [invoices, search, gmcFilter]);

  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const pageRows = filtered.slice((page - 1) * pageSize, page * pageSize);
  useEffect(() => setPage(1), [search, pageSize, gmcFilter]);

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!token || !canEdit) return;
    if (!projectId || !invoiceNo.trim() || !thisBill) {
      setError("Project, invoice no and Invoice Absolute Amount are required");
      return;
    }
    if (isGmc && !contractorName.trim()) {
      setError("Choose the contractor / vendor this bill belongs to");
      return;
    }
    const contractN = Number(contractAmount);
    const cumulativeN = Number(cumulative || thisBill);
    if (contractAmount && Number.isFinite(contractN) && Number.isFinite(cumulativeN) && cumulativeN > contractN) {
      window.alert("Cumulative Payment cannot be greater than Contract Amount.");
      setError("Cumulative Payment cannot exceed Contract Amount");
      return;
    }
    setBusy(true);
    setError(null);
    setMsg(null);
    try {
      const fd = new FormData();
      fd.append("project_id", projectId);
      fd.append("invoice_no", invoiceNo.trim());
      fd.append("invoice_date", invoiceDate);
      fd.append("payment_type", paymentType);
      fd.append("this_bill_amount", thisBill);
      fd.append("cumulative_amount", cumulative || thisBill);
      if (contractAmount) fd.append("contract_amount_cr", contractAmount);
      if (billFrom) fd.append("bill_from", billFrom);
      if (billTo) fd.append("bill_to", billTo);
      if (notes.trim()) fd.append("notes", notes.trim());
      if (pdf) fd.append("bill_pdf", pdf);
      if (isGmc) fd.append("contractor_name", contractorName.trim());
      if (editingId) {
        const saved = await api.updateInvoice(token, editingId, fd);
        setMsg(`Invoice ${saved.transaction_id} updated.`);
      } else {
        const created = await api.createInvoiceClaim(token, fd);
        setMsg(
          isGmc
            ? `Invoice ${created.transaction_id} recorded for ${contractorName}.`
            : `Invoice ${created.transaction_id} submitted — awaiting GMC MIS Expert review.`
        );
      }
      setShowCreate(false);
      setEditingId(null);
      setContractorName("");
      setInvoiceNo("");
      setThisBill("");
      setCumulative("");
      setContractAmount("");
      setNotes("");
      setPdf(null);
      await load();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Save failed");
    } finally {
      setBusy(false);
    }
  };

  const submitReview = async (status: "approved" | "not_approved") => {
    if (!token || !canReview || !reviewInv) return;
    setBusy(true);
    setError(null);
    setMsg(null);
    try {
      await api.gmcReviewInvoice(token, reviewInv.id, status, reviewRemark.trim(), reviewFiles);
      setMsg(
        status === "approved"
          ? `Invoice ${reviewInv.transaction_id} approved and forwarded to NHIPMPL.`
          : `Invoice ${reviewInv.transaction_id} marked not approved.`
      );
      setReviewInv(null);
      setReviewRemark("");
      setReviewFiles([]);
      await load();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Review failed");
    } finally {
      setBusy(false);
    }
  };

  const submitGovReview = async (status: "approved" | "not_approved" | "clarification") => {
    if (!token || !canNhipmplReview || !govInv) return;
    if (status !== "approved" && !govRemark.trim()) {
      setError("Write a remark for the contractor and GMC.");
      return;
    }
    setBusy(true);
    setError(null);
    setMsg(null);
    try {
      const amt = govAmount.trim() ? Number(govAmount) : undefined;
      await api.nhipmplReviewInvoice(token, govInv.id, status, govRemark.trim(), govFiles, amt);
      setMsg(
        `Invoice ${govInv.transaction_id}: ${
          status === "approved" ? "approved by NHIPMPL" : status === "clarification" ? "clarification sought" : "not approved"
        }.`
      );
      setGovInv(null);
      setGovRemark("");
      setGovAmount("");
      setGovFiles([]);
      await load();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Review failed");
    } finally {
      setBusy(false);
    }
  };

  const exportExcel = () => {
    const headers = [
      "Transaction ID",
      "Contractor",
      "Project",
      "Payment Type",
      "Invoice No",
      "Invoice Date",
      "Invoice Amount (INR)",
      "Cumulative (INR)",
      "GMC Review",
      "GMC Remark",
    ];
    const lines = filtered.map((inv) =>
      [
        inv.transaction_id,
        inv.contractor_name || "",
        projectName(inv.project_id),
        inv.payment_type,
        inv.invoice_no,
        inv.invoice_date,
        inv.this_bill_amount ?? inv.amount,
        inv.cumulative_amount ?? "",
        GMC_LABEL[inv.gmc_review_status || "approved"] || inv.gmc_review_status,
        inv.gmc_remark || "",
      ]
        .map((v) => `"${String(v).replace(/"/g, '""')}"`)
        .join(",")
    );
    const blob = new Blob([[headers.join(","), ...lines].join("\n")], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "contractor_billing.csv";
    a.click();
    URL.revokeObjectURL(url);
  };

  const exportPdf = () => {
    const w = window.open("", "_blank");
    if (!w) return;
    const rows = filtered
      .map(
        (inv) => `<tr>
          <td>${inv.transaction_id}</td><td>${inv.contractor_name || "—"}</td>
          <td>${inv.invoice_no}</td><td>${money(inv.this_bill_amount ?? inv.amount)}</td>
          <td>${GMC_LABEL[inv.gmc_review_status || "approved"] || ""}</td>
          <td>${inv.gmc_remark || "—"}</td></tr>`
      )
      .join("");
    w.document.write(`<!doctype html><html><head><title>Contractor Billing</title>
      <style>body{font-family:Arial;padding:16px}table{border-collapse:collapse;width:100%}
      th,td{border:1px solid #ccc;padding:6px;font-size:12px}th{background:#eee}</style></head>
      <body><h2>Contractor Billing</h2>
      <table><thead><tr><th>Txn</th><th>Contractor</th><th>Invoice</th><th>Amount</th><th>GMC Review</th><th>Remark</th></tr></thead>
      <tbody>${rows || "<tr><td colspan=6>No rows</td></tr>"}</tbody></table>
      <script>window.print()</script></body></html>`);
    w.document.close();
  };

  return (
    <>
      {error ? <div className="error">{error}</div> : null}
      {msg ? <div className="ok">{msg}</div> : null}
      <VendorRaBills />

      <div className="billing-toolbar">
        <div>
          <div className="muted">Home / Finance / Contractor Billing</div>
          <h2 style={{ margin: "0.2rem 0 0" }}>Contractor Billing</h2>
          <p className="muted" style={{ margin: "0.35rem 0 0", maxWidth: 720 }}>
            Contractor submits the invoice → GMC MIS Expert approves it and records a remark → the
            approved invoice is forwarded to the NHIPMPL portal.
          </p>
        </div>
        <div className="btn-row">
          {canEdit ? (
            <button
              className="btn"
              type="button"
              onClick={() => {
                setEditingId(null);
                setContractorName("");
                setShowCreate(true);
              }}
            >
              New
            </button>
          ) : null}
          <button className="btn secondary" type="button" onClick={() => setGmcFilter("all")}>
            FILTER
          </button>
        </div>
      </div>

      <section className="billing-status-grid">
        <button
          type="button"
          className={`billing-status-card pending${gmcFilter === "pending" ? " active" : ""}`}
          onClick={() => setGmcFilter(gmcFilter === "pending" ? "all" : "pending")}
        >
          <span>PENDING GMC REVIEW</span>
          <strong>{counts.pending}</strong>
        </button>
        <button
          type="button"
          className={`billing-status-card approve${gmcFilter === "approved" ? " active" : ""}`}
          onClick={() => setGmcFilter(gmcFilter === "approved" ? "all" : "approved")}
        >
          <span>APPROVED · AT NHIPMPL</span>
          <strong>{counts.approved}</strong>
        </button>
        <button
          type="button"
          className={`billing-status-card reject${gmcFilter === "not_approved" ? " active" : ""}`}
          onClick={() => setGmcFilter(gmcFilter === "not_approved" ? "all" : "not_approved")}
        >
          <span>NOT APPROVED</span>
          <strong>{counts.not_approved}</strong>
        </button>
        <button
          type="button"
          className={`billing-status-card clarify${gmcFilter === "all" ? " active" : ""}`}
          onClick={() => setGmcFilter("all")}
        >
          <span>TOTAL</span>
          <strong>{invoices.length}</strong>
        </button>
      </section>

      <section className="panel">
        <div className="billing-table-tools">
          <div className="btn-row">
            <button className="btn ghost" type="button" onClick={exportPdf}>
              PDF
            </button>
            <button className="btn ghost" type="button" onClick={exportExcel}>
              Excel
            </button>
            <label className="muted">
              Show{" "}
              <select value={pageSize} onChange={(e) => setPageSize(Number(e.target.value))}>
                {[10, 25, 50].map((n) => (
                  <option key={n} value={n}>
                    {n}
                  </option>
                ))}
              </select>{" "}
              entries
            </label>
          </div>
          <label>
            Search{" "}
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Txn / invoice no / contractor…"
            />
          </label>
        </div>

        <div className="table-scroll billing-wide-table">
          <table className="data">
            <thead>
              <tr>
                <th>Action</th>
                <th>View</th>
                <th>Current Status of Invoice</th>
                <th>Transaction ID</th>
                <th>Contractor</th>
                <th>Project / Package</th>
                <th>UPC</th>
                <th>PIU</th>
                <th>Payment Type</th>
                <th>Invoice No.</th>
                <th>Invoice Date</th>
                <th>Invoice Amount (INR)</th>
                <th>Invoice Submission Date</th>
                <th>Bill Duration From</th>
                <th>Bill Duration To</th>
                <th>Recommendation by GM team</th>
                <th>Recommendation by NHIPMPL</th>
                <th>Net Amount Released (INR)</th>
                <th>Invoice PDF</th>
              </tr>
            </thead>
            <tbody>
              {pageRows.map((inv) => {
                const gmc = inv.gmc_review_status || "approved";
                return (
                  <tr key={inv.id} className={selected?.id === inv.id ? "selected-row" : undefined}>
                    <td>
                      {canReview && gmc === "pending" ? (
                        <button
                          type="button"
                          className="btn"
                          onClick={() => {
                            setReviewInv(inv);
                            setReviewRemark(inv.gmc_remark || "");
                            setReviewFiles([]);
                          }}
                        >
                          Review
                        </button>
                      ) : canNhipmplReview && gmc === "approved" && !["approved", "rejected", "withdrawn"].includes(inv.status) ? (
                        <button
                          type="button"
                          className="btn"
                          onClick={() => {
                            setGovInv(inv);
                            setGovRemark("");
                            setGovAmount("");
                            setGovFiles([]);
                          }}
                        >
                          Review
                        </button>
                      ) : (
                        <span className="muted">{gmc === "pending" ? "Pending" : "Done"}</span>
                      )}
                    </td>
                    <td>
                      <button
                        type="button"
                        className="btn ghost"
                        onClick={() => {
                          setSelected(inv);
                          setViewMode("submission");
                        }}
                      >
                        View ▾
                      </button>
                      {canEdit && (isGmc || inv.status === "submitted" || inv.status === "clarification") ? (
                        <div className="btn-row" style={{ marginTop: "0.35rem", flexWrap: "nowrap" }}>
                          <button
                            type="button"
                            className="btn ghost"
                            onClick={() => {
                              setEditingId(inv.id);
                              setProjectId(inv.project_id != null ? String(inv.project_id) : "");
                              setInvoiceNo(inv.invoice_no || "");
                              setInvoiceDate(String(inv.invoice_date || "").slice(0, 10));
                              setPaymentType(inv.payment_type || PAYMENT_TYPES[0]);
                              setThisBill(String(inv.this_bill_amount ?? inv.amount ?? ""));
                              setCumulative(String(inv.cumulative_amount ?? ""));
                              setContractAmount(inv.contract_amount_cr != null ? String(inv.contract_amount_cr) : "");
                              setBillFrom(String(inv.bill_from || "").slice(0, 10));
                              setBillTo(String(inv.bill_to || "").slice(0, 10));
                              setNotes(inv.notes || "");
                              setPdf(null);
                              setContractorName(inv.contractor_name || "");
                              setShowCreate(true);
                            }}
                          >
                            Edit
                          </button>
                          <button
                            type="button"
                            className="btn danger"
                            disabled={busy}
                            onClick={async () => {
                              if (!token || !window.confirm(`Delete bill ${inv.transaction_id} (${inv.contractor_name || ""})? This cannot be undone.`))
                                return;
                              setBusy(true);
                              try {
                                await api.deleteInvoice(token, inv.id);
                                setMsg(`Bill ${inv.transaction_id} deleted.`);
                                await load();
                              } catch (err: unknown) {
                                setError(err instanceof Error ? err.message : "Delete failed");
                              } finally {
                                setBusy(false);
                              }
                            }}
                          >
                            Delete
                          </button>
                        </div>
                      ) : null}
                    </td>
                    <td>
                      <span className={`badge gmc-${gmc}`}>
                        {inv.status_detail || GMC_LABEL[gmc] || gmc}
                      </span>
                    </td>
                    <td>{inv.transaction_id}</td>
                    <td>{inv.contractor_name || "—"}</td>
                    <td>{projectName(inv.project_id)}</td>
                    <td>{inv.upc || "—"}</td>
                    <td>{inv.piu || "—"}</td>
                    <td>{inv.payment_type}</td>
                    <td>{inv.invoice_no}</td>
                    <td>{fmtDate(inv.invoice_date)}</td>
                    <td>{money(inv.this_bill_amount ?? inv.amount)}</td>
                    <td>{fmtDate(inv.created_at)}</td>
                    <td>{fmtDate(inv.bill_from)}</td>
                    <td>{fmtDate(inv.bill_to)}</td>
                    <td>{gmTeamRecommendation(inv)}</td>
                    <td>{nhipmplRecommendation(inv)}</td>
                    <td>{netAmountReleased(inv)}</td>
                    <td>
                      {inv.invoice_pdf_path ? (
                        <a href={mediaUrl(inv.invoice_pdf_path)} target="_blank" rel="noreferrer">
                          Open
                        </a>
                      ) : (
                        "—"
                      )}
                    </td>
                  </tr>
                );
              })}
              {!pageRows.length ? (
                <tr>
                  <td colSpan={19}>No invoices yet.</td>
                </tr>
              ) : null}
            </tbody>
          </table>
        </div>

        <div className="billing-table-foot">
          <span className="muted">
            Showing {filtered.length ? (page - 1) * pageSize + 1 : 0} to{" "}
            {Math.min(page * pageSize, filtered.length)} of {filtered.length} entries
          </span>
          <div className="btn-row">
            <button className="btn ghost" type="button" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>
              Previous
            </button>
            <span className="badge">{page}</span>
            <button
              className="btn ghost"
              type="button"
              disabled={page >= totalPages}
              onClick={() => setPage((p) => p + 1)}
            >
              Next
            </button>
          </div>
        </div>
      </section>

      {selected ? (
        <section className="panel">
          <div className="panel-head-row">
            <h2>
              {selected.transaction_id} · {selected.invoice_no}
            </h2>
            <div className="btn-row">
              <button
                type="button"
                className={viewMode === "submission" ? "btn" : "btn ghost"}
                onClick={() => setViewMode("submission")}
              >
                Submission
              </button>
              <button
                type="button"
                className={viewMode === "activity" ? "btn" : "btn ghost"}
                onClick={() => setViewMode("activity")}
              >
                Activity Log
              </button>
              <button type="button" className="linkish" onClick={() => setSelected(null)}>
                Close
              </button>
            </div>
          </div>
          {viewMode === "submission" ? (
            <div className="detail-grid">
              <div>
                <strong>Contractor</strong>
                <div>{selected.contractor_name || "—"}</div>
              </div>
              <div>
                <strong>Project / Package</strong>
                <div>{projectName(selected.project_id)}</div>
              </div>
              <div>
                <strong>Payment Type</strong>
                <div>{selected.payment_type}</div>
              </div>
              <div>
                <strong>Invoice Amount</strong>
                <div>₹ {money(selected.this_bill_amount ?? selected.amount)}</div>
              </div>
              <div>
                <strong>Cumulative</strong>
                <div>₹ {money(selected.cumulative_amount)}</div>
              </div>
              <div>
                <strong>Bill Duration</strong>
                <div>
                  {fmtDate(selected.bill_from)} — {fmtDate(selected.bill_to)}
                </div>
              </div>
              <div>
                <strong>Current Status</strong>
                <div>{selected.status_detail || formatLabel(selected.status)}</div>
              </div>
              <div>
                <strong>Recommendation by GM team</strong>
                <div>{gmTeamRecommendation(selected)}</div>
              </div>
              <div>
                <strong>Recommendation by NHIPMPL</strong>
                <div>{nhipmplRecommendation(selected)}</div>
              </div>
              <div>
                <strong>Invoice PDF</strong>
                <div>
                  {selected.invoice_pdf_path ? (
                    <a href={mediaUrl(selected.invoice_pdf_path)} target="_blank" rel="noreferrer">
                      Open PDF
                    </a>
                  ) : (
                    "—"
                  )}
                </div>
              </div>
            </div>
          ) : (
            <ul className="activity-list" style={{ marginTop: "1rem" }}>
              {(selected.activities || []).map((a) => (
                <li key={a.id}>
                  <strong>{formatLabel(a.action)}</strong>
                  {a.note ? ` — ${a.note}` : ""}
                  <span className="muted"> · {new Date(a.created_at).toLocaleString()}</span>
                </li>
              ))}
              {!selected.activities?.length ? <li className="muted">No activity yet.</li> : null}
            </ul>
          )}
          <InvoiceThread
            invoice={selected}
            token={token}
            canComment={canComment}
            onUpdated={(inv) => {
              setSelected(inv);
              void load();
            }}
          />
        </section>
      ) : null}

      {showCreate && canEdit ? (
        <div className="modal-backdrop" onClick={() => setShowCreate(false)}>
          <form className="modal-card" onClick={(e) => e.stopPropagation()} onSubmit={onSubmit} style={{ maxWidth: 920 }}>
            <div className="panel-head-row">
              <h2>{editingId ? "Contractor Billing — Edit bill" : "Contractor Billing — New claim"}</h2>
              <button type="button" className="btn ghost" onClick={() => setShowCreate(false)}>
                Back to Grid
              </button>
            </div>
            <p className="muted">
              Note: Whenever documents are not required to upload please use common template mentioning that
              &quot;Not Applicable&quot;.
            </p>
            <div className="soi-header">
              <div>
                <strong>Invoice claim</strong>
                <div className="muted">{isGmc ? contractorName || "Choose the contractor below" : fullName}</div>
              </div>
            </div>
            <div className="form-grid">
              {isGmc ? (
                <label>
                  Contractor / vendor *
                  <select value={contractorName} onChange={(e) => setContractorName(e.target.value)} required>
                    <option value="">Select…</option>
                    {[...new Set(vendors.filter((v) => !projectId || String(v.project_id) === projectId).map((v) => v.name))]
                      .sort((a, b) => a.localeCompare(b))
                      .map((n) => (
                        <option key={n} value={n}>
                          {n}
                        </option>
                      ))}
                    {contractorName && !vendors.some((v) => v.name === contractorName) ? (
                      <option value={contractorName}>{contractorName}</option>
                    ) : null}
                  </select>
                </label>
              ) : null}
              <label>
                Project / Package
                <select value={projectId} onChange={(e) => setProjectId(e.target.value)} required>
                  <option value="">Select…</option>
                  {projects.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Contract Amount (Rs. in Cr.)
                <input
                  type="number"
                  min="0"
                  step="0.01"
                  value={contractAmount}
                  onChange={(e) => setContractAmount(e.target.value)}
                  required
                />
              </label>
              <label>
                Cumulative Payment Received Till Date (Rs. in Cr.)
                <input
                  type="number"
                  min="0"
                  step="0.01"
                  value={cumulative}
                  onChange={(e) => {
                    const next = e.target.value;
                    const cN = Number(contractAmount);
                    const uN = Number(next);
                    if (contractAmount && next && Number.isFinite(cN) && Number.isFinite(uN) && uN > cN) {
                      window.alert("Cumulative Payment cannot be greater than Contract Amount.");
                      return;
                    }
                    setCumulative(next);
                  }}
                />
              </label>
            </div>
            <h3>Details of payment being claimed now</h3>
            <div className="form-grid">
              <label>
                Invoice Duration From
                <input type="date" value={billFrom} onChange={(e) => setBillFrom(e.target.value)} />
              </label>
              <label>
                Invoice Duration To
                <input type="date" value={billTo} onChange={(e) => setBillTo(e.target.value)} />
              </label>
              <label>
                Payment Type
                <select value={paymentType} onChange={(e) => setPaymentType(e.target.value)}>
                  {PAYMENT_TYPES.map((t) => (
                    <option key={t} value={t}>
                      {t}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Invoice No.
                <input value={invoiceNo} onChange={(e) => setInvoiceNo(e.target.value)} required />
              </label>
              <label>
                Invoice Date
                <input
                  type="date"
                  value={invoiceDate}
                  onChange={(e) => setInvoiceDate(e.target.value)}
                  required
                />
              </label>
              <label>
                Invoice Absolute Amount [Rs.]
                <input
                  type="number"
                  min="0"
                  step="0.01"
                  value={thisBill}
                  onChange={(e) => setThisBill(e.target.value)}
                  required
                />
              </label>
              <label className="span-2">
                Upload Invoice
                <input
                  type="file"
                  accept="application/pdf,.pdf"
                  onChange={(e) => setPdf(e.target.files?.[0] || null)}
                />
                <small className="muted">{pdf ? pdf.name : "No file chosen"}</small>
              </label>
              <label className="span-2">
                Notes
                <textarea value={notes} onChange={(e) => setNotes(e.target.value)} />
              </label>
            </div>
            <div className="btn-row">
              <button className="btn" type="submit" disabled={busy}>
                {busy ? "Submitting…" : "Submit"}
              </button>
            </div>
          </form>
        </div>
      ) : null}

      {reviewInv && canReview ? (
        <div className="modal-backdrop" onClick={() => setReviewInv(null)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()} style={{ maxWidth: 640 }}>
            <div className="panel-head-row">
              <h2>GMC review — {reviewInv.transaction_id}</h2>
              <button type="button" className="btn ghost" onClick={() => setReviewInv(null)}>
                Back
              </button>
            </div>
            <div className="detail-grid">
              <div>
                <strong>Contractor</strong>
                <div>{reviewInv.contractor_name || "—"}</div>
              </div>
              <div>
                <strong>Project</strong>
                <div>{projectName(reviewInv.project_id)}</div>
              </div>
              <div>
                <strong>Invoice No.</strong>
                <div>{reviewInv.invoice_no}</div>
              </div>
              <div>
                <strong>Invoice Amount</strong>
                <div>₹ {money(reviewInv.this_bill_amount ?? reviewInv.amount)}</div>
              </div>
              <div>
                <strong>Payment Type</strong>
                <div>{reviewInv.payment_type}</div>
              </div>
              <div>
                <strong>Invoice PDF</strong>
                <div>
                  {reviewInv.invoice_pdf_path ? (
                    <a href={mediaUrl(reviewInv.invoice_pdf_path)} target="_blank" rel="noreferrer">
                      Open PDF
                    </a>
                  ) : (
                    "—"
                  )}
                </div>
              </div>
            </div>
            <label className="span-2" style={{ display: "block", marginTop: "1rem" }}>
              Remark
              <textarea
                value={reviewRemark}
                onChange={(e) => setReviewRemark(e.target.value)}
                placeholder="GMC MIS Expert remark (shown to contractor and NHIPMPL)"
                style={{ minHeight: 120, width: "100%" }}
              />
            </label>
            <ReviewAttachments files={reviewFiles} onChange={setReviewFiles} />
            <div className="btn-row" style={{ marginTop: "1rem" }}>
              <button className="btn" type="button" disabled={busy} onClick={() => void submitReview("approved")}>
                {busy ? "Saving…" : "Approve & forward to NHIPMPL"}
              </button>
              <button
                className="btn danger"
                type="button"
                disabled={busy}
                onClick={() => void submitReview("not_approved")}
              >
                Not approve
              </button>
            </div>
          </div>
        </div>
      ) : null}
      {govInv && canNhipmplReview ? (
        <div className="modal-backdrop" onClick={() => setGovInv(null)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()} style={{ maxWidth: 680 }}>
            <div className="panel-head-row">
              <h2>NHIPMPL review — {govInv.transaction_id}</h2>
              <button type="button" className="btn ghost" onClick={() => setGovInv(null)}>
                Back
              </button>
            </div>
            <div className="detail-grid">
              <div>
                <strong>Contractor</strong>
                <div>{govInv.contractor_name || "—"}</div>
              </div>
              <div>
                <strong>Project</strong>
                <div>{projectName(govInv.project_id)}</div>
              </div>
              <div>
                <strong>Invoice No.</strong>
                <div>{govInv.invoice_no}</div>
              </div>
              <div>
                <strong>Invoice Amount</strong>
                <div>₹ {money(govInv.this_bill_amount ?? govInv.amount)}</div>
              </div>
              <div>
                <strong>GMC remark</strong>
                <div>{govInv.gmc_remark || "—"}</div>
              </div>
              <div>
                <strong>Invoice PDF</strong>
                <div>
                  {govInv.invoice_pdf_path ? (
                    <a href={mediaUrl(govInv.invoice_pdf_path)} target="_blank" rel="noreferrer">
                      Open PDF
                    </a>
                  ) : (
                    "—"
                  )}
                </div>
              </div>
            </div>
            {(govInv.activities || []).some((a) => a.attachments?.length) ? (
              <div style={{ marginTop: "0.75rem" }}>
                <strong>Attachments from GMC / contractor</strong>
                <ul className="invoice-docs">
                  {(govInv.activities || []).flatMap((a) =>
                    (a.attachments || []).map((f, i) => (
                      <li key={`${a.id}-${i}`}>
                        <a href={mediaUrl(f.path)} target="_blank" rel="noreferrer">
                          📎 {f.name} — {a.actor_role}
                        </a>
                      </li>
                    ))
                  )}
                </ul>
              </div>
            ) : null}
            <label style={{ display: "block", marginTop: "1rem" }}>
              Recommended amount by NHIPMPL (₹, optional)
              <input type="number" step="0.01" min="0" value={govAmount} onChange={(e) => setGovAmount(e.target.value)} />
            </label>
            <label style={{ display: "block", marginTop: "0.75rem" }}>
              Remark
              <textarea
                value={govRemark}
                onChange={(e) => setGovRemark(e.target.value)}
                placeholder="NHIPMPL remark (shown to contractor and GMC)"
                style={{ minHeight: 110, width: "100%" }}
              />
            </label>
            <ReviewAttachments files={govFiles} onChange={setGovFiles} />
            <div className="btn-row" style={{ marginTop: "1rem" }}>
              <button className="btn" type="button" disabled={busy} onClick={() => void submitGovReview("approved")}>
                {busy ? "Saving…" : "Approve"}
              </button>
              <button className="btn ghost" type="button" disabled={busy} onClick={() => void submitGovReview("clarification")}>
                Seek clarification
              </button>
              <button className="btn danger" type="button" disabled={busy} onClick={() => void submitGovReview("not_approved")}>
                Not approve
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </>
  );
}
