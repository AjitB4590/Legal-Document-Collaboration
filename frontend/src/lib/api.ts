import { API_BASE_URL } from "./config";

const TOKEN_STORAGE_KEY = "vaidh_session_token";
const USER_STORAGE_KEY = "vaidh_session_user";

export interface UserInfo {
  id: string;
  code: string;
  name: string;
  email: string;
  firm_id?: string;
  firm_name?: string;
  firm_role: string;
}

export function getStoredToken(): string | null {
  if (typeof window === "undefined") return null;
  return window.sessionStorage.getItem(TOKEN_STORAGE_KEY);
}

export function setStoredSession(token: string, user: UserInfo): void {
  if (typeof window === "undefined") return;
  // sessionStorage keeps sessions isolated per browser tab for easy multi-user testing.
  window.sessionStorage.setItem(TOKEN_STORAGE_KEY, token);
  window.sessionStorage.setItem(USER_STORAGE_KEY, JSON.stringify(user));
}

export function clearStoredSession(): void {
  if (typeof window === "undefined") return;
  window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
  window.sessionStorage.removeItem(USER_STORAGE_KEY);
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export async function apiFetch<T = unknown>(
  path: string,
  options: RequestInit = {}
): Promise<T> {
  const token = getStoredToken();
  const headers = new Headers(options.headers);
  if (token && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (!(options.body instanceof FormData) && options.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const res = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    headers,
    cache: "no-store",
    credentials: "include",
  });

  if (!res.ok) {
    let message = `Request failed (${res.status})`;
    try {
      const data = (await res.json()) as { detail?: string };
      if (data?.detail) message = data.detail;
    } catch {
      // ignore non-JSON error bodies
    }
    throw new ApiError(res.status, message);
  }

  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

export async function apiFetchBlob(path: string): Promise<{ blob: Blob; filename: string | null }> {
  const token = getStoredToken();
  const headers = new Headers();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const res = await fetch(`${API_BASE_URL}${path}`, {
    headers,
    cache: "no-store",
    credentials: "include",
  });

  if (!res.ok) {
    let message = `File request failed (${res.status})`;
    try {
      const data = (await res.json()) as { detail?: string };
      if (data?.detail) message = data.detail;
    } catch {
      // ignore
    }
    throw new ApiError(res.status, message);
  }

  const disposition = res.headers.get("Content-Disposition") || "";
  let filename: string | null = null;
  const utf8Match = disposition.match(/filename\*=UTF-8''([^;]+)/i);
  if (utf8Match?.[1]) {
    filename = decodeURIComponent(utf8Match[1]);
  } else {
    const basicMatch = disposition.match(/filename="([^"]+)"/i);
    if (basicMatch?.[1]) filename = basicMatch[1];
  }

  const blob = await res.blob();
  return { blob, filename };
}

export function subscribeMatterEvents(
  matterId: string,
  onEvent: (event: { type: string; [key: string]: unknown }) => void
): () => void {
  const controller = new AbortController();
  const token = getStoredToken();

  void (async () => {
    try {
      const headers = new Headers();
      if (token) headers.set("Authorization", `Bearer ${token}`);
      const res = await fetch(`${API_BASE_URL}/api/matters/${matterId}/events`, {
        headers,
        cache: "no-store",
        credentials: "include",
        signal: controller.signal,
      });
      if (!res.ok || !res.body) return;

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const parts = buffer.split("\n\n");
        buffer = parts.pop() ?? "";
        for (const chunk of parts) {
          const line = chunk
            .split("\n")
            .find((l) => l.startsWith("data: "));
          if (!line) continue;
          try {
            const parsed = JSON.parse(line.slice(6)) as {
              type: string;
              [key: string]: unknown;
            };
            onEvent(parsed);
          } catch {
            // ignore malformed event chunks
          }
        }
      }
    } catch {
      // stream aborted or disconnected
    }
  })();

  return () => controller.abort();
}
