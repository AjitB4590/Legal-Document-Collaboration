"use client";

import { FormEvent, useState } from "react";
import { useRouter } from "next/navigation";
import { apiFetch, setStoredSession, type UserInfo } from "@/lib/api";

interface LoginResult {
  token: string;
  expires_at: string;
  user: UserInfo;
}

const DEMO_ACCOUNTS = [
  {
    name: "Maya Sen",
    email: "maya@mehtarao.example",
    role: "partner",
    firm: "Mehta & Rao Legal",
    scope: "Sahyadri + Aravali (restricted)",
  },
  {
    name: "Arjun Rao",
    email: "arjun@mehtarao.example",
    role: "editor",
    firm: "Mehta & Rao Legal",
    scope: "Sahyadri + Aravali (restricted)",
  },
  {
    name: "Nisha Verma",
    email: "nisha@mehtarao.example",
    role: "editor",
    firm: "Mehta & Rao Legal",
    scope: "Sahyadri only",
  },
  {
    name: "Kabir Das",
    email: "kabir@reviewer.example",
    role: "invited_reviewer",
    firm: "Mehta & Rao Legal (invited)",
    scope: "Sahyadri only",
  },
  {
    name: "Leena Shah",
    email: "leena@iyermenon.example",
    role: "partner",
    firm: "Iyer & Menon Associates",
    scope: "Malabar only",
  },
];

export default function LoginPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const result = await apiFetch<LoginResult>("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ email, password }),
      });
      setStoredSession(result.token, result.user);
      router.push("/");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Login failed.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <main className="container" style={{ maxWidth: 880, paddingTop: "3.5rem" }}>
      <div style={{ marginBottom: "1.5rem" }}>
        <span className="badge">Phase 1 · Task 01 Workspace</span>
        <h1 style={{ margin: "0.5rem 0 0.25rem", fontSize: "1.8rem" }}>
          Legal Document Collaboration Platform
        </h1>
        <p className="muted" style={{ margin: 0 }}>
          Sign in with a local demo account. Sessions are stored per browser tab
          so you can open multiple accounts side by side.
        </p>
      </div>

      <div className="grid" style={{ gridTemplateColumns: "1fr 1.25fr", alignItems: "start" }}>
        <section className="card">
          <h2>Sign in</h2>
          {error ? <div className="alert alert-error">{error}</div> : null}
          <form onSubmit={handleSubmit}>
            <div className="field">
              <label htmlFor="email">Email</label>
              <input
                id="email"
                type="email"
                className="input"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
                placeholder="name@firm.example"
              />
            </div>
            <div className="field">
              <label htmlFor="password">Password</label>
              <input
                id="password"
                type="password"
                className="input"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
                placeholder="Local demo password"
              />
            </div>
            <button
              type="submit"
              className="btn btn-primary"
              style={{ width: "100%" }}
              disabled={submitting}
            >
              {submitting ? "Signing in..." : "Sign in"}
            </button>
          </form>
        </section>

        <section className="card">
          <h2>Local Test Accounts</h2>
          <p className="muted" style={{ marginTop: 0 }}>
            Click an account to fill the form. Default local demo password:{" "}
            <span className="mono">LocalDemo!2026</span>
          </p>
          <div style={{ display: "flex", flexDirection: "column", gap: "0.55rem" }}>
            {DEMO_ACCOUNTS.map((acct) => (
              <button
                key={acct.email}
                type="button"
                className="btn"
                style={{
                  justifyContent: "space-between",
                  textAlign: "left",
                  padding: "0.65rem 0.85rem",
                  width: "100%",
                  fontWeight: 500,
                }}
                onClick={() => {
                  setEmail(acct.email);
                  setPassword("LocalDemo!2026");
                  setError(null);
                }}
              >
                <div>
                  <div style={{ fontWeight: 700 }}>{acct.name}</div>
                  <div className="muted mono" style={{ fontSize: "0.76rem" }}>
                    {acct.email} · {acct.firm}
                  </div>
                </div>
                <div style={{ textAlign: "right" }}>
                  <span className="badge badge-info">{acct.role}</span>
                  <div className="muted" style={{ fontSize: "0.74rem", marginTop: "0.2rem" }}>
                    {acct.scope}
                  </div>
                </div>
              </button>
            ))}
          </div>
        </section>
      </div>
    </main>
  );
}
