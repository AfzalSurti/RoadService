import { FormEvent, useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { useRefreshOnFocus } from "../lib/useRefreshOnFocus";
import { PdfDownloadButton } from "./PdfDownloadButton";
import { formatLabel } from "./StatusBadge";

type Rep = { id: number; full_name: string; is_active: boolean };
type AttendanceRow = {
  id: number;
  work_date: string;
  status: string;
  in_time?: string | null;
  out_time?: string | null;
  working_hours?: number | null;
  latitude?: number | null;
  longitude?: number | null;
  out_latitude?: number | null;
  out_longitude?: number | null;
  biometric_verified: boolean;
  notes?: string | null;
  personnel_name?: string | null;
  personnel_code?: string | null;
};
type Form = {
  id: number | null;
  user_id: string;
  work_date: string;
  status: string;
  in_time: string;
  out_time: string;
  in_gps: string;
  out_gps: string;
  notes: string;
};

const STATUSES = ["present", "absent", "half_day", "leave", "holiday", "on_tour"];

function isoDay(d: Date) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}
const today = () => isoDay(new Date());
const monthStart = () => `${today().slice(0, 7)}-01`;
const showDate = (iso: string) => iso.split("-").reverse().join("-");

const gpsText = (lat?: number | null, lng?: number | null) => (lat != null && lng != null ? `${lat}, ${lng}` : "");

/** "23.0225, 72.5714" (as copied from Google Maps) to numbers; blank clears the location. */
function parseGps(value: string, label: string): [number | null, number | null] {
  const v = value.trim().replace(/^\(|\)$/g, "");
  if (!v) return [null, null];
  const m = v.match(/^(-?\d+(?:\.\d+)?)\s*[,\s]\s*(-?\d+(?:\.\d+)?)$/);
  const lat = Number(m?.[1]);
  const lng = Number(m?.[2]);
  if (!m || Math.abs(lat) > 90 || Math.abs(lng) > 180) {
    throw new Error(`${label}: enter latitude, longitude. Example: 23.0225, 72.5714`);
  }
  return [lat, lng];
}

function GpsLink({ lat, lng }: { lat?: number | null; lng?: number | null }) {
  const text = gpsText(lat, lng);
  if (!text) return <>—</>;
  return (
    <a href={`https://www.google.com/maps?q=${lat},${lng}`} target="_blank" rel="noreferrer">
      {text}
    </a>
  );
}

/** Notes without the technical punch markers and earlier edit stamps. */
function noteText(notes?: string | null, keepStamp = true) {
  return (notes || "")
    .split(" | ")
    .filter((p) => p && !/^(selfie|tz|punch)=/.test(p) && (keepStamp || !p.startsWith("Edited by GMC MIS Expert")))
    .join(" | ");
}

/**
 * GMC representative attendance. The GMC MIS Expert adds and edits, NHIPMPL views,
 * and both download the Excel. `compact` shows only today, for the dashboard.
 */
