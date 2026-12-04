import { FormEvent, useState } from "react";
import { Link, Navigate, useNavigate } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { DeveloperCredit } from "../components/DeveloperCredit";
import { BrandScene, queueIntro } from "../components/IntroSplash";
import { PasswordInput } from "../components/PasswordInput";
import * as v from "../lib/validation";

function PartnerLogo({ src, alt }: { src: string; alt: string }) {
  const [ok, setOk] = useState(true);
  if (!ok) return <span className="login-logo-slot" aria-hidden="true" />;
  return (
    <span className="login-logo">
      <img src={src} alt={alt} onError={() => setOk(false)} />
    </span>
  );
}

export function LoginPage() {
  const { token, login } = useAuth();
  const navigate = useNavigate();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [forgot, setForgot] = useState(false);
  const [forgotEmail, setForgotEmail] = useState("");
  const [forgotMsg, setForgotMsg] = useState<string | null>(null);
  const [forgotBusy, setForgotBusy] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<v.FieldErrors>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [touched, setTouched] = useState<Record<string, boolean>>({});

  if (token) return <Navigate to="/dashboard" replace />;

  const validate = (nextEmail = email, nextPassword = password) => {
    const errors = v.collect({
      email: v.email(nextEmail),
      password: v.password(nextPassword, { min: 1 }),
    });
    setFieldErrors(errors);
    return errors;
  };

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setTouched({ email: true, password: true });
    const errors = validate();
    if (Object.keys(errors).length) {
      setError(v.firstError(errors));
      return;
    }
    setBusy(true);
    setError(null);
    // Company intro plays once the portal opens (queued before the token lands).
    queueIntro();
    try {
      await login(email.trim(), password);
      navigate("/dashboard");
    } catch (err: unknown) {
      queueIntro(false);
      setError(err instanceof Error ? err.message : "Login failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login-page branded">
      {/* Geo Designs & Research backdrop behind the sign-in card */}
      <BrandScene className="login-brand" />
      {/* Client logos: NHIT top-left, NHIPMPL top-right (files in /public/logos; hidden if missing) */}
      <div className="login-logos">
        <PartnerLogo src="/logos/nhit.png" alt="NHIT — National Highways Infra Trust" />
        <PartnerLogo src="/logos/nhipmpl.png" alt="NHIPMPL — National Highways InvIT Project Managers Private Limited" />
      </div>
      <header className="portal-topnav">
        <Link to="/" className="brand">
          Road<span>Service</span>
        </Link>
        <DeveloperCredit className="navbar" />
        <Link className="btn ghost" to="/">
          Back to home
        </Link>
      </header>
      <div className="login-card">
        <h1 className="brand login-title">
          Sign in
        </h1>
        <p className="muted">
          Web dashboard for NHIPMPL representative, GMC Experts (MIS Expert), and Contractors
        </p>
        {error ? <div className="error">{error}</div> : null}
        <form onSubmit={onSubmit} noValidate>
          <label>
            Email
            <input
              type="email"
              value={email}
              autoComplete="username"
              aria-invalid={Boolean(touched.email && fieldErrors.email)}
              aria-describedby={fieldErrors.email ? "login-email-error" : undefined}
              onChange={(e) => {
                setEmail(e.target.value);
                if (touched.email) validate(e.target.value, password);
              }}
              onBlur={() => {
                setTouched((t) => ({ ...t, email: true }));
                validate();
              }}
            />
            {touched.email && fieldErrors.email ? (
              <span id="login-email-error" className="field-error">
                {fieldErrors.email}
              </span>
            ) : null}
          </label>
          <label>
            Password
            <PasswordInput
              value={password}
              autoComplete="current-password"
              aria-invalid={Boolean(touched.password && fieldErrors.password)}
              aria-describedby={fieldErrors.password ? "login-password-error" : undefined}
              onChange={(value) => {
                setPassword(value);
                if (touched.password) validate(email, value);
              }}
              onBlur={() => {
                setTouched((t) => ({ ...t, password: true }));
                validate();
              }}
            />
            {touched.password && fieldErrors.password ? (
              <span id="login-password-error" className="field-error">
                {fieldErrors.password}
              </span>
            ) : null}
          </label>
          <button
            type="button"
            className="linkish forgot-link"
            onClick={() => {
              setForgot((f) => !f);
              setForgotEmail(email.trim());
              setForgotMsg(null);
            }}
          >
            Forgot password?
          </button>
          <button className="btn" type="submit" disabled={busy}>
            {busy ? "Signing in…" : "Sign in"}
          </button>
        </form>
        {forgot ? (
          <form
            className="forgot-box"
            onSubmit={async (e) => {
              e.preventDefault();
              if (v.email(forgotEmail)) {
                setForgotMsg("Enter a valid email address.");
                return;
              }
              setForgotBusy(true);
              setForgotMsg(null);
              try {
                const r = await api.forgotPassword(forgotEmail.trim());
                setForgotMsg(r.detail);
              } catch (err: unknown) {
                setForgotMsg(err instanceof Error ? err.message : "Could not send the reset link");
              } finally {
                setForgotBusy(false);
              }
            }}
          >
            <strong>Reset your password</strong>
            <span className="muted">We will email you a link to choose a new password.</span>
            <input
              type="email"
              autoComplete="email"
              placeholder="Your account email"
              value={forgotEmail}
              onChange={(e) => setForgotEmail(e.target.value)}
            />
            <button className="btn ghost" type="submit" disabled={forgotBusy}>
              {forgotBusy ? "Sending…" : "Email me a reset link"}
            </button>
            {forgotMsg ? <span className="muted">{forgotMsg}</span> : null}
          </form>
        ) : null}
      </div>
    </div>
  );
}
