"use client";

import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import {
  ApiError,
  apiFetch,
  apiFetchBlob,
  clearStoredSession,
  getStoredToken,
  subscribeMatterEvents,
} from "@/lib/api";
import { BrandLogo } from "@/components/BrandLogo";

interface FolderItem {
  id: string;
  matter_id: string;
  parent_folder_id: string | null;
  name: string;
}

interface DocumentItem {
  id: string;
  title: string;
  source_code: string | null;
  doc_kind: string;
  mime_type: string;
  folder_id: string | null;
  current_source_revision_id: string | null;
  default_branch_id: string | null;
  revision_number: number | null;
  original_filename: string | null;
  size_bytes: number | null;
  sha256_hash: string | null;
  encryption_alg: string | null;
  is_unavailable: boolean;
  updated_at: string;
}

interface MemberItem {
  user_id: string;
  code: string;
  name: string;
  email: string;
  role: string;
  status: string;
  access_version: number;
  granted_at: string;
  revoked_at: string | null;
}

interface InvitationItem {
  id: string;
  email: string;
  role: string;
  status: string;
  expires_at: string;
  accepted_at: string | null;
}

interface MatterOverview {
  matter: {
    id: string;
    code: string;
    name: string;
    is_restricted: boolean;
    firm_name: string;
    client_name: string;
  };
  my_role: string;
  my_access_version: number;
  permissions: Record<string, boolean>;
  folders: FolderItem[];
  documents: DocumentItem[];
  members: MemberItem[];
  branches: Array<{
    id: string;
    document_id: string;
    document_title: string;
    name: string;
    is_default: boolean;
    status: string;
  }>;
  review_requests: Array<{
    id: string;
    title: string;
    state: string;
    updated_at: string;
  }>;
  recent_activity: Array<{
    id: string;
    action: string;
    entity_type: string;
    actor_name: string;
    metadata: Record<string, unknown>;
    created_at: string;
  }>;
  access_limit_notice: string;
}

interface PreviewData {
  document_id: string;
  title: string;
  revision_number: number;
  original_filename: string;
  mime_type: string;
  status_label: string;
  extracted_text: string;
  pdfUrl?: string;
}

interface ReviewFindingSourceItem {
  id: string;
  source_file_revision_id: string | null;
  document_id: string | null;
  revision_number: number | null;
  original_filename: string | null;
  extracted_value: string | null;
  display_value: string;
  value_kind: string;
  source_label: string;
  clause_ref: string | null;
  quote_text: string;
  anchor_block_id: string | null;
  source_status: string;
  source_status_label: string;
}

interface ReviewFindingItem {
  id: string;
  field_key: string;
  label: string;
  review_status: string;
  review_status_label: string;
  lawyer_corrected_value: string | null;
  lawyer_correction_note: string | null;
  corrected_by_name: string | null;
  corrected_at: string | null;
  is_partner_approved: boolean;
  sources: ReviewFindingSourceItem[];
}

interface CaseContextItem {
  id: string;
  title: string;
  content: string;
  version: number;
  source_file_revision_id: string | null;
  source_label: string | null;
  created_by_name: string;
  updated_at: string;
}

interface AIPolicyItem {
  service_key: string;
  is_allowed: boolean;
  allow_case_context: boolean;
}

