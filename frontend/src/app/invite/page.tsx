"use client";

import { FormEvent, Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { apiFetch } from "@/lib/api";

interface InviteInfo {
  valid: boolean;
  email: string;
  role: string;
  firm_name: string;
  matter_code: string;
  matter_name: string;
  expires_at: string;
  account_exists: boolean;
}

function InviteContent() {
  const searchParams = useSearchParams();
  const token = searchParams.get("token") ?? "";

  const [info, setInfo] = useState<InviteInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [accepted, setAccepted] = useState(false);

  useEffect(() => {
    if (!token) {
      setError("Missing invitation token.");
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    apiFetch<InviteInfo>(`/api/invitations/validate?token=${encodeURIComponent(token)}`)
      .then((res) => setInfo(res))
      .catch((err) => setError(err instanceof Error ? err.message : "Invalid invitation."))
      .finally(() => setLoading(false));
  }, [token]);

  async function handleAccept(e: FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      await apiFetch("/api/invitations/accept", {
        method: "POST",
        body: JSON.stringify({
          token,
          name: info?.account_exists ? undefined : name,
          password: info?.account_exists ? undefined : password,
        }),
      });
      setAccepted(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not accept invitation.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <main className="container" style={{ maxWidth: 560, paddingTop: "3.5rem" }}>
      <section className="card">
        <span className="badge">Case Invitation (Single-Use)</span>
        <h1 style={{ margin: "0.6rem 0 0.5rem", fontSize: "1.45rem" }}>
          Accept Workspace Invitation
        </h1>

        {loading ? <p className="muted">Validating invitation link...</p> : null}
        {error ? <div className="alert alert-error">{error}</div> : null}

        {accepted ? (
          <div>
            <div className="alert alert-ok">
              Invitation accepted! This single-use link can no longer be reused.
            </div>
            <Link href="/login" className="btn btn-primary">
              Go to Sign in
            </Link>
          </div>
        ) : info ? (
          <form onSubmit={handleAccept}>
            <div className="alert">
              <div>
                <strong>Firm:</strong> {info.firm_name}
              </div>
              <div>
                <strong>Case:</strong> {info.matter_name} ({info.matter_code})
              </div>
              <div>
                <strong>Invited Email:</strong> <span className="mono">{info.email}</span>
              </div>
              <div>
                <strong>Role:</strong> <span className="badge badge-info">{info.role}</span>
              </div>
              <div className="muted" style={{ marginTop: "0.3rem" }}>
                Expires: {new Date(info.expires_at).toLocaleString()}
              </div>
            </div>

            {!info.account_exists ? (
              <>
                <div className="field">
                  <label htmlFor="invite-name">Your Full Name</label>
                  <input
                    id="invite-name"
                    className="input"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    required
                  />
                </div>
                <div className="field">
                  <label htmlFor="invite-password">Set Local Password (min 6 chars)</label>
                  <input
                    id="invite-password"
                    type="password"
                    className="input"
                    minLength={6}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    required
                  />
                </div>
              </>
            ) : (
              <p className="muted">
                An account with this email already exists in this firm. Accepting
                will grant you access to this case.
              </p>
            )}

            <button type="submit" className="btn btn-primary" disabled={submitting}>
              {submitting ? "Accepting..." : "Accept Invitation"}
            </button>
          </form>
        ) : (
          !loading && (
            <Link href="/login" className="btn">
              Back to Sign in
            </Link>
          )
        )}
      </section>
    </main>
  );
}

export default function InvitePage() {
  return (
    <Suspense fallback={<main className="container">Loading invitation...</main>}>
      <InviteContent />
    </Suspense>
  );
}
