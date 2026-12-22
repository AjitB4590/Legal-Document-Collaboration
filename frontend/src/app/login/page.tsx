"use client";

import { FormEvent, useState } from "react";
import { useRouter } from "next/navigation";
import { apiFetch, setStoredSession, type UserInfo } from "@/lib/api";
import { BrandLogo, UserAvatar } from "@/components/BrandLogo";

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
    scope: "Sahyadri + Aravali (approve & merge)",
  },
  {
    name: "Arjun Rao",
    email: "arjun@mehtarao.example",
    role: "editor",
    firm: "Mehta & Rao Legal",
    scope: "Sahyadri + Aravali",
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
    firm: "Mehta & Rao (invited)",
    scope: "Sahyadri only (comment & review)",
  },
  {
    name: "Leena Shah",
    email: "leena@iyermenon.example",
    role: "partner",
    firm: "Iyer & Menon Associates",
    scope: "Malabar only (isolated)",
  },
];

function roleBadgeClass(role: string): string {
  if (role === "partner") return "badge-info";
  if (role === "editor") return "badge-ok";
  return "badge-warn";
}

export default function LoginPage() {
  const router = useRouter();
  const [email, setEmail] = useState("maya@mehtarao.example");
  const [password, setPassword] = useState("LocalDemo!2026");
  const [showPassword, setShowPassword] = useState(false);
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
    <div
      style={{
        minHeight: "100vh",
        display: "flex",
        flexDirection: "column",
        backgroundColor: "#eef2f7",
        backgroundImage:
          "radial-gradient(rgba(15, 23, 42, 0.08) 1px, transparent 1px)",
        backgroundSize: "22px 22px",
      }}
    >
      {/* Slim Top Navigation */}
      <header className="topbar">
        <div className="topbar-inner" style={{ maxWidth: 1180 }}>
          <BrandLogo tone="light" subtitle="LEGAL COLLABORATION SUITE" compact />
          <div style={{ display: "flex", alignItems: "center", gap: "0.45rem", flexWrap: "wrap" }}>
            <span className="badge badge-info">RBAC Enforced</span>
            <span className="badge badge-ok">Fernet Vault</span>
            <span className="badge">SQLite WAL</span>
          </div>
        </div>
      </header>

      {/* Centered Editorial Sign-In Layout */}
      <main
        style={{
          flex: 1,
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          justifyContent: "center",
          padding: "2.5rem 1.25rem 3rem",
        }}
      >
        <div style={{ textAlign: "center", maxWidth: 640, marginBottom: "1.65rem" }}>
          <span
            className="badge badge-info"
            style={{ marginBottom: "0.75rem" }}
          >
            Local Prototype · Tab-Isolated Sessions
          </span>
          <h1
            style={{
              margin: "0 0 0.5rem",
              fontSize: "clamp(1.75rem, 3vw, 2.35rem)",
              fontWeight: 800,
              color: "var(--navy-900)",
              letterSpacing: "-0.025em",
              lineHeight: 1.15,
            }}
          >
            Access your private legal workspace
          </h1>
          <p className="muted" style={{ margin: 0, fontSize: "0.95rem" }}>
            Sign in below to collaborate on confidential matters with immutable drafts,
            evidence-linked editing, and partner-approved merges.
          </p>
        </div>

        {/* Main Centered Elevated Card */}
        <section
          style={{
            width: "100%",
            maxWidth: 460,
            background: "var(--surface)",
            border: "1px solid var(--border)",
            borderTop: "4px solid var(--accent)",
            borderRadius: 16,
            padding: "1.85rem 1.9rem",
            boxShadow: "0 18px 40px rgba(11, 21, 40, 0.08)",
          }}
        >
          <div style={{ marginBottom: "1.2rem" }}>
            <h2
              style={{
                margin: "0 0 0.2rem",
                fontSize: "1.18rem",
                fontWeight: 800,
                color: "var(--navy-900)",
              }}
            >
              Sign in with firm credentials
            </h2>
            <p className="muted" style={{ margin: 0, fontSize: "0.82rem" }}>
              Use any account from the quick-fill switcher below.
            </p>
          </div>

          {error ? <div className="alert alert-error">{error}</div> : null}

          <form onSubmit={handleSubmit}>
            <div className="field">
              <label htmlFor="email">Firm Email Address</label>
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
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                }}
              >
                <label htmlFor="password" style={{ margin: 0 }}>
                  Password
                </label>
                <button
                  type="button"
                  onClick={() => setShowPassword((prev) => !prev)}
                  style={{
                    border: "none",
                    background: "transparent",
                    color: "var(--accent)",
                    fontSize: "0.75rem",
                    fontWeight: 600,
                    cursor: "pointer",
                    padding: 0,
                  }}
                >
                  {showPassword ? "Hide" : "Show"}
                </button>
              </div>
              <input
                id="password"
                type={showPassword ? "text" : "password"}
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
              style={{
                width: "100%",
                padding: "0.74rem 1rem",
                fontSize: "0.92rem",
                marginTop: "0.35rem",
              }}
              disabled={submitting}
            >
              {submitting ? "Signing in..." : "Enter Workspace →"}
            </button>
          </form>
        </section>

        {/* Horizontal Compact Account Switcher Strip */}
        <section
          style={{
            width: "100%",
            maxWidth: 940,
            marginTop: "1.85rem",
          }}
        >
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: "0.5rem",
              marginBottom: "0.65rem",
              flexWrap: "wrap",
            }}
          >
            <span
              style={{
                fontSize: "0.72rem",
                fontWeight: 700,
                letterSpacing: "0.08em",
                textTransform: "uppercase",
                color: "var(--muted)",
              }}
            >
              Quick-Fill Local Demo Accounts
            </span>
            <span className="muted" style={{ fontSize: "0.78rem" }}>
              Default password:{" "}
              <code
                className="mono"
                style={{
                  background: "#e2e8f0",
                  color: "var(--navy-900)",
                  padding: "0.14rem 0.45rem",
                  borderRadius: 5,
                  fontWeight: 600,
                }}
              >
                LocalDemo!2026
              </code>
            </span>
          </div>

          <div
            style={{
              background: "var(--surface)",
              border: "1px solid var(--border)",
              borderRadius: 14,
              overflow: "hidden",
              boxShadow: "var(--shadow-sm)",
            }}
          >
            {DEMO_ACCOUNTS.map((acct, idx) => {
              const selected = email.toLowerCase() === acct.email.toLowerCase();
              return (
                <button
                  key={acct.email}
                  type="button"
                  onClick={() => {
                    setEmail(acct.email);
                    setPassword("LocalDemo!2026");
                    setError(null);
                  }}
                  style={{
                    width: "100%",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: "1rem",
                    flexWrap: "wrap",
                    padding: "0.72rem 1.05rem",
                    background: selected ? "var(--accent-soft)" : "var(--surface)",
                    border: "none",
                    borderBottom:
                      idx < DEMO_ACCOUNTS.length - 1
                        ? "1px solid var(--border)"
                        : "none",
                    borderLeft: selected
                      ? "3.5px solid var(--accent)"
                      : "3.5px solid transparent",
                    cursor: "pointer",
                    textAlign: "left",
                    fontFamily: "inherit",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: "0.72rem", minWidth: 220 }}>
                    <UserAvatar name={acct.name} size={32} />
                    <div>
                      <div style={{ fontSize: "0.87rem", fontWeight: 700, color: "var(--navy-900)" }}>
                        {acct.name}
                      </div>
                      <div className="mono muted" style={{ fontSize: "0.74rem" }}>
                        {acct.email}
                      </div>
                    </div>
                  </div>

                  <div style={{ fontSize: "0.82rem", color: "var(--text-soft)", flex: "1 1 180px" }}>
                    <strong>{acct.firm}</strong>
                    <span className="muted"> · {acct.scope}</span>
                  </div>

                  <div style={{ display: "flex", alignItems: "center", gap: "0.55rem" }}>
                    <span className={`badge ${roleBadgeClass(acct.role)}`}>
                      {acct.role}
                    </span>
                    <span
                      style={{
                        fontSize: "0.76rem",
                        fontWeight: 700,
                        color: selected ? "var(--accent)" : "var(--muted)",
                        minWidth: 54,
                        textAlign: "right",
                      }}
                    >
                      {selected ? "Selected" : "Use →"}
                    </span>
                  </div>
                </button>
              );
            })}
          </div>
        </section>
      </main>

      <footer
        style={{
          padding: "1rem 1.25rem",
          textAlign: "center",
          fontSize: "0.76rem",
          color: "var(--muted)",
          borderTop: "1px solid var(--border)",
          background: "rgba(255,255,255,0.65)",
        }}
      >
        VAIDH Local Prototype · Seeded fictional cases only · External AI egress blocked by default
      </footer>
    </div>
  );
}