export function GmcAttendance({ compact = false }: { compact?: boolean }) {
  const { token, role, isReadonly } = useAuth();
  const canEdit = role === "admin" && !isReadonly && !compact;
  const [reps, setReps] = useState<Rep[]>([]);
  const [rows, setRows] = useState<AttendanceRow[]>([]);
  const [from, setFrom] = useState(compact ? today : monthStart);
  const [to, setTo] = useState(today);
  const [rep, setRep] = useState("");
  const [form, setForm] = useState<Form | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  const qs = new URLSearchParams({ gmc_only: "true" });
  if (from) qs.set("date_from", from);
  if (to) qs.set("date_to", to);
  if (rep) qs.set("user_id", rep);
  const query = qs.toString();

  const load = useCallback(async () => {
    if (!token) return;
    try {
      const [people, list] = await Promise.all([
        api.nhitGet<Rep[]>(token, "/attendance/gmc-representatives"),
        api.nhitGet<AttendanceRow[]>(token, `/attendance?${query}`),
      ]);
      setReps(people);
      setRows(list);
      setError(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Could not load attendance");
    }
  }, [token, query]);

  useEffect(() => {
    void load();
  }, [load]);
  useRefreshOnFocus(load);

  const openForm = (row?: AttendanceRow) => {
    setFormError(null);
    setForm({
      id: row?.id ?? null,
      user_id: row ? "" : rep,
      work_date: row?.work_date ?? today(),
      status: row?.status ?? "present",
      in_time: row?.in_time ?? "",
      out_time: row?.out_time ?? "",
      in_gps: gpsText(row?.latitude, row?.longitude),
      out_gps: gpsText(row?.out_latitude, row?.out_longitude),
      notes: noteText(row?.notes, false),
    });
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!token || !form || busy) return;
    setBusy(true);
    setFormError(null);
    const { id, user_id, in_gps, out_gps, ...rest } = form;
    try {
      const [latitude, longitude] = parseGps(in_gps, "In GPS location");
      const [out_latitude, out_longitude] = parseGps(out_gps, "Out GPS location");
      const body = { ...rest, latitude, longitude, out_latitude, out_longitude };
      if (id != null) await api.nhitPut(token, `/attendance/${id}`, body);
      else await api.nhitPost(token, "/attendance/gmc", { ...body, user_id: Number(user_id) });
      setForm(null);
      await load();
    } catch (err: unknown) {
      setFormError(err instanceof Error ? err.message : "Could not save attendance");
    } finally {
      setBusy(false);
    }
  };

  const editing = rows.find((r) => r.id === form?.id);
  const marked = new Set(rows.map((r) => r.personnel_code));
  const unmarked = compact ? reps.filter((r) => r.is_active && !marked.has(`USER-${r.id}`)) : [];
  const columns = canEdit ? 10 : 9;

  return (
    <section className="panel" id="gmc-attendance">
      <div className="panel-head-row">
        <h2>GMC representative attendance{compact ? " today" : ""}</h2>
        <div className="btn-row">
          {canEdit ? (
            <button className="btn" type="button" onClick={() => openForm()}>
              Add attendance
            </button>
          ) : null}
          {compact ? (
            <Link className="btn ghost" to="/attendance">
              Open full register
            </Link>
          ) : null}
          <PdfDownloadButton
            path={`/api/v1/nhit/attendance/export.xlsx?${query}`}
            filename={`GMC_attendance_${from || "start"}_to_${to || today()}.xlsx`}
            label="Download Excel"
          />
        </div>
      </div>
      {error ? <div className="error">{error}</div> : null}

      {!compact ? (
        <div className="form-grid">
          <label>
            From
            <input type="date" value={from} max={to || undefined} onChange={(e) => setFrom(e.target.value)} />
          </label>
          <label>
            To
            <input type="date" value={to} min={from || undefined} onChange={(e) => setTo(e.target.value)} />
          </label>
          <label>
            GMC representative
            <select value={rep} onChange={(e) => setRep(e.target.value)}>
              <option value="">All</option>
              {reps.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.full_name}
                </option>
              ))}
            </select>
          </label>
        </div>
      ) : null}

      <div className="table-scroll">
        <table className="data" data-nofilter>
          <thead>
            <tr>
              <th>Date</th>
              <th>GMC representative</th>
              <th>Status</th>
              <th>In</th>
              <th>Out</th>
              <th>Hours</th>
              <th>In GPS</th>
              <th>Out GPS</th>
              <th>Notes</th>
              {canEdit ? <th></th> : null}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                <td>{showDate(r.work_date)}</td>
                <td>{r.personnel_name || "—"}</td>
                <td>{formatLabel(r.status)}</td>
                <td>{r.in_time || "—"}</td>
                <td>{r.out_time || "—"}</td>
                <td>{r.working_hours != null ? r.working_hours.toFixed(2) : "—"}</td>
                <td>
                  <GpsLink lat={r.latitude} lng={r.longitude} />
                </td>
                <td>
                  <GpsLink lat={r.out_latitude} lng={r.out_longitude} />
                </td>
                <td>{noteText(r.notes) || "—"}</td>
                {canEdit ? (
                  <td>
                    <button className="btn ghost" type="button" onClick={() => openForm(r)}>
                      Edit
                    </button>
                  </td>
                ) : null}
              </tr>
            ))}
            {unmarked.map((r) => (
              <tr key={`u${r.id}`}>
                <td>{showDate(from)}</td>
                <td>{r.full_name}</td>
                <td>Not marked</td>
                <td colSpan={6}>—</td>
              </tr>
            ))}
            {!rows.length && !unmarked.length ? (
              <tr>
                <td colSpan={columns}>No attendance in this period.</td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>

      {form ? (
        <div className="modal-backdrop" onClick={() => setForm(null)}>
          <form className="modal-card" onClick={(e) => e.stopPropagation()} onSubmit={submit}>
            <h2>{form.id != null ? `Edit attendance · ${editing?.personnel_name || ""}` : "Add attendance"}</h2>
            {formError ? <div className="error">{formError}</div> : null}
            <div className="form-grid">
              {form.id == null ? (
                <label className="span-2">
                  GMC representative
                  <select required value={form.user_id} onChange={(e) => setForm({ ...form, user_id: e.target.value })}>
                    <option value="">Select…</option>
                    {reps.map((r) => (
                      <option key={r.id} value={r.id}>
                        {r.full_name}
                      </option>
                    ))}
                  </select>
                </label>
              ) : null}
              <label>
                Date
                <input
                  type="date"
                  required
                  value={form.work_date}
                  onChange={(e) => setForm({ ...form, work_date: e.target.value })}
                />
              </label>
              <label>
                Status
                <select value={form.status} onChange={(e) => setForm({ ...form, status: e.target.value })}>
                  {STATUSES.map((s) => (
                    <option key={s} value={s}>
                      {formatLabel(s)}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                In time (IST)
                <input type="time" value={form.in_time} onChange={(e) => setForm({ ...form, in_time: e.target.value })} />
              </label>
              <label>
                Out time (IST)
                <input type="time" value={form.out_time} onChange={(e) => setForm({ ...form, out_time: e.target.value })} />
              </label>
              <label>
                In GPS location
                <input
                  value={form.in_gps}
                  onChange={(e) => setForm({ ...form, in_gps: e.target.value })}
                  placeholder="23.0225, 72.5714"
                />
              </label>
              <label>
                Out GPS location
                <input
                  value={form.out_gps}
                  onChange={(e) => setForm({ ...form, out_gps: e.target.value })}
                  placeholder="23.0225, 72.5714"
                />
              </label>
              <p className="muted span-2">Latitude, longitude. You can copy it from Google Maps and paste it here.</p>
              <label className="span-2">
                Note
                <input
                  value={form.notes}
                  onChange={(e) => setForm({ ...form, notes: e.target.value })}
                  placeholder="Optional"
                />
              </label>
            </div>
            <div className="btn-row">
              <button className="btn" type="submit" disabled={busy}>
                {busy ? "Saving…" : "Save"}
              </button>
              <button className="btn ghost" type="button" onClick={() => setForm(null)}>
                Cancel
              </button>
            </div>
          </form>
        </div>
      ) : null}
    </section>
  );
}
