import { useState } from "react";
import { api, mediaUrl } from "../api";
import type { Invoice } from "../types";
import { formatLabel } from "./StatusBadge";

const ACTION_LABEL: Record<string, string> = {
  comment: "Comment",
  gmc_approved: "GMC approved & forwarded to NHIPMPL",
  gmc_not_approved: "GMC not approved",
  nhipmpl_approved: "NHIPMPL approved",
  nhipmpl_not_approved: "NHIPMPL not approved",
  nhipmpl_clarification: "NHIPMPL sought clarification",
};

/** Bill documents (contractor PDF + everything attached later) and the comment / review thread. */
export function InvoiceThread({
  invoice,
  token,
  canComment,
  onUpdated,
}: {
  invoice: Invoice;
  token: string | null;
  canComment: boolean;
  onUpdated: (inv: Invoice) => void;
}) {
  const [note, setNote] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [inputKey, setInputKey] = useState(0);

  const docs: { label: string; path: string }[] = [];
  if (invoice.invoice_pdf_path) docs.push({ label: "Invoice PDF (submitted bill)", path: invoice.invoice_pdf_path });
  if (invoice.final_bill_pdf_path) docs.push({ label: "Recommendation / final bill PDF", path: invoice.final_bill_pdf_path });
  if (invoice.correspondence_path) docs.push({ label: "Correspondence", path: invoice.correspondence_path });
  for (const a of invoice.activities || []) {
    for (const f of a.attachments || []) {
      docs.push({ label: `${f.name} — ${a.actor_role || "user"}`, path: f.path });
    }
  }
  const thread = [...(invoice.activities || [])].sort((a, b) => a.created_at.localeCompare(b.created_at));

  const post = async () => {
    if (!token || (!note.trim() && !files.length)) return;
    setBusy(true);
    setError(null);
    try {
      const updated = await api.commentInvoice(token, invoice.id, note.trim(), files);
      setNote("");
      setFiles([]);
      setInputKey((k) => k + 1);
      onUpdated(updated);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Could not post the comment");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="invoice-thread">
      <h3>Documents</h3>
      {docs.length ? (
        <ul className="invoice-docs">
          {docs.map((d, i) => (
            <li key={`${d.path}-${i}`}>
              <a href={mediaUrl(d.path)} target="_blank" rel="noreferrer">
                📄 {d.label}
              </a>
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted">No documents attached yet.</p>
      )}

      <h3>Comments &amp; actions</h3>
      <ul className="invoice-comments">
        {thread.map((a) => (
          <li key={a.id} className={`ic-${a.actor_role === "NHIPMPL" ? "gov" : a.actor_role === "Contractor" ? "con" : "gmc"}`}>
            <div className="ic-head">
              <strong>{a.actor_role || "User"}</strong>
              {a.actor_name ? <span> · {a.actor_name}</span> : null}
              <span className="muted"> · {new Date(a.created_at).toLocaleString()}</span>
            </div>
            <div className="ic-action">{ACTION_LABEL[a.action] || formatLabel(a.action)}</div>
            {a.note ? <div className="ic-note">{a.note}</div> : null}
            {(a.attachments || []).map((f, i) => (
              <a key={i} className="ic-file" href={mediaUrl(f.path)} target="_blank" rel="noreferrer">
                📎 {f.name}
              </a>
            ))}
          </li>
        ))}
        {!thread.length ? <li className="muted">No comments yet.</li> : null}
      </ul>

      {canComment ? (
        <div className="invoice-comment-form">
          {error ? <p className="error">{error}</p> : null}
          <textarea value={note} onChange={(e) => setNote(e.target.value)} placeholder="Write a comment…" rows={3} />
          <label className="ic-attach">
            Attach files (PDF, images …)
            <input key={inputKey} type="file" multiple onChange={(e) => setFiles(Array.from(e.target.files || []))} />
          </label>
          <button className="btn" type="button" disabled={busy || (!note.trim() && !files.length)} onClick={() => void post()}>
            {busy ? "Posting…" : "Post comment"}
          </button>
        </div>
      ) : null}
    </div>
  );
}

/** Attachment picker used in the GMC / NHIPMPL review dialogs. */
export function ReviewAttachments({ files, onChange }: { files: File[]; onChange: (f: File[]) => void }) {
  return (
    <label className="ic-attach" style={{ marginTop: "0.75rem" }}>
      Attachments (optional)
      <input type="file" multiple onChange={(e) => onChange(Array.from(e.target.files || []))} />
      {files.length ? <small className="muted">{files.map((f) => f.name).join(", ")}</small> : null}
    </label>
  );
}