function formatBytes(bytes: number | null): string {
  if (!bytes) return "-";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export default function MatterPage() {
  const params = useParams<{ matterId: string }>();
  const router = useRouter();
  const matterId = params?.matterId ?? "";

  const [overview, setOverview] = useState<MatterOverview | null>(null);
  const [invitations, setInvitations] = useState<InvitationItem[]>([]);
  const [myUserId, setMyUserId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [revoked, setRevoked] = useState(false);
  const [notice, setNotice] = useState<{ kind: "ok" | "error"; text: string } | null>(null);

  const [tab, setTab] = useState<"docs" | "review" | "team" | "branches" | "ai_context" | "activity">("docs");
  const [selectedFolderId, setSelectedFolderId] = useState<string | null>(null);
  const [reviewFindings, setReviewFindings] = useState<ReviewFindingItem[]>([]);
  const [editingFindingId, setEditingFindingId] = useState<string | null>(null);
  const [correctionValue, setCorrectionValue] = useState("");
  const [correctionNote, setCorrectionNote] = useState("");
  const [contexts, setContexts] = useState<CaseContextItem[]>([]);
  const [aiPolicies, setAiPolicies] = useState<AIPolicyItem[]>([]);
  const [ctxTitle, setCtxTitle] = useState("");
  const [ctxContent, setCtxContent] = useState("");
  const [ctxSourceRevId, setCtxSourceRevId] = useState("");
  const [editingCtxId, setEditingCtxId] = useState<string | null>(null);

  // Forms & modals
  const [newFolderName, setNewFolderName] = useState("");
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [uploadTitle, setUploadTitle] = useState("");
  const [uploading, setUploading] = useState(false);

  const [searchQ, setSearchQ] = useState("");
  const [searchHits, setSearchHits] = useState<Array<{
    document_id: string;
    title: string;
    original_filename: string | null;
    snippet: string;
  }> | null>(null);

  const [preview, setPreview] = useState<PreviewData | null>(null);

  const [inviteEmail, setInviteEmail] = useState("");
  const [inviteRole, setInviteRole] = useState("invited_reviewer");
  const [inviteTtl, setInviteTtl] = useState("60");
  const [createdInviteLink, setCreatedInviteLink] = useState<string | null>(null);

  const loadInvitations = useCallback(async (mId: string, canInvite: boolean) => {
    if (!canInvite) {
      setInvitations([]);
      return;
    }
    try {
      const res = await apiFetch<{ invitations: InvitationItem[] }>(
        `/api/matters/${mId}/invitations`
      );
      setInvitations(res.invitations);
    } catch {
      setInvitations([]);
    }
  }, []);

  const loadReviewTable = useCallback(async (mId: string) => {
    try {
      const res = await apiFetch<{ findings: ReviewFindingItem[] }>(
        `/api/matters/${mId}/review-table`
      );
      setReviewFindings(res.findings);
    } catch {
      setReviewFindings([]);
    }
  }, []);

  const loadAiContext = useCallback(async (mId: string) => {
    try {
      const [ctxRes, polRes] = await Promise.all([
        apiFetch<{ contexts: CaseContextItem[] }>(`/api/matters/${mId}/contexts`),
        apiFetch<{ policies: AIPolicyItem[] }>(`/api/matters/${mId}/ai-policies`),
      ]);
      setContexts(ctxRes.contexts);
      setAiPolicies(polRes.policies);
    } catch {
      setContexts([]);
      setAiPolicies([]);
    }
  }, []);

  const loadOverview = useCallback(async () => {
    if (!matterId) return;
    setLoading(true);
    try {
      const [me, ov] = await Promise.all([
        apiFetch<{ id: string }>("/api/auth/me"),
        apiFetch<MatterOverview>(`/api/matters/${matterId}`),
      ]);
      setMyUserId(me.id);
      setOverview(ov);
      setRevoked(false);
      await Promise.all([
        loadInvitations(ov.matter.id, Boolean(ov.permissions.can_invite)),
        loadReviewTable(ov.matter.id),
        loadAiContext(ov.matter.id),
      ]);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearStoredSession();
        router.replace("/login");
        return;
      }
      setOverview(null);
      setInvitations([]);
      setPreview((prev) => {
        if (prev?.pdfUrl) URL.revokeObjectURL(prev.pdfUrl);
        return null;
      });
      setRevoked(true);
    } finally {
      setLoading(false);
    }
  }, [loadAiContext, loadInvitations, loadReviewTable, matterId, router]);

  useEffect(() => {
    if (!getStoredToken()) {
      router.replace("/login");
      return;
    }
    void loadOverview();
  }, [loadOverview, router]);

  // Live SSE listener: immediately clears cached case state if access is revoked.
  useEffect(() => {
    if (!matterId || revoked) return;
    const unsubscribe = subscribeMatterEvents(matterId, (evt) => {
      if (evt.type === "access_revoked") {
        setOverview(null);
        setInvitations([]);
        setSearchHits(null);
        setPreview((prev) => {
          if (prev?.pdfUrl) URL.revokeObjectURL(prev.pdfUrl);
          return null;
        });
        setRevoked(true);
      } else if (
        evt.type === "role_changed" ||
        evt.type === "document_updated" ||
        evt.type === "folder_updated" ||
        evt.type === "member_joined"
      ) {
        void loadOverview();
      }
    });
    return unsubscribe;
  }, [loadOverview, matterId, revoked]);

  useEffect(() => {
    return () => {
      if (preview?.pdfUrl) URL.revokeObjectURL(preview.pdfUrl);
    };
  }, [preview]);

  const orderedFolders = useMemo(() => {
    if (!overview) return [];
    const byParent = new Map<string | null, FolderItem[]>();
    for (const f of overview.folders) {
      const key = f.parent_folder_id ?? null;
      const list = byParent.get(key) ?? [];
      list.push(f);
      byParent.set(key, list);
    }
    const result: Array<{ folder: FolderItem; depth: number }> = [];
    const walk = (parentId: string | null, depth: number) => {
      const children = (byParent.get(parentId) ?? []).sort((a, b) =>
        a.name.localeCompare(b.name)
      );
      for (const child of children) {
        result.push({ folder: child, depth });
        walk(child.id, depth + 1);
      }
    };
    walk(null, 0);
    return result;
  }, [overview]);

  const visibleDocuments = useMemo(() => {
    if (!overview) return [];
    if (selectedFolderId === null) return overview.documents;
    return overview.documents.filter((d) => d.folder_id === selectedFolderId);
  }, [overview, selectedFolderId]);

  async function handleCreateFolder(e: FormEvent) {
    e.preventDefault();
    if (!overview || !newFolderName.trim()) return;
    setNotice(null);
    try {
      await apiFetch(`/api/matters/${overview.matter.id}/folders`, {
        method: "POST",
        body: JSON.stringify({
          name: newFolderName.trim(),
          parent_folder_id: selectedFolderId,
        }),
      });
      setNewFolderName("");
      setNotice({ kind: "ok", text: "Folder created." });
      await loadOverview();
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not create folder.",
      });
    }
  }

  async function handleRenameFolder(folder: FolderItem) {
    const next = window.prompt("New folder name:", folder.name);
    if (!next || next.trim() === folder.name) return;
    try {
      await apiFetch(`/api/folders/${folder.id}`, {
        method: "PATCH",
        body: JSON.stringify({ name: next.trim() }),
      });
      setNotice({ kind: "ok", text: "Folder renamed." });
      await loadOverview();
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not rename folder.",
      });
    }
  }

  async function handleUpload(e: FormEvent) {
    e.preventDefault();
    if (!overview || !uploadFile) return;
    setUploading(true);
    setNotice(null);
    try {
      const form = new FormData();
      form.append("file", uploadFile);
      if (uploadTitle.trim()) form.append("title", uploadTitle.trim());
      if (selectedFolderId) form.append("folder_id", selectedFolderId);

      await apiFetch(`/api/matters/${overview.matter.id}/documents/upload`, {
        method: "POST",
        body: form,
      });
      setUploadFile(null);
      setUploadTitle("");
      setNotice({ kind: "ok", text: "File uploaded and encrypted at rest." });
      await loadOverview();
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Upload failed.",
      });
    } finally {
      setUploading(false);
    }
  }

  async function handleRenameDoc(doc: DocumentItem) {
    const next = window.prompt("New document title:", doc.title);
    if (!next || next.trim() === doc.title) return;
    try {
      await apiFetch(`/api/documents/${doc.id}`, {
        method: "PATCH",
        body: JSON.stringify({ title: next.trim() }),
      });
      setNotice({ kind: "ok", text: "Document renamed." });
      await loadOverview();
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not rename document.",
      });
    }
  }

  async function handleMoveDoc(doc: DocumentItem, folderId: string) {
    try {
      await apiFetch(`/api/documents/${doc.id}/move`, {
        method: "POST",
        body: JSON.stringify({ folder_id: folderId || null }),
      });
      setNotice({ kind: "ok", text: "Document moved." });
      await loadOverview();
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not move document.",
      });
    }
  }

  async function handlePreview(docId: string) {
    setNotice(null);
    try {
      const meta = await apiFetch<PreviewData>(`/api/documents/${docId}/preview`);
      if (meta.mime_type === "application/pdf") {
        const { blob } = await apiFetchBlob(`/api/documents/${docId}/preview?raw=true`);
        const pdfUrl = URL.createObjectURL(blob);
        setPreview({ ...meta, pdfUrl });
      } else {
        setPreview(meta);
      }
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Preview denied or unavailable.",
      });
    }
  }

  async function handleDownload(doc: DocumentItem) {
    setNotice(null);
    try {
      const { blob, filename } = await apiFetchBlob(`/api/documents/${doc.id}/download`);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename || doc.original_filename || doc.title;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Download denied or unavailable.",
      });
    }
  }

  async function handleCaseSearch(e: FormEvent) {
    e.preventDefault();
    if (!overview) return;
    if (!searchQ.trim()) {
      setSearchHits(null);
      return;
    }
    try {
      const res = await apiFetch<{
        results: Array<{
          document_id: string;
          title: string;
          original_filename: string | null;
          snippet: string;
        }>;
      }>(`/api/matters/${overview.matter.id}/search?q=${encodeURIComponent(searchQ.trim())}`);
      setSearchHits(res.results);
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Search failed.",
      });
    }
  }

  async function handleChangeRole(targetUserId: string, role: string) {
    if (!overview) return;
    setNotice(null);
    try {
      await apiFetch(`/api/matters/${overview.matter.id}/members/${targetUserId}`, {
        method: "PATCH",
        body: JSON.stringify({ role }),
      });
      setNotice({ kind: "ok", text: "Member role updated." });
      await loadOverview();
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not update role.",
      });
    }
  }

  async function handleRevokeMember(member: MemberItem) {
    if (!overview) return;
    const confirmed = window.confirm(
      `Remove ${member.name}'s access to this case? Their open tabs and future requests will be blocked immediately.`
    );
    if (!confirmed) return;
    setNotice(null);
    try {
      await apiFetch(`/api/matters/${overview.matter.id}/members/${member.user_id}`, {
        method: "DELETE",
      });
      setNotice({ kind: "ok", text: `${member.name}'s access was revoked immediately.` });
      await loadOverview();
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not revoke member.",
      });
    }
  }

  async function handleExtractReviewTable() {
    if (!overview) return;
    setNotice(null);
    try {
      const res = await apiFetch<{ findings: ReviewFindingItem[] }>(
        `/api/matters/${overview.matter.id}/review-table/extract`,
        { method: "POST" }
      );
      setReviewFindings(res.findings);
      setNotice({ kind: "ok", text: "Review table refreshed from V1 source documents." });
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Extraction failed.",
      });
    }
  }

  async function handleSaveCorrection(e: FormEvent, findingId: string) {
    e.preventDefault();
    if (!overview || !correctionValue.trim()) return;
    setNotice(null);
    try {
      await apiFetch(
        `/api/matters/${overview.matter.id}/review-table/${findingId}/correction`,
        {
          method: "PATCH",
          body: JSON.stringify({
            corrected_value: correctionValue.trim(),
            note: correctionNote.trim(),
          }),
        }
      );
      setEditingFindingId(null);
      setCorrectionValue("");
      setCorrectionNote("");
      setNotice({
        kind: "ok",
        text: "Lawyer correction saved. Original values remain visible; this is NOT partner approval.",
      });
      await loadReviewTable(overview.matter.id);
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not save correction.",
      });
    }
  }

  async function handleToggleSourceUnavailable(srcRevId: string, makeUnavailable: boolean) {
    if (!overview) return;
    setNotice(null);
    try {
      await apiFetch(`/api/source-revisions/${srcRevId}/availability`, {
        method: "POST",
        body: JSON.stringify({ is_unavailable: makeUnavailable }),
      });
      await loadReviewTable(overview.matter.id);
      await loadOverview();
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not update source availability.",
      });
    }
  }

  async function handleSaveContext(e: FormEvent) {
    e.preventDefault();
    if (!overview || !ctxTitle.trim() || !ctxContent.trim()) return;
    setNotice(null);
    try {
      if (editingCtxId) {
        await apiFetch(`/api/matters/${overview.matter.id}/contexts/${editingCtxId}`, {
          method: "PATCH",
          body: JSON.stringify({
            title: ctxTitle.trim(),
            content: ctxContent.trim(),
            source_file_revision_id: ctxSourceRevId,
          }),
        });
        setNotice({
          kind: "ok",
          text: "Case context updated (version bumped — pending AI snapshots using the old version are now marked stale).",
        });
      } else {
        await apiFetch(`/api/matters/${overview.matter.id}/contexts`, {
          method: "POST",
          body: JSON.stringify({
            title: ctxTitle.trim(),
            content: ctxContent.trim(),
            source_file_revision_id: ctxSourceRevId || undefined,
          }),
        });
        setNotice({ kind: "ok", text: "Private case context saved." });
      }
      setEditingCtxId(null);
      setCtxTitle("");
      setCtxContent("");
      setCtxSourceRevId("");
      await loadAiContext(overview.matter.id);
    } catch (err) {
      setNotice({ kind: "error", text: err instanceof Error ? err.message : "Could not save context." });
    }
  }

  async function handleDeleteContext(ctxId: string) {
    if (!overview) return;
    if (!window.confirm("Delete this case instruction? Pending AI requests referencing it will be marked stale.")) return;
    try {
      await apiFetch(`/api/matters/${overview.matter.id}/contexts/${ctxId}`, { method: "DELETE" });
      setNotice({ kind: "ok", text: "Case context deleted." });
      await loadAiContext(overview.matter.id);
    } catch (err) {
      setNotice({ kind: "error", text: err instanceof Error ? err.message : "Delete failed." });
    }
  }

  async function handleTogglePolicy(pol: AIPolicyItem, field: "is_allowed" | "allow_case_context") {
    if (!overview) return;
    try {
      await apiFetch(`/api/matters/${overview.matter.id}/ai-policies/${pol.service_key}`, {
        method: "PATCH",
        body: JSON.stringify({
          is_allowed: field === "is_allowed" ? !pol.is_allowed : pol.is_allowed,
          allow_case_context:
            field === "allow_case_context" ? !pol.allow_case_context : pol.allow_case_context,
        }),
      });
      await loadAiContext(overview.matter.id);
      setNotice({ kind: "ok", text: `Updated AI egress policy for ${pol.service_key}.` });
    } catch (err) {
      setNotice({ kind: "error", text: err instanceof Error ? err.message : "Policy update failed." });
    }
  }

  async function handleCreateInvite(e: FormEvent) {
    e.preventDefault();
    if (!overview || !inviteEmail.trim()) return;
    setNotice(null);
    setCreatedInviteLink(null);
    try {
      const ttl = parseInt(inviteTtl, 10);
      const res = await apiFetch<{ invite_path: string; expires_at: string }>(
        `/api/matters/${overview.matter.id}/invitations`,
        {
          method: "POST",
          body: JSON.stringify({
            email: inviteEmail.trim(),
            role: inviteRole,
            expires_in_minutes: Number.isFinite(ttl) && ttl > 0 ? ttl : 60,
          }),
        }
      );
      const fullUrl = `${window.location.origin}${res.invite_path}`;
      setCreatedInviteLink(fullUrl);
      setInviteEmail("");
      setNotice({
        kind: "ok",
        text: `Single-use invitation created (expires ${new Date(res.expires_at).toLocaleString()}).`,
      });
      await loadInvitations(overview.matter.id, true);
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not create invitation.",
      });
    }
  }

  if (loading) {
    return (
      <main className="container">
        <p className="muted">Loading case...</p>
      </main>
    );
  }

  if (revoked || !overview) {
    return (
      <main className="container" style={{ maxWidth: 620, paddingTop: "3.5rem" }}>
        <section className="card">
          <span className="badge badge-danger">Access Unavailable</span>
          <h1 style={{ margin: "0.6rem 0 0.4rem", fontSize: "1.4rem" }}>
            You do not have access to this case
          </h1>
          <p className="muted">
            Your access may have been revoked or you are not assigned to this
            matter. Cached case data has been cleared from this tab.
          </p>
          <Link href="/" className="btn btn-primary">
            Return to Permitted Cases
          </Link>
        </section>
      </main>
    );
  }

  const perms = overview.permissions;

  return (
    <>
      <header className="topbar">
        <div className="topbar-inner">
          <div style={{ display: "flex", alignItems: "center", gap: "0.85rem", flexWrap: "wrap" }}>
            <Link href="/" aria-label="VAIDH Workspace Home">
              <BrandLogo tone="light" compact />
            </Link>
            <span style={{ color: "rgba(148,163,184,0.4)" }}>|</span>
            <Link href="/" className="btn btn-sm">
              ← Cases
            </Link>
            <strong style={{ fontSize: "0.98rem" }}>{overview.matter.name}</strong>
            <span className="mono muted">{overview.matter.code}</span>
            {overview.matter.is_restricted ? (
              <span className="badge badge-danger">Restricted</span>
            ) : null}
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
            <span className="badge badge-info">Role: {overview.my_role}</span>
            <span className="badge badge-ok">
              <span className="presence-dot" style={{ width: 6, height: 6 }} />
              Live Guard
            </span>
          </div>
        </div>
      </header>

      <main className="container">
        <p className="muted" style={{ marginTop: 0 }}>
          {overview.matter.firm_name} · Client: <strong>{overview.matter.client_name}</strong>
        </p>

        {notice ? (
          <div className={`alert ${notice.kind === "ok" ? "alert-ok" : "alert-error"}`}>
            {notice.text}
          </div>
        ) : null}

        <nav className="tabs" aria-label="Case sections">
          <button
            type="button"
            className={`tab ${tab === "docs" ? "active" : ""}`}
            onClick={() => setTab("docs")}
          >
            Documents &amp; Folders ({overview.documents.length})
          </button>
          <button
            type="button"
            className={`tab ${tab === "review" ? "active" : ""}`}
            onClick={() => setTab("review")}
          >
            Review Table ({reviewFindings.length})
          </button>
          <button
            type="button"
            className={`tab ${tab === "team" ? "active" : ""}`}
            onClick={() => setTab("team")}
          >
            Team &amp; Invitations ({overview.members.filter((m) => m.status === "active").length})
          </button>
          <button
            type="button"
            className={`tab ${tab === "branches" ? "active" : ""}`}
            onClick={() => setTab("branches")}
          >
            Branches &amp; Reviews ({overview.branches.length})
          </button>
          <button
            type="button"
            className={`tab ${tab === "ai_context" ? "active" : ""}`}
            onClick={() => setTab("ai_context")}
          >
            Context &amp; AI ({contexts.length})
          </button>
          {perms.can_view_audit ? (
            <button
              type="button"
              className={`tab ${tab === "activity" ? "active" : ""}`}
              onClick={() => setTab("activity")}
            >
              Recent Activity ({overview.recent_activity.length})
            </button>
          ) : null}
        </nav>

        {tab === "docs" ? (
          <div className="split-layout">
            <aside className="card" style={{ alignSelf: "start" }}>
              <h3>Folders</h3>
              <button
                type="button"
                className={`folder-item ${selectedFolderId === null ? "active" : ""}`}
                onClick={() => setSelectedFolderId(null)}
              >
                <span>All Case Documents</span>
                <span className="muted">{overview.documents.length}</span>
              </button>
              {orderedFolders.map(({ folder, depth }) => (
                <div
                  key={folder.id}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    paddingLeft: `${depth * 0.85}rem`,
                  }}
                >
                  <button
                    type="button"
                    className={`folder-item ${selectedFolderId === folder.id ? "active" : ""}`}
                    onClick={() => setSelectedFolderId(folder.id)}
                    style={{ flex: 1 }}
                  >
                    <span>📁 {folder.name}</span>
                  </button>
                  {perms.can_manage_folders ? (
                    <button
                      type="button"
                      className="btn btn-sm"
                      title="Rename folder"
                      onClick={() => void handleRenameFolder(folder)}
                      style={{ padding: "0.15rem 0.4rem", fontSize: "0.7rem" }}
                    >
                      Edit
                    </button>
                  ) : null}
                </div>
              ))}

              {perms.can_manage_folders ? (
                <form onSubmit={handleCreateFolder} style={{ marginTop: "0.9rem" }}>
                  <div className="field" style={{ marginBottom: "0.45rem" }}>
                    <label htmlFor="new-folder">
                      {selectedFolderId ? "New subfolder" : "New root folder"}
                    </label>
                    <input
                      id="new-folder"
                      className="input"
                      placeholder="Folder name"
                      value={newFolderName}
                      onChange={(e) => setNewFolderName(e.target.value)}
                    />
                  </div>
                  <button type="submit" className="btn btn-sm" style={{ width: "100%" }}>
                    + Create Folder
                  </button>
                </form>
              ) : null}
            </aside>

            <section style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
              <div className="card">
                <form onSubmit={handleCaseSearch} style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
                  <input
                    className="input"
                    style={{ flex: 1, minWidth: 180 }}
                    placeholder="Search within this case only..."
                    value={searchQ}
                    onChange={(e) => setSearchQ(e.target.value)}
                  />
                  <button type="submit" className="btn btn-primary btn-sm">
                    Search Case
                  </button>
                  {searchHits !== null ? (
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => {
                        setSearchQ("");
                        setSearchHits(null);
                      }}
                    >
                      Clear
                    </button>
                  ) : null}
                </form>

                {searchHits !== null ? (
                  <div style={{ marginTop: "0.75rem" }}>
                    <p className="muted" style={{ margin: "0 0 0.45rem" }}>
                      {searchHits.length} match(es) in {overview.matter.code}:
                    </p>
                    {searchHits.map((hit) => (
                      <div key={hit.document_id} className="alert" style={{ marginBottom: "0.4rem" }}>
                        <div style={{ display: "flex", justifyContent: "space-between", gap: "0.5rem" }}>
                          <strong>{hit.title}</strong>
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => void handlePreview(hit.document_id)}
                          >
                            Preview
                          </button>
                        </div>
                        <div className="muted">{hit.snippet}</div>
                      </div>
                    ))}
                  </div>
                ) : null}
              </div>

              {perms.can_upload ? (
                <div className="card">
                  <h3>Upload Private File (Encrypted at Rest)</h3>
                  <form
                    onSubmit={handleUpload}
                    style={{ display: "flex", gap: "0.6rem", flexWrap: "wrap", alignItems: "center" }}
                  >
                    <input
                      type="file"
                      accept=".pdf,.docx,.txt,.md"
                      onChange={(e) => setUploadFile(e.target.files?.[0] ?? null)}
                      required
                    />
                    <input
                      className="input"
                      style={{ maxWidth: 220 }}
                      placeholder="Optional title"
                      value={uploadTitle}
                      onChange={(e) => setUploadTitle(e.target.value)}
                    />
                    <button type="submit" className="btn btn-primary btn-sm" disabled={uploading}>
                      {uploading ? "Encrypting..." : "Upload"}
                    </button>
                  </form>
                  <p className="muted" style={{ margin: "0.4rem 0 0", fontSize: "0.76rem" }}>
                    Allowed: .pdf, .docx, .txt, .md (max 25 MB). Originals are stored with Fernet authenticated encryption.
                  </p>
                </div>
              ) : null}

              <div className="card">
                <h2>
                  {selectedFolderId
                    ? `Folder: ${overview.folders.find((f) => f.id === selectedFolderId)?.name ?? ""}`
                    : "All Case Documents"}
                </h2>
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Document</th>
                        <th>Type / Rev</th>
                        <th>Size</th>
                        <th>Folder</th>
                        <th>Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {visibleDocuments.length === 0 ? (
                        <tr>
                          <td colSpan={5} className="muted">
                            No documents in this folder.
                          </td>
                        </tr>
                      ) : (
                        visibleDocuments.map((doc) => (
                          <tr key={doc.id}>
                            <td>
                              <div style={{ fontWeight: 600 }}>{doc.title}</div>
                              <div className="muted mono" style={{ fontSize: "0.74rem" }}>
                                {doc.original_filename ?? doc.id}
                              </div>
                            </td>
                            <td>
                              <span className="badge badge-info">{doc.doc_kind}</span>{" "}
                              {doc.revision_number ? (
                                <span className="muted">v{doc.revision_number}</span>
                              ) : null}
                            </td>
                            <td className="muted">{formatBytes(doc.size_bytes)}</td>
                            <td>
                              {perms.can_rename_move ? (
                                <select
                                  className="select"
                                  style={{ minWidth: 120, padding: "0.28rem 0.45rem", fontSize: "0.78rem" }}
                                  value={doc.folder_id ?? ""}
                                  onChange={(e) => void handleMoveDoc(doc, e.target.value)}
                                >
                                  <option value="">Root</option>
                                  {orderedFolders.map(({ folder, depth }) => (
                                    <option key={folder.id} value={folder.id}>
                                      {"— ".repeat(depth)}
                                      {folder.name}
                                    </option>
                                  ))}
                                </select>
                              ) : (
                                <span className="muted">
                                  {overview.folders.find((f) => f.id === doc.folder_id)?.name ?? "Root"}
                                </span>
                              )}
                            </td>
                            <td>
                              <div style={{ display: "flex", gap: "0.35rem", flexWrap: "wrap" }}>
                                {doc.default_branch_id ? (
                                  <Link
                                    href={`/documents/${doc.id}/editor`}
                                    className="btn btn-primary btn-sm"
                                  >
                                    Open Editor
                                  </Link>
                                ) : null}
                                <button
                                  type="button"
                                  className="btn btn-sm"
                                  onClick={() => void handlePreview(doc.id)}
                                >
                                  Preview
                                </button>
                                <button
                                  type="button"
                                  className="btn btn-sm"
                                  onClick={() => void handleDownload(doc)}
                                >
                                  Download
                                </button>
                                {perms.can_rename_move ? (
                                  <button
                                    type="button"
                                    className="btn btn-sm"
                                    onClick={() => void handleRenameDoc(doc)}
                                  >
                                    Rename
                                  </button>
                                ) : null}
                              </div>
                            </td>
                          </tr>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            </section>
          </div>
        ) : null}

        {tab === "review" ? (
          <section className="card">
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                gap: "1rem",
                flexWrap: "wrap",
                marginBottom: "0.75rem",
              }}
            >
              <div>
                <h2 style={{ marginBottom: "0.2rem" }}>Evidence-Linked Review Table</h2>
                <p className="muted" style={{ margin: 0 }}>
                  Original extracted values stay pinned to their exact source revision. A lawyer
                  correction is <strong>never</strong> partner approval.
                </p>
              </div>
              {perms.can_edit ? (
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => void handleExtractReviewTable()}
                >
                  Re-extract from V1 Sources
                </button>
              ) : null}
            </div>

            {reviewFindings.length === 0 ? (
              <div className="alert">
                No extracted findings yet for this case. Click{" "}
                <strong>Re-extract from V1 Sources</strong> to scan agreement and commercial terms.
              </div>
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th style={{ width: 150 }}>Detail</th>
                      <th>Values Found &amp; Pinned Sources</th>
                      <th style={{ width: 220 }}>Review Status &amp; Correction</th>
                    </tr>
                  </thead>
                  <tbody>
                    {reviewFindings.map((f) => {
                      const primaryDocId =
                        overview.documents.find((d) => d.default_branch_id)?.id ??
                        overview.documents[0]?.id;
                      return (
                        <tr key={f.id}>
                          <td style={{ verticalAlign: "top", fontWeight: 700 }}>{f.label}</td>
                          <td style={{ verticalAlign: "top" }}>
                            {f.sources.length === 0 ? (
                              <span className="muted">Unknown — no source values recorded.</span>
                            ) : (
                              <div style={{ display: "flex", flexDirection: "column", gap: "0.6rem" }}>
                                {f.sources.map((s) => (
                                  <div
                                    key={s.id}
                                    style={{
                                      borderLeft: "3px solid var(--border)",
                                      paddingLeft: "0.65rem",
                                    }}
                                  >
                                    <div style={{ display: "flex", gap: "0.4rem", alignItems: "center", flexWrap: "wrap" }}>
                                      <strong>{s.source_label}:</strong>{" "}
                                      <span>{s.display_value}</span>
                                      <span
                                        className={`badge ${
                                          s.source_status === "current"
                                            ? "badge-ok"
                                            : s.source_status === "older_version"
                                            ? "badge-warn"
                                            : "badge-danger"
                                        }`}
                                      >
                                        {s.source_status_label}
                                      </span>
                                    </div>
                                    <div className="muted" style={{ fontSize: "0.78rem", marginTop: "0.15rem" }}>
                                      “{s.quote_text}”
                                    </div>
                                    <div style={{ display: "flex", gap: "0.4rem", marginTop: "0.25rem", flexWrap: "wrap" }}>
                                      {primaryDocId && s.source_file_revision_id && s.source_status !== "unavailable" ? (
                                        <Link
                                          href={`/documents/${primaryDocId}/editor?sourceRev=${encodeURIComponent(
                                            s.source_file_revision_id
                                          )}&quote=${encodeURIComponent(s.quote_text)}`}
                                          className="btn btn-sm"
                                        >
                                          Open Exact Source (v{s.revision_number})
                                        </Link>
                                      ) : null}
                                      {perms.can_manage_members && s.source_file_revision_id ? (
                                        <button
                                          type="button"
                                          className="btn btn-sm"
                                          onClick={() =>
                                            void handleToggleSourceUnavailable(
                                              s.source_file_revision_id!,
                                              s.source_status !== "unavailable"
                                            )
                                          }
                                        >
                                          {s.source_status === "unavailable"
                                            ? "Restore Source"
                                            : "Mark Unavailable"}
                                        </button>
                                      ) : null}
                                    </div>
                                  </div>
                                ))}
                              </div>
                            )}
                          </td>
                          <td style={{ verticalAlign: "top" }}>
                            <span
                              className={`badge ${
                                f.review_status === "conflict"
                                  ? "badge-danger"
                                  : f.review_status === "unknown"
                                  ? "badge-warn"
                                  : "badge-ok"
                              }`}
                            >
                              {f.review_status_label}
                            </span>

                            {f.lawyer_corrected_value ? (
                              <div className="alert alert-warn" style={{ marginTop: "0.55rem", marginBottom: "0.4rem", padding: "0.45rem 0.6rem" }}>
                                <div style={{ fontSize: "0.8rem" }}>
                                  <strong>Lawyer correction:</strong> {f.lawyer_corrected_value}
                                </div>
                                {f.lawyer_correction_note ? (
                                  <div className="muted" style={{ fontSize: "0.74rem" }}>
                                    {f.lawyer_correction_note}
                                  </div>
                                ) : null}
                                <div className="muted" style={{ fontSize: "0.72rem", marginTop: "0.15rem" }}>
                                  By {f.corrected_by_name ?? "Lawyer"} ·{" "}
                                  <strong>
                                    {f.is_partner_approved ? "Partner approved" : "NOT partner approved"}
                                  </strong>
                                </div>
                              </div>
                            ) : null}

                            {perms.can_edit ? (
                              editingFindingId === f.id ? (
                                <form
                                  onSubmit={(e) => void handleSaveCorrection(e, f.id)}
                                  style={{ marginTop: "0.5rem" }}
                                >
                                  <input
                                    className="input"
                                    style={{ marginBottom: "0.35rem" }}
                                    placeholder="e.g., INR 4,000,000"
                                    value={correctionValue}
                                    onChange={(e) => setCorrectionValue(e.target.value)}
                                    required
                                  />
                                  <input
                                    className="input"
                                    style={{ marginBottom: "0.35rem" }}
                                    placeholder="Reason / note"
                                    value={correctionNote}
                                    onChange={(e) => setCorrectionNote(e.target.value)}
                                  />
                                  <div style={{ display: "flex", gap: "0.35rem" }}>
                                    <button type="submit" className="btn btn-primary btn-sm">
                                      Save
                                    </button>
                                    <button
                                      type="button"
                                      className="btn btn-sm"
                                      onClick={() => setEditingFindingId(null)}
                                    >
                                      Cancel
                                    </button>
                                  </div>
                                </form>
                              ) : (
                                <div style={{ marginTop: "0.5rem" }}>
                                  <button
                                    type="button"
                                    className="btn btn-sm"
                                    onClick={() => {
                                      setEditingFindingId(f.id);
                                      setCorrectionValue(f.lawyer_corrected_value ?? "");
                                      setCorrectionNote(f.lawyer_correction_note ?? "");
                                    }}
                                  >
                                    {f.lawyer_corrected_value ? "Edit Correction" : "Enter Correction"}
                                  </button>
                                </div>
                              )
                            ) : null}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        ) : null}

        {tab === "team" ? (
          <div style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
            <div className="alert alert-warn" style={{ marginBottom: 0 }}>
              <strong>Access control limit:</strong> {overview.access_limit_notice}
            </div>

            <section className="card">
              <h2>Case Team Members</h2>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Name</th>
                      <th>Email</th>
                      <th>Role</th>
                      <th>Status</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {overview.members.map((m) => (
                      <tr key={m.user_id}>
                        <td style={{ fontWeight: 600 }}>{m.name}</td>
                        <td className="mono muted">{m.email}</td>
                        <td>
                          {perms.can_manage_members && m.status === "active" ? (
                            <select
                              className="select"
                              style={{ maxWidth: 165, padding: "0.28rem 0.45rem", fontSize: "0.8rem" }}
                              value={m.role}
                              onChange={(e) => void handleChangeRole(m.user_id, e.target.value)}
                            >
                              <option value="partner">partner</option>
                              <option value="editor">editor</option>
                              <option value="invited_reviewer">invited_reviewer</option>
                            </select>
                          ) : (
                            <span className="badge badge-info">{m.role}</span>
                          )}
                        </td>
                        <td>
                          <span
                            className={`badge ${
                              m.status === "active" ? "badge-ok" : "badge-danger"
                            }`}
                          >
                            {m.status}
                          </span>
                        </td>
                        <td>
                          {perms.can_manage_members &&
                          m.status === "active" &&
                          m.user_id !== myUserId ? (
                            <button
                              type="button"
                              className="btn btn-danger btn-sm"
                              onClick={() => void handleRevokeMember(m)}
                            >
                              Revoke Access
                            </button>
                          ) : (
                            <span className="muted">-</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>

            {perms.can_invite ? (
              <section className="card">
                <h2>Create Single-Use Expiring Invitation</h2>
                <form
                  onSubmit={handleCreateInvite}
                  style={{ display: "flex", gap: "0.6rem", flexWrap: "wrap", alignItems: "end" }}
                >
                  <div className="field" style={{ flex: 1, minWidth: 220, marginBottom: 0 }}>
                    <label htmlFor="inv-email">Invitee Email</label>
                    <input
                      id="inv-email"
                      type="email"
                      className="input"
                      placeholder="specialist@outside.example"
                      value={inviteEmail}
                      onChange={(e) => setInviteEmail(e.target.value)}
                      required
                    />
                  </div>
                  <div className="field" style={{ width: 170, marginBottom: 0 }}>
                    <label htmlFor="inv-role">Role</label>
                    <select
                      id="inv-role"
                      className="select"
                      value={inviteRole}
                      onChange={(e) => setInviteRole(e.target.value)}
                    >
                      <option value="invited_reviewer">invited_reviewer</option>
                      <option value="editor">editor</option>
                      <option value="partner">partner</option>
                    </select>
                  </div>
                  <div className="field" style={{ width: 140, marginBottom: 0 }}>
                    <label htmlFor="inv-ttl">Expires (min)</label>
                    <input
                      id="inv-ttl"
                      type="number"
                      min={1}
                      className="input"
                      value={inviteTtl}
                      onChange={(e) => setInviteTtl(e.target.value)}
                    />
                  </div>
                  <button type="submit" className="btn btn-primary">
                    Generate Link
                  </button>
                </form>

                {createdInviteLink ? (
                  <div className="alert alert-ok" style={{ marginTop: "0.85rem", marginBottom: 0 }}>
                    <div style={{ fontWeight: 600 }}>Copy this single-use link (shown once):</div>
                    <div className="mono" style={{ wordBreak: "break-all", marginTop: "0.25rem" }}>
                      {createdInviteLink}
                    </div>
                  </div>
                ) : null}

                {invitations.length > 0 ? (
                  <div className="table-wrap" style={{ marginTop: "1rem" }}>
                    <table>
                      <thead>
                        <tr>
                          <th>Email</th>
                          <th>Role</th>
                          <th>Status</th>
                          <th>Expires</th>
                        </tr>
                      </thead>
                      <tbody>
                        {invitations.map((inv) => (
                          <tr key={inv.id}>
                            <td className="mono">{inv.email}</td>
                            <td>{inv.role}</td>
                            <td>
                              <span
                                className={`badge ${
                                  inv.status === "pending"
                                    ? "badge-warn"
                                    : inv.status === "accepted"
                                    ? "badge-ok"
                                    : "badge-danger"
                                }`}
                              >
                                {inv.status}
                              </span>
                            </td>
                            <td className="muted">
                              {new Date(inv.expires_at).toLocaleString()}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : null}
              </section>
            ) : null}
          </div>
        ) : null}

        {tab === "branches" ? (
          <section className="card">
            <h2>Branches &amp; Review Requests</h2>
            <p className="muted" style={{ marginTop: 0 }}>
              Open a branch directly in the editor or launch the Review &amp; 3-Way Merge Console.
            </p>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Document</th>
                    <th>Branch</th>
                    <th>Status</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {overview.branches.length === 0 ? (
                    <tr>
                      <td colSpan={4} className="muted">
                        No editable branches yet.
                      </td>
                    </tr>
                  ) : (
                    overview.branches.map((b) => (
                      <tr key={b.id}>
                        <td>{b.document_title}</td>
                        <td className="mono">{b.name}</td>
                        <td>
                          <span className="badge badge-ok">{b.status}</span>
                        </td>
                        <td>
                          <div style={{ display: "flex", gap: "0.35rem", flexWrap: "wrap" }}>
                            <Link
                              href={`/documents/${b.document_id}/editor?branch=${encodeURIComponent(b.id)}`}
                              className="btn btn-sm"
                            >
                              Open Editor
                            </Link>
                            <Link
                              href={`/documents/${b.document_id}/reviews`}
                              className="btn btn-primary btn-sm"
                            >
                              Reviews &amp; Merge
                            </Link>
                          </div>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </section>
        ) : null}

        {tab === "ai_context" ? (
          <div style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
            <section className="card">
              <h2>AI Service Egress Policy</h2>
              <p className="muted" style={{ marginTop: 0 }}>
                Controls which AI services may receive this case&apos;s documents or private instructions.
                External LLMs are <strong>blocked by default</strong>.
              </p>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Service</th>
                      <th>Service Allowed</th>
                      <th>Case Context Allowed</th>
                    </tr>
                  </thead>
                  <tbody>
                    {aiPolicies.map((pol) => (
                      <tr key={pol.service_key}>
                        <td className="mono">{pol.service_key}</td>
                        <td>
                          {perms.can_manage_members ? (
                            <button
                              type="button"
                              className={`btn btn-sm ${pol.is_allowed ? "btn-primary" : "btn-danger"}`}
                              onClick={() => void handleTogglePolicy(pol, "is_allowed")}
                            >
                              {pol.is_allowed ? "Allowed" : "Blocked"}
                            </button>
                          ) : (
                            <span className={`badge ${pol.is_allowed ? "badge-ok" : "badge-danger"}`}>
                              {pol.is_allowed ? "Allowed" : "Blocked"}
                            </span>
                          )}
                        </td>
                        <td>
                          {perms.can_manage_members ? (
                            <button
                              type="button"
                              className={`btn btn-sm ${pol.allow_case_context ? "btn-primary" : "btn-danger"}`}
                              onClick={() => void handleTogglePolicy(pol, "allow_case_context")}
                            >
                              {pol.allow_case_context ? "Allowed" : "Blocked"}
                            </button>
                          ) : (
                            <span className={`badge ${pol.allow_case_context ? "badge-ok" : "badge-danger"}`}>
                              {pol.allow_case_context ? "Allowed" : "Blocked"}
                            </span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>

            <section className="card">
              <h2>Private Case Context &amp; Instructions</h2>
              <p className="muted" style={{ marginTop: 0 }}>
                Strictly isolated to <strong>{overview.matter.code}</strong>. Editing or deleting an
                instruction bumps its version so pending AI proposals referencing it are marked stale.
              </p>

              {perms.can_edit ? (
                <form
                  onSubmit={handleSaveContext}
                  style={{ marginBottom: "1rem", paddingBottom: "0.85rem", borderBottom: "1px solid var(--border)" }}
                >
                  <div className="field">
                    <label htmlFor="ctx-title">Instruction title</label>
                    <input
                      id="ctx-title"
                      className="input"
                      placeholder="e.g., Client drafting instruction"
                      value={ctxTitle}
                      onChange={(e) => setCtxTitle(e.target.value)}
                      required
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="ctx-content">Private instruction content</label>
                    <textarea
                      id="ctx-content"
                      className="input"
                      rows={3}
                      placeholder="Exact client guidance kept inside this case..."
                      value={ctxContent}
                      onChange={(e) => setCtxContent(e.target.value)}
                      required
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="ctx-source">Linked source document (optional)</label>
                    <select
                      id="ctx-source"
                      className="select"
                      value={ctxSourceRevId}
                      onChange={(e) => setCtxSourceRevId(e.target.value)}
                    >
                      <option value="">None</option>
                      {overview.documents
                        .filter((d) => d.current_source_revision_id)
                        .map((d) => (
                          <option key={d.id} value={d.current_source_revision_id!}>
                            {d.title} ({d.original_filename})
                          </option>
                        ))}
                    </select>
                  </div>
                  <div style={{ display: "flex", gap: "0.45rem" }}>
                    <button type="submit" className="btn btn-primary btn-sm">
                      {editingCtxId ? "Update Context" : "Add Context"}
                    </button>
                    {editingCtxId ? (
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => {
                          setEditingCtxId(null);
                          setCtxTitle("");
                          setCtxContent("");
                          setCtxSourceRevId("");
                        }}
                      >
                        Cancel
                      </button>
                    ) : null}
                  </div>
                </form>
              ) : null}

              {contexts.length === 0 ? (
                <p className="muted">No private instructions added to this case.</p>
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: "0.65rem" }}>
                  {contexts.map((c) => (
                    <div key={c.id} className="comment-card">
                      <div style={{ display: "flex", justifyContent: "space-between", gap: "0.5rem", flexWrap: "wrap" }}>
                        <strong>{c.title}</strong>
                        <span className="badge badge-info">v{c.version}</span>
                      </div>
                      <p style={{ margin: "0.3rem 0", fontSize: "0.86rem" }}>{c.content}</p>
                      <div className="muted" style={{ fontSize: "0.74rem" }}>
                        {c.source_label ? `Source: ${c.source_label} · ` : ""}
                        By {c.created_by_name}
                      </div>
                      {perms.can_edit ? (
                        <div style={{ display: "flex", gap: "0.35rem", marginTop: "0.45rem" }}>
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => {
                              setEditingCtxId(c.id);
                              setCtxTitle(c.title);
                              setCtxContent(c.content);
                              setCtxSourceRevId(c.source_file_revision_id ?? "");
                            }}
                          >
                            Edit
                          </button>
                          <button
                            type="button"
                            className="btn btn-danger btn-sm"
                            onClick={() => void handleDeleteContext(c.id)}
                          >
                            Delete
                          </button>
                        </div>
                      ) : null}
                    </div>
                  ))}
                </div>
              )}
            </section>
          </div>
        ) : null}

        {tab === "activity" ? (
          <section className="card">
            <h2>Recent Activity (Sanitized Audit Log)</h2>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Actor</th>
                    <th>Action</th>
                    <th>Target</th>
                  </tr>
                </thead>
                <tbody>
                  {overview.recent_activity.length === 0 ? (
                    <tr>
                      <td colSpan={4} className="muted">
                        No activity recorded yet.
                      </td>
                    </tr>
                  ) : (
                    overview.recent_activity.map((ev) => (
                      <tr key={ev.id}>
                        <td className="muted" style={{ whiteSpace: "nowrap" }}>
                          {new Date(ev.created_at).toLocaleString()}
                        </td>
                        <td>{ev.actor_name}</td>
                        <td className="mono">{ev.action}</td>
                        <td className="muted">{ev.entity_type}</td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </section>
        ) : null}
      </main>

      {preview ? (
        <div
          className="modal-backdrop"
          onClick={() => {
            if (preview.pdfUrl) URL.revokeObjectURL(preview.pdfUrl);
            setPreview(null);
          }}
        >
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <div>
                <h3 style={{ margin: 0 }}>{preview.title}</h3>
                <div className="muted mono" style={{ fontSize: "0.76rem" }}>
                  {preview.original_filename} · v{preview.revision_number} · {preview.status_label}
                </div>
              </div>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => {
                  if (preview.pdfUrl) URL.revokeObjectURL(preview.pdfUrl);
                  setPreview(null);
                }}
              >
                Close
              </button>
            </div>
            <div className="modal-body">
              {preview.pdfUrl ? (
                <iframe
                  src={preview.pdfUrl}
                  title={preview.title}
                  style={{ width: "100%", height: "68vh", border: "1px solid var(--border)", borderRadius: 8 }}
                />
              ) : (
                <pre
                  style={{
                    whiteSpace: "pre-wrap",
                    fontFamily: "inherit",
                    margin: 0,
                    lineHeight: 1.65,
                  }}
                >
                  {preview.extracted_text || "(No text content extracted.)"}
                </pre>
              )}
            </div>
          </div>
        </div>
      ) : null}
    </>
  );
}
