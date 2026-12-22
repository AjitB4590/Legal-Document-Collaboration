"use client";

import { FormEvent, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import AIAssistantPanel from "@/components/AIAssistantPanel";
import { BrandLogo, UserAvatar } from "@/components/BrandLogo";
import RichEditor from "@/components/RichEditor";
import {
  ApiError,
  apiFetch,
  apiFetchBlob,
  clearStoredSession,
  getStoredToken,
} from "@/lib/api";
import { WS_BASE_URL } from "@/lib/config";
import type { CanonicalContentJson } from "@/lib/editorBlocks";

interface CommentItem {
  id: string;
  anchor_block_id: string | null;
  anchor_quote: string;
  anchor_status: string;
  source_file_revision_id: string | null;
  source_label: string | null;
  source_status: string | null;
  body: string;
  status: string;
  author_name: string;
  resolved_by_name: string | null;
  created_at: string;
}

interface SourceRefOption {
  id: string;
  document_id: string;
  document_title: string;
  revision_number: number;
  original_filename: string;
  mime_type: string;
  status: string;
  status_label: string;
}

interface PresenceUser {
  user_id: string;
  name: string;
  role: string;
}

interface ConflictItem {
  id: string;
  block_id: string;
  incoming_user_name: string;
  incoming_text: string;
  current_text: string;
  base_text?: string;
  status: string;
  created_at: string;
}

interface PendingOp {
  operation_id: string;
  base_revision_id: string;
  content_json: CanonicalContentJson;
  change_note: string;
  client_sent_at_ms: number;
}

interface EditorPayload {
  document: {
    id: string;
    matter_id: string;
    matter_code: string;
    matter_name: string;
    title: string;
    source_code: string | null;
    doc_kind: string;
  };
  branch: {
    id: string;
    name: string;
    is_default: boolean;
    status: string;
  };
  revision: {
    id: string;
    version_number: number;
    content_json: CanonicalContentJson;
    content_sha256: string;
    change_note: string;
    created_at: string;
  };
  permissions: Record<string, boolean>;
  my_role: string;
  document_source_revisions: Array<{
    id: string;
    revision_number: number;
    original_filename: string;
    status: string;
    status_label: string;
    is_archived: boolean;
    is_unavailable: boolean;
  }>;
  matter_sources: SourceRefOption[];
  comments: CommentItem[];
  format_limitations: string;
}

interface SourcePreviewData {
  document_id: string;
  title: string;
  source_revision_id: string;
  revision_number: number;
  original_filename: string;
  mime_type: string;
  status_label: string;
  extracted_text: string;
  pdfUrl?: string;
}

interface RevisionSummary {
  id: string;
  version_number: number;
  parent_revision_id: string | null;
  second_parent_revision_id: string | null;
  restored_from_revision_id: string | null;
  change_note: string;
  origin: string;
  author_name: string;
  created_at: string;
}

interface BranchOption {
  id: string;
  name: string;
  is_default: boolean;
  head_version_number: number;
}

interface DiffItem {
  block_id: string;
  status: string;
  from_text: string;
  to_text: string;
}

function makeOpId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `op-${crypto.randomUUID()}`;
  }
  return `op-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
}

function queueStorageKey(docId: string, branchId: string): string {
  return `vaidh_offline_queue:${docId}:${branchId}`;
}

function readOfflineQueue(docId: string, branchId: string): PendingOp[] {
  if (typeof window === "undefined") return [];
  try {
    const raw = window.sessionStorage.getItem(queueStorageKey(docId, branchId));
    if (!raw) return [];
    const parsed = JSON.parse(raw) as PendingOp[];
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function writeOfflineQueue(docId: string, branchId: string, ops: PendingOp[]): void {
  if (typeof window === "undefined") return;
  if (ops.length === 0) {
    window.sessionStorage.removeItem(queueStorageKey(docId, branchId));
  } else {
    window.sessionStorage.setItem(queueStorageKey(docId, branchId), JSON.stringify(ops));
  }
}

function renderHighlightedText(text: string, quote: string) {
  const q = quote.trim();
  if (!q) return text;
  const idx = text.toLowerCase().indexOf(q.toLowerCase());
  if (idx === -1) return text;
  return (
    <>
      {text.slice(0, idx)}
      <mark className="source-highlight">{text.slice(idx, idx + q.length)}</mark>
      {text.slice(idx + q.length)}
    </>
  );
}

function EditorContentPage() {
  const params = useParams<{ documentId: string }>();
  const searchParams = useSearchParams();
  const router = useRouter();
  const documentId = params?.documentId ?? "";
  const queryBranchId = searchParams.get("branch") ?? "";
  const querySourceRev = searchParams.get("sourceRev") ?? "";
  const queryQuote = searchParams.get("quote") ?? "";

  const [state, setState] = useState<EditorPayload | null>(null);
  const [branches, setBranches] = useState<BranchOption[]>([]);
  const [activeBranchId, setActiveBranchId] = useState<string>(queryBranchId);
  const [newBranchName, setNewBranchName] = useState("");
  const [showNewBranch, setShowNewBranch] = useState(false);
  const [diffFromId, setDiffFromId] = useState("");
  const [diffItems, setDiffItems] = useState<DiffItem[] | null>(null);
  const [content, setContent] = useState<CanonicalContentJson | null>(null);
  const [revisionKey, setRevisionKey] = useState("init");
  const [saveStatus, setSaveStatus] = useState<
    "saved" | "dirty" | "saving" | "offline" | "conflict" | "error"
  >("saved");
  const [versionNum, setVersionNum] = useState(1);
  const [comments, setComments] = useState<CommentItem[]>([]);
  const [revisions, setRevisions] = useState<RevisionSummary[]>([]);

  // Phase 3: real-time presence, offline queue, conflicts, latency
  const [wsConnected, setWsConnected] = useState(false);
  const [simulatedOffline, setSimulatedOffline] = useState(false);
  const [browserOnline, setBrowserOnline] = useState(true);
  const [presence, setPresence] = useState<PresenceUser[]>([]);
  const [pendingOps, setPendingOps] = useState<PendingOp[]>([]);
  const [conflicts, setConflicts] = useState<ConflictItem[]>([]);
  const [customMergeText, setCustomMergeText] = useState<Record<string, string>>({});
  const [resolveNotes, setResolveNotes] = useState<Record<string, string>>({});
  const [lastLatencyMs, setLastLatencyMs] = useState<number | null>(null);
  const [revokedUnsentText, setRevokedUnsentText] = useState<string | null>(null);

  const [rightTab, setRightTab] = useState<"source" | "comments" | "ai" | "history">("source");
  const [aiBlockId, setAiBlockId] = useState<string | null>(null);
  const [aiText, setAiText] = useState("");
  const [selectedSourceKey, setSelectedSourceKey] = useState<string>("");
  const [sourcePreview, setSourcePreview] = useState<SourcePreviewData | null>(null);
  const [sourceError, setSourceError] = useState<string | null>(null);
  const [highlightQuote, setHighlightQuote] = useState(queryQuote);

  const [commentBlockId, setCommentBlockId] = useState<string | null>(null);
  const [commentQuote, setCommentQuote] = useState("");
  const [commentBody, setCommentBody] = useState("");
  const [highlightedBlockId, setHighlightedBlockId] = useState<string | null>(null);

  const [replacementFile, setReplacementFile] = useState<File | null>(null);
  const [appendV2ToReview, setAppendV2ToReview] = useState(false);

  const [notice, setNotice] = useState<{ kind: "ok" | "error" | "warn"; text: string } | null>(null);
  const [loading, setLoading] = useState(true);
  const [denied, setDenied] = useState(false);

  const autosaveTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const latestContentRef = useRef<CanonicalContentJson | null>(null);
  const branchIdRef = useRef<string | null>(null);
  const headRevIdRef = useRef<string | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const isOfflineRef = useRef(false);
  const myUserIdRef = useRef<string | null>(null);
  const syncingRef = useRef(false);

  const isEffectivelyOffline = simulatedOffline || !browserOnline;
  useEffect(() => {
    isOfflineRef.current = isEffectivelyOffline;
  }, [isEffectivelyOffline]);

  const loadSourcePreview = useCallback(async (docId: string, srcRevId: string) => {
    setSourceError(null);
    setSourcePreview((prev) => {
      if (prev?.pdfUrl) URL.revokeObjectURL(prev.pdfUrl);
      return null;
    });
    try {
      const meta = await apiFetch<SourcePreviewData>(
        `/api/documents/${docId}/preview?revision_id=${encodeURIComponent(srcRevId)}`
      );
      if (meta.mime_type === "application/pdf") {
        const { blob } = await apiFetchBlob(
          `/api/documents/${docId}/preview?revision_id=${encodeURIComponent(srcRevId)}&raw=true`
        );
        setSourcePreview({ ...meta, pdfUrl: URL.createObjectURL(blob) });
      } else {
        setSourcePreview(meta);
      }
    } catch (err) {
      setSourceError(err instanceof Error ? err.message : "Source unavailable.");
    }
  }, []);

  const loadRevisions = useCallback(async (docId: string, bId: string) => {
    try {
      const res = await apiFetch<{ revisions: RevisionSummary[] }>(
        `/api/documents/${docId}/revisions?branch_id=${encodeURIComponent(bId)}`
      );
      setRevisions(res.revisions);
    } catch {
      setRevisions([]);
    }
  }, []);

  const loadConflicts = useCallback(async (docId: string, bId: string) => {
    try {
      const res = await apiFetch<{ conflicts: ConflictItem[] }>(
        `/api/documents/${docId}/conflicts?branch_id=${encodeURIComponent(bId)}`
      );
      const open = res.conflicts.filter((c) => c.status === "open");
      setConflicts(open);
    } catch {
      setConflicts([]);
    }
  }, []);

  const handleRevokedLockout = useCallback(
    (unsentSummary?: string) => {
      const bId = branchIdRef.current;
      if (bId) {
        const queued = readOfflineQueue(documentId, bId);
        if (!unsentSummary && queued.length > 0) {
          const last = queued[queued.length - 1];
          unsentSummary = last.content_json.blocks.map((b) => b.text).join("\n\n");
        }
        writeOfflineQueue(documentId, bId, []);
      }
      if (wsRef.current) {
        try {
          wsRef.current.close();
        } catch {
          // ignore
        }
        wsRef.current = null;
      }
      setWsConnected(false);
      setPendingOps([]);
      setState(null);
      setContent(null);
      setPresence([]);
      setRevokedUnsentText(unsentSummary ?? null);
      setDenied(true);
    },
    [documentId]
  );

  const loadEditor = useCallback(async () => {
    if (!documentId) return;
    setLoading(true);
    try {
      const qs = activeBranchId ? `?branch_id=${encodeURIComponent(activeBranchId)}` : "";
      const [me, data, br] = await Promise.all([
        apiFetch<{ id: string }>("/api/auth/me"),
        apiFetch<EditorPayload>(`/api/documents/${documentId}/editor${qs}`),
        apiFetch<{ branches: BranchOption[] }>(`/api/documents/${documentId}/branches`),
      ]);
      myUserIdRef.current = me.id;
      setBranches(br.branches);
      setState(data);
      setContent(data.revision.content_json);
      latestContentRef.current = data.revision.content_json;
      branchIdRef.current = data.branch.id;
      headRevIdRef.current = data.revision.id;
      setVersionNum(data.revision.version_number);
      setRevisionKey(`${data.branch.id}:${data.revision.id}`);
      setComments(data.comments);
      setDiffItems(null);
      setDenied(false);

      const savedQueue = readOfflineQueue(data.document.id, data.branch.id);
      setPendingOps(savedQueue);
      setSaveStatus(savedQueue.length > 0 ? "offline" : "saved");

      await Promise.all([
        loadRevisions(data.document.id, data.branch.id),
        loadConflicts(data.document.id, data.branch.id),
      ]);

      const matchedQuery = querySourceRev
        ? data.matter_sources.find((s) => s.id === querySourceRev)
        : undefined;
      const defaultSrc =
        matchedQuery ??
        data.matter_sources.find((s) => s.document_id === data.document.id) ??
        data.matter_sources[0];

      if (defaultSrc) {
        setSelectedSourceKey(`${defaultSrc.document_id}::${defaultSrc.id}`);
        await loadSourcePreview(defaultSrc.document_id, defaultSrc.id);
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearStoredSession();
        router.replace("/login");
        return;
      }
      setDenied(true);
    } finally {
      setLoading(false);
    }
  }, [activeBranchId, documentId, loadConflicts, loadRevisions, loadSourcePreview, querySourceRev, router]);

  useEffect(() => {
    if (!getStoredToken()) {
      router.replace("/login");
      return;
    }
    if (typeof window !== "undefined") {
      setBrowserOnline(window.navigator.onLine);
      const onOnline = () => setBrowserOnline(true);
      const onOffline = () => setBrowserOnline(false);
      window.addEventListener("online", onOnline);
      window.addEventListener("offline", onOffline);
      return () => {
        window.removeEventListener("online", onOnline);
        window.removeEventListener("offline", onOffline);
      };
    }
  }, [router]);

  useEffect(() => {
    if (!getStoredToken()) return;
    void loadEditor();
  }, [loadEditor]);

  // Flush pending offline operations safely using original operation_id & base_revision_id.
  const flushOfflineQueue = useCallback(async () => {
    const bId = branchIdRef.current;
    if (!bId || isOfflineRef.current || syncingRef.current) return;
    const queue = readOfflineQueue(documentId, bId);
    if (queue.length === 0) return;

    syncingRef.current = true;
    setSaveStatus("saving");
    let remaining = [...queue];

    try {
      while (remaining.length > 0) {
        if (isOfflineRef.current) {
          setSaveStatus("offline");
          return;
        }
        const op = remaining[0];
        try {
          const res = await apiFetch<{
            status: string;
            auto_merged?: boolean;
            idempotent_replay?: boolean;
            revision?: {
              id: string;
              version_number: number;
              content_json: CanonicalContentJson;
            };
            comments?: CommentItem[];
          }>(`/api/documents/${documentId}/collab/sync`, {
            method: "POST",
            body: JSON.stringify({
              branch_id: bId,
              operation_id: op.operation_id,
              base_revision_id: op.base_revision_id,
              content_json: op.content_json,
              change_note: op.change_note,
              client_sent_at_ms: op.client_sent_at_ms,
            }),
          });

          remaining = remaining.slice(1);
          writeOfflineQueue(documentId, bId, remaining);
          setPendingOps(remaining);

          if (res.revision) {
            headRevIdRef.current = res.revision.id;
            setVersionNum(res.revision.version_number);
            setContent(res.revision.content_json);
            latestContentRef.current = res.revision.content_json;
            setRevisionKey(`${bId}:${res.revision.id}`);
          }
          if (res.comments) setComments(res.comments);
          if (res.auto_merged) {
            setNotice({
              kind: "ok",
              text: "Reconnected: your offline edit touched different clauses and was auto-merged safely.",
            });
          } else {
            setNotice({
              kind: "ok",
              text: res.idempotent_replay
                ? "Retry confirmed: edit was already saved once (no duplicate created)."
                : "Offline edits synced and confirmed by server.",
            });
          }
          await loadRevisions(documentId, bId);
        } catch (err) {
          if (err instanceof ApiError && (err.status === 401 || err.status === 404 || err.status === 403)) {
            const unsent = op.content_json.blocks.map((b) => b.text).join("\n\n");
            handleRevokedLockout(unsent);
            return;
          }
          if (err instanceof ApiError && err.status === 409) {
            // Conflict detected — remove op from retry loop & show explicit resolution UI!
            remaining = remaining.slice(1);
            writeOfflineQueue(documentId, bId, remaining);
            setPendingOps(remaining);
            setSaveStatus("conflict");
            setNotice({
              kind: "warn",
              text: "Conflict detected after reconnect! Review both edits below — nothing was overwritten.",
            });
            await loadConflicts(documentId, bId);
            return;
          }
          setSaveStatus("offline");
          setNotice({
            kind: "warn",
            text: "Backend unreachable — edits remain queued safely in this tab.",
          });
          return;
        }
      }
      setSaveStatus("saved");
    } finally {
      syncingRef.current = false;
    }
  }, [documentId, handleRevokedLockout, loadConflicts, loadRevisions]);

  // Live WebSocket connection scoped to (document_id, branch_id).
  useEffect(() => {
    const branchId = state?.branch.id;
    const token = getStoredToken();
    if (!branchId || !token || denied || isEffectivelyOffline) {
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
      setWsConnected(false);
      if (isEffectivelyOffline && state) {
        setSaveStatus("offline");
      }
      return;
    }

    let cancelled = false;
    const wsUrl = `${WS_BASE_URL}/api/ws/documents/${encodeURIComponent(
      documentId
    )}?branch_id=${encodeURIComponent(branchId)}&token=${encodeURIComponent(token)}`;
    const ws = new WebSocket(wsUrl);
    wsRef.current = ws;

    ws.onopen = () => {
      if (cancelled) return;
      setWsConnected(true);
      void flushOfflineQueue();
    };

    ws.onmessage = (event) => {
      if (cancelled) return;
      try {
        const msg = JSON.parse(event.data as string) as {
          type: string;
          users?: PresenceUser[];
          revision?: {
            id: string;
            version_number: number;
            content_json: CanonicalContentJson;
            author_id?: string;
            author_name?: string;
          };
          comments?: CommentItem[];
          conflicts?: ConflictItem[];
          client_sent_at_ms?: number;
          auto_merged?: boolean;
          detail?: string;
        };

        if (msg.type === "presence_update" && msg.users) {
          setPresence(msg.users);
        } else if (msg.type === "access_revoked") {
          handleRevokedLockout();
        } else if (msg.type === "revision_committed" && msg.revision) {
          if (typeof msg.client_sent_at_ms === "number") {
            const elapsed = Date.now() - msg.client_sent_at_ms;
            if (elapsed >= 0 && elapsed < 60000) {
              setLastLatencyMs(elapsed);
            }
          }
          headRevIdRef.current = msg.revision.id;
          setVersionNum(msg.revision.version_number);
          setContent(msg.revision.content_json);
          latestContentRef.current = msg.revision.content_json;
          setRevisionKey(`${branchId}:${msg.revision.id}`);
          if (msg.comments) setComments(msg.comments);
          setSaveStatus("saved");
          if (msg.revision.author_id && msg.revision.author_id !== myUserIdRef.current) {
            setNotice({
              kind: "ok",
              text: `Live update from ${msg.revision.author_name ?? "teammate"} (v${msg.revision.version_number}).`,
            });
          }
          void loadRevisions(documentId, branchId);
        } else if (msg.type === "conflict_detected" || msg.type === "conflict") {
          void loadConflicts(documentId, branchId);
          setSaveStatus("conflict");
          setNotice({
            kind: "warn",
            text: msg.detail ?? "Edit conflict detected. Resolve below before continuing.",
          });
        } else if (msg.type === "conflict_resolved") {
          void loadConflicts(documentId, branchId);
        }
      } catch {
        // ignore malformed message
      }
    };

    ws.onclose = (ev) => {
      if (cancelled) return;
      setWsConnected(false);
      if (ev.code === 4403 || ev.code === 4401) {
        handleRevokedLockout();
      }
    };

    return () => {
      cancelled = true;
      ws.close();
      wsRef.current = null;
    };
  }, [
    denied,
    documentId,
    flushOfflineQueue,
    handleRevokedLockout,
    isEffectivelyOffline,
    loadConflicts,
    loadRevisions,
    state?.branch.id,
  ]);

  // Flush queued edits as soon as we return online (even before WS finishes handshaking).
  useEffect(() => {
    if (!isEffectivelyOffline && state?.branch.id && pendingOps.length > 0) {
      void flushOfflineQueue();
    }
  }, [flushOfflineQueue, isEffectivelyOffline, pendingOps.length, state?.branch.id]);

  useEffect(() => {
    return () => {
      if (autosaveTimerRef.current) clearTimeout(autosaveTimerRef.current);
      if (sourcePreview?.pdfUrl) URL.revokeObjectURL(sourcePreview.pdfUrl);
    };
  }, [sourcePreview]);

  const performSave = useCallback(
    async (note: string) => {
      const targetContent = latestContentRef.current;
      const branchId = branchIdRef.current;
      const baseRevId = headRevIdRef.current;
      if (!targetContent || !branchId || !baseRevId) return;

      const op: PendingOp = {
        operation_id: makeOpId(),
        base_revision_id: baseRevId,
        content_json: targetContent,
        change_note: note,
        client_sent_at_ms: Date.now(),
      };

      // If offline (real or simulated), keep edits safely in tab queue — NEVER fake "Saved"!
      if (isOfflineRef.current) {
        const nextQueue = [...readOfflineQueue(documentId, branchId), op];
        writeOfflineQueue(documentId, branchId, nextQueue);
        setPendingOps(nextQueue);
        setSaveStatus("offline");
        return;
      }

      setSaveStatus("saving");
      try {
        const res = await apiFetch<{
          status: string;
          unchanged?: boolean;
          auto_merged?: boolean;
          client_sent_at_ms?: number;
          revision: { id: string; version_number: number; content_json: CanonicalContentJson };
          comments: CommentItem[];
        }>(`/api/documents/${documentId}/collab/sync`, {
          method: "POST",
          body: JSON.stringify({
            branch_id: branchId,
            operation_id: op.operation_id,
            base_revision_id: op.base_revision_id,
            content_json: op.content_json,
            change_note: op.change_note,
            client_sent_at_ms: op.client_sent_at_ms,
          }),
        });

        headRevIdRef.current = res.revision.id;
        setVersionNum(res.revision.version_number);
        setComments(res.comments);
        setLastLatencyMs(Date.now() - op.client_sent_at_ms);
        setSaveStatus("saved");
        if (!res.unchanged) {
          await loadRevisions(documentId, branchId);
        }
      } catch (err) {
        if (err instanceof ApiError && (err.status === 401 || err.status === 404 || err.status === 403)) {
          const unsent = targetContent.blocks.map((b) => b.text).join("\n\n");
          handleRevokedLockout(unsent);
          return;
        }
        if (err instanceof ApiError && err.status === 409) {
          setSaveStatus("conflict");
          setNotice({
            kind: "warn",
            text: "Another lawyer edited this same block. Resolve the conflict below — both edits are preserved.",
          });
          await loadConflicts(documentId, branchId);
          return;
        }
        // Network error / backend down -> queue locally in this tab!
        const nextQueue = [...readOfflineQueue(documentId, branchId), op];
        writeOfflineQueue(documentId, branchId, nextQueue);
        setPendingOps(nextQueue);
        setSaveStatus("offline");
        setNotice({
          kind: "warn",
          text: "Could not confirm save with server — edit kept locally in offline queue.",
        });
      }
    },
    [documentId, handleRevokedLockout, loadConflicts, loadRevisions]
  );

  function handleEditorChange(next: CanonicalContentJson) {
    latestContentRef.current = next;
    setContent(next);
    setSaveStatus(isEffectivelyOffline ? "offline" : "dirty");
    if (autosaveTimerRef.current) clearTimeout(autosaveTimerRef.current);
    autosaveTimerRef.current = setTimeout(() => {
      void performSave("Autosave");
    }, 900);
  }

  async function handleResolveConflict(
    conflict: ConflictItem,
    choice: "keep_current" | "keep_incoming" | "custom"
  ) {
    try {
      const res = await apiFetch<{
        revision: { id: string; version_number: number; content_json: CanonicalContentJson };
        comments: CommentItem[];
      }>(`/api/conflicts/${conflict.id}/resolve`, {
        method: "POST",
        body: JSON.stringify({
          choice,
          custom_text: choice === "custom" ? customMergeText[conflict.id] ?? "" : undefined,
          note: resolveNotes[conflict.id] ?? "",
        }),
      });
      headRevIdRef.current = res.revision.id;
      setVersionNum(res.revision.version_number);
      setContent(res.revision.content_json);
      latestContentRef.current = res.revision.content_json;
      setRevisionKey(`${state?.branch.id}:${res.revision.id}`);
      setComments(res.comments);
      setNotice({ kind: "ok", text: `Conflict resolved (${choice}) in v${res.revision.version_number}.` });
      if (state?.branch.id) {
        await loadConflicts(documentId, state.branch.id);
        await loadRevisions(documentId, state.branch.id);
      }
      setSaveStatus("saved");
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not resolve conflict.",
      });
    }
  }

  async function handleCreateBranch(e: FormEvent) {
    e.preventDefault();
    if (!state || !newBranchName.trim()) return;
    setNotice(null);
    try {
      const created = await apiFetch<BranchOption>(`/api/documents/${state.document.id}/branches`, {
        method: "POST",
        body: JSON.stringify({
          name: newBranchName.trim(),
          from_revision_id: headRevIdRef.current,
        }),
      });
      setNewBranchName("");
      setShowNewBranch(false);
      setActiveBranchId(created.id);
      setNotice({ kind: "ok", text: `Created branch '${created.name}' from v${versionNum}.` });
    } catch (err) {
      setNotice({ kind: "error", text: err instanceof Error ? err.message : "Could not create branch." });
    }
  }

  async function handleRestoreRevision(rev: RevisionSummary) {
    if (!state) return;
    const confirmed = window.confirm(
      `Restore v${rev.version_number}'s text as a NEW immutable revision? Earlier versions will stay unchanged.`
    );
    if (!confirmed) return;
    try {
      const res = await apiFetch<{
        revision: {
          id: string;
          version_number: number;
          content_json: CanonicalContentJson;
        };
      }>(`/api/documents/${state.document.id}/revisions/${rev.id}/restore`, {
        method: "POST",
        body: JSON.stringify({
          branch_id: state.branch.id,
          change_note: `Restored from v${rev.version_number}`,
        }),
      });
      headRevIdRef.current = res.revision.id;
      setVersionNum(res.revision.version_number);
      setContent(res.revision.content_json);
      latestContentRef.current = res.revision.content_json;
      setRevisionKey(`${state.branch.id}:${res.revision.id}`);
      await loadRevisions(state.document.id, state.branch.id);
      setNotice({ kind: "ok", text: `Restored v${rev.version_number} as new revision v${res.revision.version_number}.` });
    } catch (err) {
      setNotice({ kind: "error", text: err instanceof Error ? err.message : "Restore failed." });
    }
  }

  async function handleComputeDiff(fromRevId: string) {
    setDiffFromId(fromRevId);
    if (!state || !fromRevId || !headRevIdRef.current) {
      setDiffItems(null);
      return;
    }
    try {
      const res = await apiFetch<{ items: DiffItem[] }>(
        `/api/documents/${state.document.id}/diff?from_revision_id=${encodeURIComponent(
          fromRevId
        )}&to_revision_id=${encodeURIComponent(headRevIdRef.current)}`
      );
      setDiffItems(res.items);
    } catch (err) {
      setNotice({ kind: "error", text: err instanceof Error ? err.message : "Diff failed." });
    }
  }

  async function handleExportDocx() {
    if (!state) return;
    try {
      const { blob, filename } = await apiFetchBlob(
        `/api/documents/${state.document.id}/export/docx?branch_id=${encodeURIComponent(state.branch.id)}`
      );
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename || `${state.document.title}_v${versionNum}.docx`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      setNotice({ kind: "ok", text: `Exported v${versionNum} as DOCX.` });
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Export failed.",
      });
    }
  }

  async function handleCreateComment(e: FormEvent) {
    e.preventDefault();
    if (!state || !commentBody.trim()) return;
    try {
      await apiFetch(`/api/documents/${state.document.id}/comments`, {
        method: "POST",
        body: JSON.stringify({
          branch_id: state.branch.id,
          anchor_block_id: commentBlockId,
          anchor_quote: commentQuote,
          body: commentBody.trim(),
        }),
      });
      setCommentBody("");
      setCommentQuote("");
      setCommentBlockId(null);
      const res = await apiFetch<{ comments: CommentItem[] }>(
        `/api/documents/${state.document.id}/comments?branch_id=${encodeURIComponent(state.branch.id)}`
      );
      setComments(res.comments);
      setNotice({ kind: "ok", text: "Anchored comment added." });
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not add comment.",
      });
    }
  }

  async function handleCommentAction(commentId: string, action: "resolve" | "reopen") {
    if (!state) return;
    try {
      await apiFetch(`/api/comments/${commentId}`, {
        method: "PATCH",
        body: JSON.stringify({ action }),
      });
      const res = await apiFetch<{ comments: CommentItem[] }>(
        `/api/documents/${state.document.id}/comments?branch_id=${encodeURIComponent(state.branch.id)}`
      );
      setComments(res.comments);
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not update comment.",
      });
    }
  }

  async function handleUploadReplacement(e: FormEvent) {
    e.preventDefault();
    if (!state || !replacementFile) return;
    try {
      const form = new FormData();
      form.append("file", replacementFile);
      form.append("add_to_review_table", String(appendV2ToReview));
      await apiFetch(`/api/documents/${state.document.id}/source-revisions/upload`, {
        method: "POST",
        body: form,
      });
      setReplacementFile(null);
      setNotice({
        kind: "ok",
        text: "Replacement source revision uploaded. Earlier V1 file remains preserved and labeled 'Older version'.",
      });
      await loadEditor();
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Replacement upload failed.",
      });
    }
  }

  const commentedBlockIds = useMemo(() => {
    const ids = new Set<string>();
    for (const c of comments) {
      if (c.status === "open" && c.anchor_block_id && c.anchor_status !== "unresolved") {
        ids.add(c.anchor_block_id);
      }
    }
    return ids;
  }, [comments]);

  if (loading) {
    return (
      <main className="container">
        <p className="muted">Loading collaborative editor...</p>
      </main>
    );
  }

  if (denied || !state || !content) {
    return (
      <main className="container" style={{ maxWidth: 660, paddingTop: "3.5rem" }}>
        <section className="card">
          <span className="badge badge-danger">Access Revoked / Denied</span>
          <h1 style={{ margin: "0.6rem 0 0.4rem", fontSize: "1.4rem" }}>
            Document unavailable
          </h1>
          <p className="muted">
            Your session does not have active access to this case or document.
            Live WebSocket sync has been disconnected and any pending offline
            uploads were blocked.
          </p>
          {revokedUnsentText ? (
            <div className="alert alert-error">
              <strong>Your unsent edit was NOT saved to the server:</strong>
              <pre
                style={{
                  whiteSpace: "pre-wrap",
                  fontFamily: "inherit",
                  fontSize: "0.8rem",
                  margin: "0.4rem 0 0",
                }}
              >
                {revokedUnsentText}
              </pre>
            </div>
          ) : null}
          <Link href="/" className="btn btn-primary">
            Back to Workspace
          </Link>
        </section>
      </main>
    );
  }

  const canEdit = Boolean(state.permissions.can_edit);
  const canComment = Boolean(state.permissions.can_comment);
  const canUpload = Boolean(state.permissions.can_upload);

  return (
    <>
      <header className="topbar">
        <div className="topbar-inner" style={{ maxWidth: 1400 }}>
          <div style={{ display: "flex", alignItems: "center", gap: "0.65rem", flexWrap: "wrap" }}>
            <Link href="/" aria-label="VAIDH Workspace Home">
              <BrandLogo tone="light" compact />
            </Link>
            <span style={{ color: "rgba(148,163,184,0.4)" }}>|</span>
            <Link href={`/matters/${state.document.matter_id}`} className="btn btn-sm">
              ← {state.document.matter_code}
            </Link>
            <strong style={{ fontSize: "0.96rem" }}>{state.document.title}</strong>
            <span className="badge badge-info">v{versionNum}</span>
          </div>

          <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap", alignItems: "center" }}>
            <span
              className={`badge ${
                saveStatus === "saved"
                  ? "badge-ok"
                  : saveStatus === "conflict" || saveStatus === "error"
                  ? "badge-danger"
                  : "badge-warn"
              }`}
            >
              {saveStatus === "saved"
                ? `Saved (v${versionNum})`
                : saveStatus === "saving"
                ? "Saving..."
                : saveStatus === "offline"
                ? `Offline (${pendingOps.length} queued)`
                : saveStatus === "conflict"
                ? `Conflict (${conflicts.length})`
                : saveStatus === "dirty"
                ? "Unsaved changes"
                : "Save error"}
            </span>
            <span className={`badge ${wsConnected && !isEffectivelyOffline ? "badge-ok" : "badge-warn"}`}>
              <span className={`presence-dot ${wsConnected && !isEffectivelyOffline ? "" : "offline"}`} style={{ width: 6, height: 6 }} />
              {wsConnected && !isEffectivelyOffline ? "Live" : "Disconnected"}
            </span>
            {lastLatencyMs !== null ? (
              <span className="muted mono" style={{ fontSize: "0.74rem" }}>
                Sync: {lastLatencyMs} ms
              </span>
            ) : null}
          </div>
        </div>
      </header>

      <div className="editor-subbar">
        <div style={{ display: "flex", alignItems: "center", gap: "0.5rem", flexWrap: "wrap" }}>
          <select
            className="select"
            aria-label="Active branch"
            style={{ width: "auto", padding: "0.3rem 0.6rem", fontSize: "0.8rem" }}
            value={state.branch.id}
            onChange={(e) => setActiveBranchId(e.target.value)}
          >
            {branches.map((b) => (
              <option key={b.id} value={b.id}>
                Branch: {b.name} (v{b.head_version_number})
              </option>
            ))}
          </select>
          {state.permissions.can_create_branch ? (
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => setShowNewBranch((prev) => !prev)}
            >
              + Branch
            </button>
          ) : null}
          <Link
            href={`/documents/${state.document.id}/reviews`}
            className="btn btn-sm"
          >
            Reviews &amp; Merge
          </Link>
        </div>

        <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap", alignItems: "center" }}>
          {presence.length > 0 ? (
            <div style={{ display: "inline-flex", alignItems: "center", gap: "0.35rem", marginRight: "0.35rem" }}>
              <div style={{ display: "inline-flex", alignItems: "center" }}>
                {presence.slice(0, 4).map((p, idx) => (
                  <span key={p.user_id ?? `${p.name}-${idx}`} style={{ marginLeft: idx === 0 ? 0 : -6, border: "2px solid #fff", borderRadius: 999, display: "inline-flex" }}>
                    <UserAvatar name={p.name} size={24} />
                  </span>
                ))}
              </div>
              <span className="muted" style={{ fontSize: "0.78rem" }}>
                Online: <strong style={{ color: "var(--text)" }}>{presence.map((p) => p.name).join(", ")}</strong>
              </span>
            </div>
          ) : null}
          {canEdit ? (
            <button
              type="button"
              className={`btn btn-sm ${simulatedOffline ? "btn-danger" : ""}`}
              onClick={() => {
                const nextOffline = !simulatedOffline;
                setSimulatedOffline(nextOffline);
                if (nextOffline) {
                  setSaveStatus("offline");
                  setNotice({
                    kind: "warn",
                    text: "Offline simulation enabled — edits stay safely in this tab until you reconnect.",
                  });
                } else {
                  setNotice({ kind: "ok", text: "Reconnecting and syncing pending edits..." });
                }
              }}
            >
              {simulatedOffline ? "Reconnect" : "Simulate Offline"}
            </button>
          ) : null}
          {canEdit && pendingOps.length > 0 && !isEffectivelyOffline ? (
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => void flushOfflineQueue()}
            >
              Retry Sync ({pendingOps.length})
            </button>
          ) : null}
          {canEdit ? (
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={() => void performSave("Manual save")}
            >
              Save Revision
            </button>
          ) : null}
          <button type="button" className="btn btn-sm" onClick={() => void handleExportDocx()}>
            Export DOCX
          </button>
        </div>
      </div>

      <main className="container" style={{ maxWidth: 1360 }}>
        {notice ? (
          <div
            className={`alert ${
              notice.kind === "ok"
                ? "alert-ok"
                : notice.kind === "warn"
                ? "alert-warn"
                : "alert-error"
            }`}
          >
            {notice.text}
          </div>
        ) : null}

        {showNewBranch ? (
          <section className="card" style={{ marginBottom: "1rem" }}>
            <form
              onSubmit={handleCreateBranch}
              style={{ display: "flex", gap: "0.6rem", alignItems: "center", flexWrap: "wrap" }}
            >
              <strong style={{ fontSize: "0.88rem" }}>
                New branch from {state.branch.name} v{versionNum}:
              </strong>
              <input
                className="input"
                style={{ maxWidth: 240 }}
                placeholder="e.g., arjun-liability-draft"
                value={newBranchName}
                onChange={(e) => setNewBranchName(e.target.value)}
                required
              />
              <button type="submit" className="btn btn-primary btn-sm">
                Create Branch
              </button>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setShowNewBranch(false)}
              >
                Cancel
              </button>
            </form>
          </section>
        ) : null}

        {conflicts.length > 0 ? (
          <section className="card" style={{ marginBottom: "1rem", borderColor: "#f59e0b" }}>
            <h2 style={{ color: "var(--warn)" }}>
              Resolve Edit Conflict(s) ({conflicts.length})
            </h2>
            <p className="muted" style={{ marginTop: 0 }}>
              Competing edits touched the same block. Choose which wording to keep —
              neither user&apos;s work was silently overwritten.
            </p>
            <div style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
              {conflicts.map((c) => (
                <div key={c.id} className="comment-card" style={{ background: "#fffbeb" }}>
                  <div className="muted mono" style={{ fontSize: "0.72rem", marginBottom: "0.4rem" }}>
                    block_id: {c.block_id} · Incoming edit by {c.incoming_user_name}
                  </div>
                  <div className="grid" style={{ gridTemplateColumns: "1fr 1fr", gap: "0.75rem" }}>
                    <div className="card" style={{ padding: "0.65rem 0.75rem" }}>
                      <div className="badge badge-info" style={{ marginBottom: "0.3rem" }}>
                        Current (server)
                      </div>
                      <div style={{ fontSize: "0.86rem", whiteSpace: "pre-wrap" }}>
                        {c.current_text}
                      </div>
                    </div>
                    <div className="card" style={{ padding: "0.65rem 0.75rem" }}>
                      <div className="badge badge-warn" style={{ marginBottom: "0.3rem" }}>
                        Incoming ({c.incoming_user_name})
                      </div>
                      <div style={{ fontSize: "0.86rem", whiteSpace: "pre-wrap" }}>
                        {c.incoming_text}
                      </div>
                    </div>
                  </div>
                  <div style={{ display: "flex", gap: "0.5rem", marginTop: "0.6rem", flexWrap: "wrap" }}>
                    <input
                      className="input"
                      style={{ flex: 1, minWidth: 180 }}
                      placeholder="Optional custom combined text..."
                      value={customMergeText[c.id] ?? ""}
                      onChange={(e) =>
                        setCustomMergeText((prev) => ({ ...prev, [c.id]: e.target.value }))
                      }
                    />
                    <input
                      className="input"
                      style={{ maxWidth: 200 }}
                      placeholder="Resolution reason"
                      value={resolveNotes[c.id] ?? ""}
                      onChange={(e) =>
                        setResolveNotes((prev) => ({ ...prev, [c.id]: e.target.value }))
                      }
                    />
                  </div>
                  {canEdit ? (
                    <div style={{ display: "flex", gap: "0.45rem", marginTop: "0.55rem", flexWrap: "wrap" }}>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => void handleResolveConflict(c, "keep_current")}
                      >
                        Keep Current
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => void handleResolveConflict(c, "keep_incoming")}
                      >
                        Keep Incoming
                      </button>
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        disabled={!(customMergeText[c.id] ?? "").trim()}
                        onClick={() => void handleResolveConflict(c, "custom")}
                      >
                        Use Custom Text
                      </button>
                    </div>
                  ) : null}
                </div>
              ))}
            </div>
          </section>
        ) : null}

        <div className="alert alert-warn" style={{ marginBottom: "1rem", fontSize: "0.82rem" }}>
          <strong>Format notice:</strong> {state.format_limitations}
        </div>

        <div className="editor-split">
          <section className="card" style={{ minWidth: 0 }}>
            <RichEditor
              initialContent={content}
              revisionKey={revisionKey}
              editable={canEdit}
              canComment={canComment}
              commentedBlockIds={commentedBlockIds}
              highlightedBlockId={highlightedBlockId}
              onChangeContent={handleEditorChange}
              onCaptureSelectionForComment={({ blockId, quote }) => {
                setCommentBlockId(blockId);
                setCommentQuote(quote);
                setRightTab("comments");
              }}
              onCaptureSelectionForAI={({ blockId, quote }) => {
                setAiBlockId(blockId);
                setAiText(quote);
                setRightTab("ai");
              }}
            />
          </section>

          <aside className="card" style={{ minWidth: 0, alignSelf: "start" }}>
            <div className="tabs" style={{ marginBottom: "0.85rem" }}>
              <button
                type="button"
                className={`tab ${rightTab === "source" ? "active" : ""}`}
                onClick={() => setRightTab("source")}
              >
                Source
              </button>
              <button
                type="button"
                className={`tab ${rightTab === "comments" ? "active" : ""}`}
                onClick={() => setRightTab("comments")}
              >
                Comments ({comments.length})
              </button>
              <button
                type="button"
                className={`tab ${rightTab === "ai" ? "active" : ""}`}
                onClick={() => setRightTab("ai")}
              >
                AI Rewrite
              </button>
              <button
                type="button"
                className={`tab ${rightTab === "history" ? "active" : ""}`}
                onClick={() => setRightTab("history")}
              >
                History ({revisions.length})
              </button>
            </div>

            {rightTab === "source" ? (
              <div>
                <div className="field">
                  <label htmlFor="source-select">Side-by-side pinned source</label>
                  <select
                    id="source-select"
                    className="select"
                    value={selectedSourceKey}
                    onChange={(e) => {
                      const val = e.target.value;
                      setSelectedSourceKey(val);
                      setHighlightQuote("");
                      const [dId, rId] = val.split("::");
                      if (dId && rId) void loadSourcePreview(dId, rId);
                    }}
                  >
                    {state.matter_sources.map((s) => (
                      <option key={s.id} value={`${s.document_id}::${s.id}`}>
                        {s.document_title} — v{s.revision_number} ({s.original_filename}) [{s.status_label}]
                      </option>
                    ))}
                  </select>
                </div>

                {sourceError ? (
                  <div className="alert alert-error">{sourceError}</div>
                ) : sourcePreview ? (
                  <div>
                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                        gap: "0.5rem",
                        marginBottom: "0.5rem",
                        flexWrap: "wrap",
                      }}
                    >
                      <span className="muted mono" style={{ fontSize: "0.75rem" }}>
                        {sourcePreview.original_filename} · v{sourcePreview.revision_number}
                      </span>
                      <span
                        className={`badge ${
                          sourcePreview.status_label === "Current version"
                            ? "badge-ok"
                            : sourcePreview.status_label === "Older version"
                            ? "badge-warn"
                            : "badge-danger"
                        }`}
                      >
                        {sourcePreview.status_label}
                      </span>
                    </div>

                    {sourcePreview.pdfUrl ? (
                      <iframe
                        src={sourcePreview.pdfUrl}
                        title={sourcePreview.title}
                        style={{
                          width: "100%",
                          height: 460,
                          border: "1px solid var(--border)",
                          borderRadius: 8,
                        }}
                      />
                    ) : (
                      <div className="source-box">
                        {renderHighlightedText(
                          sourcePreview.extracted_text || "(No text extracted.)",
                          highlightQuote
                        )}
                      </div>
                    )}
                  </div>
                ) : (
                  <p className="muted">Select a source document to view side by side.</p>
                )}

                {canUpload ? (
                  <form
                    onSubmit={handleUploadReplacement}
                    style={{
                      marginTop: "1rem",
                      paddingTop: "0.85rem",
                      borderTop: "1px solid var(--border)",
                    }}
                  >
                    <h3 style={{ fontSize: "0.88rem" }}>Upload Replacement Source (e.g., V2)</h3>
                    <p className="muted" style={{ fontSize: "0.75rem", marginTop: 0 }}>
                      Preserves V1 encrypted bytes and keeps earlier V1 links labeled{" "}
                      <strong>Older version</strong>.
                    </p>
                    <input
                      type="file"
                      accept=".docx,.pdf"
                      onChange={(e) => setReplacementFile(e.target.files?.[0] ?? null)}
                      required
                    />
                    <label
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: "0.4rem",
                        fontSize: "0.78rem",
                        margin: "0.5rem 0",
                      }}
                    >
                      <input
                        type="checkbox"
                        checked={appendV2ToReview}
                        onChange={(e) => setAppendV2ToReview(e.target.checked)}
                      />
                      Also add new source values to Review Table (keeps V1 pinned)
                    </label>
                    <button type="submit" className="btn btn-sm" disabled={!replacementFile}>
                      Upload Replacement
                    </button>
                  </form>
                ) : null}
              </div>
            ) : null}

            {rightTab === "comments" ? (
              <div>
                {canComment ? (
                  <form
                    onSubmit={handleCreateComment}
                    style={{
                      marginBottom: "1rem",
                      paddingBottom: "0.85rem",
                      borderBottom: "1px solid var(--border)",
                    }}
                  >
                    <div className="field">
                      <label htmlFor="comment-quote">Anchored passage (select text &amp; click + Comment)</label>
                      <input
                        id="comment-quote"
                        className="input"
                        placeholder="Optional exact quote from selected block"
                        value={commentQuote}
                        onChange={(e) => setCommentQuote(e.target.value)}
                      />
                      {commentBlockId ? (
                        <span className="muted mono" style={{ fontSize: "0.7rem" }}>
                          block_id: {commentBlockId.slice(0, 12)}…
                        </span>
                      ) : null}
                    </div>
                    <div className="field">
                      <label htmlFor="comment-body">Comment</label>
                      <textarea
                        id="comment-body"
                        className="input"
                        rows={3}
                        placeholder="Ask for clarification or flag a discrepancy..."
                        value={commentBody}
                        onChange={(e) => setCommentBody(e.target.value)}
                        required
                      />
                    </div>
                    <button type="submit" className="btn btn-primary btn-sm">
                      Post Comment
                    </button>
                  </form>
                ) : null}

                {comments.length === 0 ? (
                  <p className="muted">No comments on this branch yet.</p>
                ) : (
                  <div style={{ display: "flex", flexDirection: "column", gap: "0.65rem" }}>
                    {comments.map((c) => (
                      <div key={c.id} className="comment-card">
                        <div
                          style={{
                            display: "flex",
                            justifyContent: "space-between",
                            gap: "0.4rem",
                            flexWrap: "wrap",
                            marginBottom: "0.3rem",
                          }}
                        >
                          <strong style={{ fontSize: "0.84rem" }}>{c.author_name}</strong>
                          <div style={{ display: "flex", gap: "0.3rem", flexWrap: "wrap" }}>
                            <span
                              className={`badge ${
                                c.anchor_status === "anchored"
                                  ? "badge-ok"
                                  : c.anchor_status === "moved"
                                  ? "badge-info"
                                  : "badge-danger"
                              }`}
                            >
                              {c.anchor_status}
                            </span>
                            <span
                              className={`badge ${
                                c.status === "resolved" ? "badge-ok" : "badge-warn"
                              }`}
                            >
                              {c.status}
                            </span>
                          </div>
                        </div>

                        {c.anchor_quote ? (
                          <blockquote className="comment-quote">“{c.anchor_quote}”</blockquote>
                        ) : null}

                        <p style={{ margin: "0.3rem 0", fontSize: "0.86rem" }}>{c.body}</p>

                        {c.anchor_status === "unresolved" ? (
                          <div className="muted" style={{ fontSize: "0.74rem", color: "var(--danger)" }}>
                            Original paragraph or quote was deleted/changed — kept unresolved rather than reattaching elsewhere.
                          </div>
                        ) : null}

                        <div style={{ display: "flex", gap: "0.4rem", marginTop: "0.45rem" }}>
                          {c.anchor_block_id && c.anchor_status !== "unresolved" ? (
                            <button
                              type="button"
                              className="btn btn-sm"
                              onClick={() => setHighlightedBlockId(c.anchor_block_id)}
                            >
                              Highlight Block
                            </button>
                          ) : null}
                          {canComment ? (
                            <button
                              type="button"
                              className="btn btn-sm"
                              onClick={() =>
                                void handleCommentAction(
                                  c.id,
                                  c.status === "open" ? "resolve" : "reopen"
                                )
                              }
                            >
                              {c.status === "open" ? "Resolve" : "Reopen"}
                            </button>
                          ) : null}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            ) : null}

            {rightTab === "ai" ? (
              <AIAssistantPanel
                matterId={state.document.matter_id}
                documentId={state.document.id}
                branchId={state.branch.id}
                canEdit={canEdit}
                capturedBlockId={aiBlockId}
                capturedText={aiText}
                onRevisionChanged={loadEditor}
              />
            ) : null}

            {rightTab === "history" ? (
              <div style={{ display: "flex", flexDirection: "column", gap: "0.55rem" }}>
                <p className="muted" style={{ marginTop: 0, fontSize: "0.78rem" }}>
                  Saved revisions are immutable. Restore creates a new version without altering history.
                </p>
                {revisions.length >= 2 ? (
                  <div className="field" style={{ marginBottom: "0.35rem" }}>
                    <label htmlFor="diff-select">Compare current (v{versionNum}) against:</label>
                    <select
                      id="diff-select"
                      className="select"
                      value={diffFromId}
                      onChange={(e) => void handleComputeDiff(e.target.value)}
                    >
                      <option value="">Select earlier revision...</option>
                      {revisions.slice(1).map((r) => (
                        <option key={r.id} value={r.id}>
                          v{r.version_number} — {r.change_note}
                        </option>
                      ))}
                    </select>
                  </div>
                ) : null}
                {diffItems ? (
                  <div className="comment-card" style={{ background: "#f8fafc" }}>
                    <strong style={{ fontSize: "0.8rem" }}>Clause Diff</strong>
                    {diffItems
                      .filter((d) => d.status !== "unchanged")
                      .map((d) => (
                        <div key={d.block_id} style={{ marginTop: "0.35rem", fontSize: "0.78rem" }}>
                          <span
                            className={`badge ${
                              d.status === "added"
                                ? "badge-ok"
                                : d.status === "removed"
                                ? "badge-danger"
                                : "badge-warn"
                            }`}
                          >
                            {d.status}
                          </span>
                          {d.from_text ? (
                            <div style={{ color: "#991b1b", textDecoration: "line-through" }}>
                              {d.from_text}
                            </div>
                          ) : null}
                          {d.to_text ? <div style={{ color: "#166534" }}>{d.to_text}</div> : null}
                        </div>
                      ))}
                    {diffItems.every((d) => d.status === "unchanged") ? (
                      <div className="muted" style={{ fontSize: "0.78rem" }}>
                        No text differences.
                      </div>
                    ) : null}
                  </div>
                ) : null}
                {revisions.map((r) => (
                  <div key={r.id} className="comment-card">
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.35rem" }}>
                      <strong>v{r.version_number}</strong>
                      <div style={{ display: "flex", gap: "0.25rem", flexWrap: "wrap" }}>
                        <span className="badge badge-info">{r.origin}</span>
                        {r.second_parent_revision_id ? (
                          <span className="badge badge-ok">2 parents</span>
                        ) : null}
                      </div>
                    </div>
                    <div style={{ fontSize: "0.82rem" }}>{r.change_note}</div>
                    <div className="muted" style={{ fontSize: "0.74rem" }}>
                      {r.author_name} · {new Date(r.created_at).toLocaleString()}
                    </div>
                    {canEdit && r.id !== headRevIdRef.current ? (
                      <div style={{ marginTop: "0.35rem" }}>
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => void handleRestoreRevision(r)}
                        >
                          Restore as New
                        </button>
                      </div>
                    ) : null}
                  </div>
                ))}
              </div>
            ) : null}
          </aside>
        </div>
      </main>
    </>
  );
}

export default function DocumentEditorPage() {
  return (
    <Suspense fallback={<main className="container">Loading editor...</main>}>
      <EditorContentPage />
    </Suspense>
  );
}
