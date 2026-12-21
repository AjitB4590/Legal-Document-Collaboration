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
      <main className="container">
        <p className="muted">Loading workspace...</p>
      </main>
    );
  }

  if (!data) {
    return (
      <main className="container">
        <div className="alert alert-error">{error ?? "Not authenticated."}</div>
        <Link href="/login" className="btn btn-primary">
          Sign in
        </Link>
      </main>
    );
  }

  return (
    <>
      <header className="topbar">
        <div className="topbar-inner">
          <div className="brand">
            <span>Legal Workspace</span>
            <span className="badge">{data.firm.name}</span>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: "0.75rem", flexWrap: "wrap" }}>
            <div style={{ textAlign: "right" }}>
              <div style={{ fontSize: "0.86rem", fontWeight: 700 }}>{data.user.name}</div>
              <div className="muted mono" style={{ fontSize: "0.74rem" }}>
                {data.user.email} · {data.user.firm_role}
              </div>
            </div>
            <button type="button" className="btn btn-sm" onClick={() => void handleLogout()}>
              Sign out
            </button>
          </div>
        </div>
      </header>

      <main className="container">
        {error ? <div className="alert alert-error">{error}</div> : null}

        <section className="card" style={{ marginBottom: "1.25rem" }}>
          <form
            onSubmit={handleSearch}
            style={{ display: "flex", gap: "0.6rem", alignItems: "center", flexWrap: "wrap" }}
          >
            <input
              className="input"
              style={{ flex: 1, minWidth: 220 }}
              placeholder="Search only inside your permitted cases (title, filename, or text)..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
            />
            <button type="submit" className="btn btn-primary" disabled={searching}>
              {searching ? "Searching..." : "Search"}
            </button>
            {searchResults !== null ? (
              <button
                type="button"
                className="btn"
                onClick={() => {
                  setSearchQuery("");
                  setSearchResults(null);
                }}
              >
                Clear
              </button>
            ) : null}
          </form>

          {searchResults !== null ? (
            <div style={{ marginTop: "0.9rem" }}>
              <p className="muted" style={{ margin: "0 0 0.5rem" }}>
                Found <strong>{searchResults.length}</strong> result(s) across your permitted cases.
              </p>
              {searchResults.length === 0 ? (
                <div className="alert">No matching documents in your permitted cases.</div>
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: "0.5rem" }}>
                  {searchResults.map((hit) => (
                    <Link
                      key={hit.document_id}
                      href={`/matters/${hit.matter_id}`}
                      className="alert"
                      style={{ marginBottom: 0, display: "block" }}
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
            </div>
          ) : null}
        </section>

        <section style={{ marginBottom: "1.5rem" }}>
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "baseline",
              marginBottom: "0.75rem",
            }}
          >
            <h1 style={{ margin: 0, fontSize: "1.35rem" }}>Your Permitted Cases</h1>
            <span className="muted">
              {data.clients.length} client(s) · {data.matters.length} case(s)
            </span>
          </div>

          {data.matters.length === 0 ? (
            <div className="card">
              <p className="muted" style={{ margin: 0 }}>
                You do not currently have active access to any cases.
              </p>
            </div>
          ) : (
            <div className="grid">
              {data.matters.map((matter) => (
                <Link
                  key={matter.id}
                  href={`/matters/${matter.id}`}
                  className="matter-card"
                >
                  <div
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                      gap: "0.5rem",
                      marginBottom: "0.45rem",
                    }}
                  >
                    <span className="mono muted" style={{ fontWeight: 600 }}>
                      {matter.code}
                    </span>
                    <div style={{ display: "flex", gap: "0.35rem" }}>
                      {matter.is_restricted ? (
                        <span className="badge badge-danger">Restricted</span>
                      ) : null}
                      <span className="badge badge-info">{matter.role}</span>
                    </div>
                  </div>
                  <h2 style={{ margin: "0 0 0.25rem", fontSize: "1.08rem" }}>
                    {matter.name}
                  </h2>
                  <p className="muted" style={{ margin: "0 0 0.85rem" }}>
                    Client: {matter.client_name}
                  </p>
                  <div className="muted" style={{ display: "flex", gap: "1rem", fontSize: "0.8rem" }}>
                    <span>{matter.counts.documents} docs</span>
                    <span>{matter.counts.members} members</span>
                    <span>{matter.counts.branches} branches</span>
                  </div>
                </Link>
              ))}
            </div>
          )}
        </section>

        <section className="card" style={{ marginBottom: "1rem" }}>
          <details>
            <summary style={{ cursor: "pointer", fontWeight: 600, fontSize: "0.92rem" }}>
              Role Permission Matrix (Server-Enforced)
            </summary>
            <div className="table-wrap" style={{ marginTop: "0.75rem" }}>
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
                      <td>{data.role_matrix.partner?.[cap] ? "Yes" : "No"}</td>
                      <td>{data.role_matrix.editor?.[cap] ? "Yes" : "No"}</td>
                      <td>{data.role_matrix.invited_reviewer?.[cap] ? "Yes" : "No"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        </section>

        <div className="alert alert-warn" style={{ marginBottom: 0 }}>
          <strong>Access control limit:</strong> {data.access_limit_notice}
        </div>
      </main>
    </>
  );
}
