import { FormEvent, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { DeveloperCredit } from "../components/DeveloperCredit";
import { PasswordInput } from "../components/PasswordInput";

/** Same rule as the server and the Change password screen. */
function rules(pw: string) {
  return [
    { ok: pw.length >= 8, label: "At least 8 characters" },
    { ok: /[A-Za-z]/.test(pw), label: "At least one letter" },
    { ok: /\d/.test(pw), label: "At least one number" },
    { ok: pw.length > 0 && pw === pw.trim(), label: "No space at the start or end" },
  ];
}

/** Opened from the emailed "Forgot password" link. */
export function ResetPasswordPage() {
  const [params] = useSearchParams();
  const token = params.get("token") || "";
  const [pw, setPw] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);

  const checks = rules(pw);
  const matches = confirm.length > 0 && confirm === pw;
  const valid = checks.every((c) => c.ok) && matches;

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!valid || !token) return;
    setBusy(true);
    setError(null);
    try {
      await api.resetPassword(token, pw);
      setDone(true);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Could not reset the password");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login-page">
      <div className="login-card" style={{ maxWidth: 420, margin: "4rem auto" }}>
        <DeveloperCredit />
        <h1>Reset password</h1>
        {!token ? (
          <p className="error">This link is incomplete. Open the link from the email again, or ask for a new one.</p>
        ) : done ? (
          <>
            <p className="success">Your password has been changed. Sign in with the new password.</p>
            <Link className="btn" to="/login">
              Go to sign in
            </Link>
          </>
        ) : (
          <form className="form" onSubmit={onSubmit}>
            {error ? <p className="error">{error}</p> : null}
            <label>
              New password
              <PasswordInput value={pw} onChange={setPw} autoComplete="new-password" />
            </label>
            <ul className="pw-rules">
              {checks.map((c) => (
                <li key={c.label} className={c.ok ? "ok" : ""}>
                  {c.ok ? "✓" : "•"} {c.label}
                </li>
              ))}
            </ul>
            <label>
              Confirm new password
              <PasswordInput value={confirm} onChange={setConfirm} autoComplete="new-password" />
            </label>
            {confirm && !matches ? <span className="field-error">The two passwords do not match</span> : null}
            <button className="btn" type="submit" disabled={!valid || busy}>
              {busy ? "Saving…" : "Set new password"}
            </button>
            <Link to="/login" className="muted">
              Back to sign in
            </Link>
          </form>
        )}
      </div>
    </div>
  );
}
