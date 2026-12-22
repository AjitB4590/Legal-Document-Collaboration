"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  ApiError,
  apiFetch,
  clearStoredSession,
  getStoredToken,
} from "@/lib/api";
import { BrandLogo, UserAvatar } from "@/components/BrandLogo";

interface WorkspaceMatter {
  id: string;
  code: string;
  name: string;
  client_id: string;
  client_name: string;
  is_restricted: boolean;
  role: string;
  counts: {
    documents: number;
    members: number;
    branches: number;
  };
}

interface WorkspaceData {
  user: {
    id: string;
    code: string;
    name: string;
    email: string;
    firm_role: string;
  };
  firm: {
    id: string;
    code: string;
    name: string;
  };
  clients: Array<{ id: string; code: string; name: string }>;
  matters: WorkspaceMatter[];
  role_matrix: Record<string, Record<string, boolean>>;
  access_limit_notice: string;
}

interface SearchHit {
  document_id: string;
  matter_id: string;
  matter_code: string;
  matter_name: string;
  title: string;
  original_filename: string | null;
  snippet: string;
}

export default function WorkspaceHomePage() {
  const router = useRouter();
  const [data, setData] = useState<WorkspaceData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<SearchHit[] | null>(null);
  const [searching, setSearching] = useState(false);

  const loadWorkspace = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const ws = await apiFetch<WorkspaceData>("/api/workspace");
      setData(ws);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearStoredSession();
        router.replace("/login");
        return;
      }
      setError(err instanceof Error ? err.message : "Failed to load workspace.");
    } finally {
      setLoading(false);
    }
  }, [router]);

  useEffect(() => {
    if (!getStoredToken()) {
      router.replace("/login");
      return;
    }
    void loadWorkspace();
  }, [loadWorkspace, router]);

  async function handleLogout() {
    try {
      await apiFetch("/api/auth/logout", { method: "POST" });
    } catch {
      // clear local session regardless
    }
    clearStoredSession();
    setData(null);
    setSearchResults(null);
    router.push("/login");
  }

  async function handleSearch(e: FormEvent) {
    e.preventDefault();
    const q = searchQuery.trim();
    if (!q) {
      setSearchResults(null);
      return;
    }
    setSearching(true);
    setError(null);
    try {
      const res = await apiFetch<{ results: SearchHit[] }>(
        `/api/search?q=${encodeURIComponent(q)}`
      );
      setSearchResults(res.results);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Search failed.");
    } finally {
      setSearching(false);
    }
  }

  if (loading) {
    return (
      <main className="container" style={{ paddingTop: "4rem", textAlign: "center" }}>
        <p className="muted">Loading VAIDH workspace...</p>
      </main>
    );
  }

  if (!data) {
    return (
      <main className="container" style={{ maxWidth: 520, paddingTop: "4rem" }}>
        <div className="alert alert-error">{error ?? "Not authenticated."}</div>
        <Link href="/login" className="btn btn-primary">
          Sign in
        </Link>
      </main>
    );
  }

  const totalDocs = data.matters.reduce((sum, m) => sum + m.counts.documents, 0);
  const totalMembers = data.matters.reduce((sum, m) => sum + m.counts.members, 0);
  const totalBranches = data.matters.reduce((sum, m) => sum + m.counts.branches, 0);

  return (
    <div style={{ minHeight: "100vh", display: "flex", flexDirection: "column" }}>
      {/* Top Command Navigation Bar */}
      <header className="topbar">
        <div className="topbar-inner" style={{ maxWidth: 1280 }}>
          <div style={{ display: "flex", alignItems: "center", gap: "0.9rem", flexWrap: "wrap" }}>
            <Link href="/">
              <BrandLogo tone="light" compact />
            </Link>
            <span style={{ color: "rgba(148,163,184,0.35)" }}>|</span>
            <span className="badge badge-info">{data.firm.name}</span>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: "0.75rem", flexWrap: "wrap" }}>
            <div style={{ display: "flex", alignItems: "center", gap: "0.55rem" }}>
              <UserAvatar name={data.user.name} size={32} />
              <div style={{ lineHeight: 1.2 }}>
                <div style={{ fontSize: "0.84rem", fontWeight: 700, color: "#f8fafc" }}>
                  {data.user.name}
                </div>
                <div className="mono" style={{ fontSize: "0.7rem", color: "rgba(203,213,225,0.75)" }}>
                  {data.user.firm_role}
                </div>
              </div>
            </div>
            <button type="button" className="btn btn-sm" onClick={() => void handleLogout()}>
              Sign out
            </button>
          </div>
        </div>
      </header>

      <main className="container" style={{ maxWidth: 1280, width: "100%", flex: 1 }}>
        {error ? <div className="alert alert-error">{error}</div> : null}

        {/* Welcome & Search Banner */}
        <section
          style={{
            background:
              "linear-gradient(135deg, #0b1528 0%, #152b52 60%, #1d4ed8 100%)",
            color: "#ffffff",
            borderRadius: 16,
            padding: "1.6rem 1.85rem",
            marginBottom: "1.35rem",
            boxShadow: "0 12px 28px rgba(11, 21, 40, 0.14)",
          }}
        >
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "flex-start",
              gap: "1rem",
              flexWrap: "wrap",
              marginBottom: "1.15rem",
            }}
          >
            <div>
              <h1
                style={{
                  margin: "0 0 0.28rem",
                  fontSize: "1.58rem",
                  fontWeight: 800,
                  letterSpacing: "-0.02em",
                }}
              >
                Welcome back, {data.user.name}
              </h1>
              <p style={{ margin: 0, fontSize: "0.88rem", color: "rgba(219,234,254,0.88)" }}>
                {data.firm.name} · Strictly isolated to your active case assignments
              </p>
            </div>

            <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
              {[
                { label: "Cases", val: data.matters.length },
                { label: "Docs", val: totalDocs },
                { label: "Members", val: totalMembers },
                { label: "Branches", val: totalBranches },
              ].map((stat) => (
                <div
                  key={stat.label}
                  style={{
                    background: "rgba(255,255,255,0.12)",
                    border: "1px solid rgba(255,255,255,0.18)",
                    borderRadius: 10,
                    padding: "0.42rem 0.85rem",
                    textAlign: "center",
                    minWidth: 74,
                  }}
                >
                  <div style={{ fontSize: "1.05rem", fontWeight: 800, lineHeight: 1.1 }}>
                    {stat.val}
                  </div>
                  <div style={{ fontSize: "0.66rem", textTransform: "uppercase", letterSpacing: "0.06em", color: "rgba(226,232,240,0.85)" }}>
                    {stat.label}
                  </div>
                </div>
              ))}
            </div>
          </div>

          <form
            onSubmit={handleSearch}
            style={{ display: "flex", gap: "0.6rem", alignItems: "center", flexWrap: "wrap" }}
          >
            <input
              className="input"
              style={{
                flex: 1,
                minWidth: 240,
                background: "#ffffff",
                color: "var(--navy-900)",
                borderColor: "transparent",
                padding: "0.66rem 0.95rem",
              }}
              placeholder="Search only inside your permitted cases (title, filename, or text)..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
            />
            <button
              type="submit"
              className="btn"
              style={{
                background: "#ffffff",
                color: "var(--navy-900)",
                borderColor: "#ffffff",
                fontWeight: 700,
                padding: "0.64rem 1.15rem",
              }}
              disabled={searching}
            >
              {searching ? "Searching..." : "Search Vault"}
            </button>
            {searchResults !== null ? (
              <button
                type="button"
                className="btn"
                style={{
                  background: "rgba(255,255,255,0.14)",
                  color: "#ffffff",
                  borderColor: "rgba(255,255,255,0.3)",
                }}
                onClick={() => {
                  setSearchQuery("");
                  setSearchResults(null);
                }}
              >
                Clear
              </button>
            ) : null}
          </form>
        </section>

        {/* Search Results Panel (if active) */}
        {searchResults !== null ? (
          <section className="card" style={{ marginBottom: "1.35rem" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.65rem" }}>
              <h2 style={{ margin: 0 }}>
                Search Results ({searchResults.length})
              </h2>
              <span className="muted" style={{ fontSize: "0.8rem" }}>
                Query: <strong>{searchQuery}</strong>
              </span>
            </div>
            {searchResults.length === 0 ? (
              <div className="alert" style={{ marginBottom: 0 }}>
                No matching documents in your permitted cases.
              </div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: "0.55rem" }}>
                {searchResults.map((hit) => (
                  <Link
                    key={hit.document_id}
                    href={`/matters/${hit.matter_id}`}
                    className="alert"
                    style={{ marginBottom: 0, display: "block", background: "#f8fbff" }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", gap: "0.5rem" }}>
                      <strong>{hit.title}</strong>
                      <span className="badge badge-info">{hit.matter_code}</span>
                    </div>
                    {hit.original_filename ? (
                      <div className="muted mono" style={{ fontSize: "0.75rem" }}>
                        {hit.original_filename}
                      </div>
                    ) : null}
                    {hit.snippet ? (
                      <div className="muted" style={{ marginTop: "0.2rem" }}>
                        {hit.snippet}
                      </div>
                    ) : null}
                  </Link>
                ))}
              </div>
            )}
          </section>
        ) : null}

        {/* Two-Column Executive Dossier Grid */}
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "minmax(0, 1.85fr) minmax(290px, 0.85fr)",
            gap: "1.25rem",
            alignItems: "start",
          }}
        >
          {/* Left: Matter Dossier List */}
          <section>
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "baseline",
                marginBottom: "0.8rem",
              }}
            >
              <h2
                style={{
                  margin: 0,
                  fontSize: "1.1rem",
                  fontWeight: 800,
                  color: "var(--navy-900)",
                }}
              >
                Your Permitted Cases
              </h2>
              <span className="muted" style={{ fontSize: "0.8rem" }}>
                {data.matters.length} active matter(s)
              </span>
            </div>

            {data.matters.length === 0 ? (
              <div className="card">
                <p className="muted" style={{ margin: 0 }}>
                  You do not currently have active access to any cases.
                </p>
              </div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
                {data.matters.map((matter) => (
                  <Link
                    key={matter.id}
                    href={`/matters/${matter.id}`}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: "1.1rem",
                      flexWrap: "wrap",
                      background: "var(--surface)",
                      border: "1px solid var(--border)",
                      borderLeft: matter.is_restricted
                        ? "4px solid #b91c1c"
                        : "4px solid var(--accent)",
                      borderRadius: 12,
                      padding: "1.15rem 1.3rem",
                      boxShadow: "var(--shadow-sm)",
                    }}
                  >
                    <div style={{ minWidth: 230, flex: "1 1 280px" }}>
                      <div style={{ display: "flex", alignItems: "center", gap: "0.5rem", marginBottom: "0.35rem", flexWrap: "wrap" }}>
                        <span className="mono muted" style={{ fontWeight: 700, fontSize: "0.75rem" }}>
                          {matter.code}
                        </span>
                        {matter.is_restricted ? (
                          <span className="badge badge-danger">Restricted</span>
                        ) : null}
                        <span className="badge badge-info">{matter.role}</span>
                      </div>
                      <h3
                        style={{
                          margin: "0 0 0.2rem",
                          fontSize: "1.08rem",
                          fontWeight: 800,
                          color: "var(--navy-900)",
                        }}
                      >
                        {matter.name}
                      </h3>
                      <p className="muted" style={{ margin: 0, fontSize: "0.84rem" }}>
                        Client: <strong>{matter.client_name}</strong>
                      </p>
                    </div>

                    <div style={{ display: "flex", alignItems: "center", gap: "1.2rem", flexWrap: "wrap" }}>
                      <div style={{ display: "flex", gap: "1rem", fontSize: "0.8rem", color: "var(--muted)", fontWeight: 600 }}>
                        <span><strong style={{ color: "var(--navy-900)" }}>{matter.counts.documents}</strong> docs</span>
                        <span><strong style={{ color: "var(--navy-900)" }}>{matter.counts.members}</strong> members</span>
                        <span><strong style={{ color: "var(--navy-900)" }}>{matter.counts.branches}</strong> branches</span>
                      </div>
                      <span className="btn btn-primary btn-sm">Open Matter →</span>
                    </div>
                  </Link>
                ))}
              </div>
            )}

            {/* Collapsible Role Permission Matrix */}
            <section className="card" style={{ marginTop: "1.2rem" }}>
              <details>
                <summary
                  style={{
                    cursor: "pointer",
                    fontWeight: 700,
                    fontSize: "0.9rem",
                    color: "var(--navy-900)",
                  }}
                >
                  Role Permission Matrix (Server-Enforced)
                </summary>
                <div className="table-wrap" style={{ marginTop: "0.8rem" }}>
                  <table>
                    <thead>
                      <tr>
                        <th>Capability</th>
                        <th>partner</th>
                        <th>editor</th>
                        <th>invited_reviewer</th>
                      </tr>
                    </thead>
                    <tbody>
                      {Object.keys(data.role_matrix.partner ?? {}).map((cap) => (
                        <tr key={cap}>
                          <td className="mono">{cap}</td>
                          <td>
                            <span className={`badge ${data.role_matrix.partner?.[cap] ? "badge-ok" : ""}`}>
                              {data.role_matrix.partner?.[cap] ? "Yes" : "No"}
                            </span>
                          </td>
                          <td>
                            <span className={`badge ${data.role_matrix.editor?.[cap] ? "badge-ok" : ""}`}>
                              {data.role_matrix.editor?.[cap] ? "Yes" : "No"}
                            </span>
                          </td>
                          <td>
                            <span className={`badge ${data.role_matrix.invited_reviewer?.[cap] ? "badge-ok" : ""}`}>
                              {data.role_matrix.invited_reviewer?.[cap] ? "Yes" : "No"}
                            </span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </details>
            </section>
          </section>

          {/* Right: Clients & Security Rail */}
          <aside style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
            <section className="card">
              <h2 style={{ marginBottom: "0.65rem" }}>Clients in Scope</h2>
              <div style={{ display: "flex", flexDirection: "column", gap: "0.55rem" }}>
                {data.clients.map((client) => {
                  const count = data.matters.filter((m) => m.client_id === client.id).length;
                  return (
                    <div
                      key={client.id}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        gap: "0.5rem",
                        padding: "0.55rem 0.7rem",
                        borderRadius: 9,
                        background: "var(--surface-subtle)",
                        border: "1px solid var(--border)",
                      }}
                    >
                      <div style={{ minWidth: 0 }}>
                        <div style={{ fontSize: "0.85rem", fontWeight: 700, color: "var(--navy-900)" }}>
                          {client.name}
                        </div>
                        <div className="mono muted" style={{ fontSize: "0.7rem" }}>
                          {client.code}
                        </div>
                      </div>
                      <span className="badge badge-info">{count}</span>
                    </div>
                  );
                })}
              </div>
            </section>

            <section className="card">
              <h2 style={{ marginBottom: "0.65rem" }}>Security Posture</h2>
              <div style={{ display: "flex", flexDirection: "column", gap: "0.5rem", fontSize: "0.83rem", color: "var(--text-soft)" }}>
                {[
                  "Firm & case RBAC on all endpoints",
                  "Fernet-encrypted file storage",
                  "DB-backed instant session revocation",
                  "External AI egress blocked by default",
                  "Atomic SQLite WAL merge commits",
                ].map((item) => (
                  <div key={item} style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
                    <span className="presence-dot" style={{ width: 7, height: 7, flexShrink: 0 }} />
                    <span>{item}</span>
                  </div>
                ))}
              </div>
            </section>

            <div className="alert alert-warn" style={{ marginBottom: 0 }}>
              <strong>Access control limit:</strong> {data.access_limit_notice}
            </div>
          </aside>
        </div>
      </main>
    </div>
  );
}
