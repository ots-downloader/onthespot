import {
  AccountHealth,
  AccountItem,
  DownloadProfile,
  DownloadQueueItem,
  IdentifyApplyRequest,
  IdentifyApplyResponse,
  IdentifySearchRequest,
  IdentifySearchResponse,
  LogEntry,
  OTSConfig,
  PendingQueueItem,
  QueueBatchAction,
  SpotifyDeviceAuthStatus,
  SystemDiagnostics,
  UpdateInfo,
  YouTubeAuthentication,
  YouTubeAuthenticationStatus
} from "../types";
import { notify, REFUSAL_NOTIFICATION_ID } from "./notifications";

const config = {
  // Production UI is served by FastAPI, so use the current browser origin.
  // This also works behind Unraid's host/IP and reverse proxies.
  api_url: import.meta.env.VITE_API_URL || window.location.origin,
};

const DEFAULT_URL = config.api_url;
const STORAGE_KEY = "OTS_FASTAPI_URL";

export const DEFAULT_CONFIG: OTSConfig = await fetchOTSConfig()

// Default Download Profiles
export const DEFAULT_PROFILES: DownloadProfile[] = await fetchProfiles();

export function getTargetBackendUrl(): string {
  if (typeof window === "undefined") return DEFAULT_URL;
  return localStorage.getItem(STORAGE_KEY) || DEFAULT_URL;
}

export function setTargetBackendUrl(url: string): void {
  if (typeof window === "undefined") return;
  const cleaned = url.trim().replace(/\/$/, "");
  if (!cleaned) {
    localStorage.removeItem(STORAGE_KEY);
  } else {
    localStorage.setItem(STORAGE_KEY, cleaned);
  }
}

function getEndpoint(path: string): string {
  const base = getTargetBackendUrl().replace(/\/$/, "");
  const cleanPath = path.startsWith("/") ? path : `/${path}`;
  return `${base}${cleanPath}`;
}

async function request(
  path: string,
  options: RequestInit = {}
): Promise<Response> {
  const url = getEndpoint(path);
  const headers = new Headers(options.headers || {});
  if (
    !headers.has("Content-Type") &&
    options.body &&
    !(typeof FormData !== "undefined" && options.body instanceof FormData)
  ) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(url, { ...options, headers });
  if (response.status === 403) await notifyRefusal(response.clone());
  return response;
}

/** Shows the server's reason for a 403, which most callers replace with their own message. */
async function notifyRefusal(response: Response): Promise<void> {
  const message = await readErrorDetail(response, "");
  if (message) notify({ id: REFUSAL_NOTIFICATION_ID, title: "Request refused", message, status: "error" });
}

export async function checkServerHealth(): Promise<{
  status: "online" | "offline";
  version: string;
  target: string;
}> {
  const target = getTargetBackendUrl();
  if (target) {
    try {
      const res = await fetch(`${target}/config/get`, { signal: AbortSignal.timeout(2000) });
      if (res.ok) {
        const data = await res.json();
        return { status: "online", version: data.version || "", target };
      }
    } catch {
      // Offline
    }
  }
  return {
    status: "offline",
    version: "",
    target: target || "No target backend URL configured",
  };
}

export async function testBackendConnection(targetUrl: string): Promise<boolean> {
  const target = getTargetBackendUrl();
  if (!target) return false;
  try {
    const res = await fetch(`${target}/config/get`, { signal: AbortSignal.timeout(2500) });
    return res.ok;
  } catch {
    return false;
  }
}

export async function fetchOTSConfig(): Promise<OTSConfig> {
  const res = await request("/config/get");
  if (!res.ok) throw new Error("Failed to fetch configuration");
  return await res.json();
}

export async function saveOTSConfig(): Promise<boolean> {
  try {
    const res = await request("/config/save", { method: "POST" });
    return res.ok;
  } catch (err) {
    console.error("Save config failed:", err);
    return false;
  }
}

export async function resetOTSConfig(): Promise<OTSConfig> {
  const res = await request("/config/reset", { method: "POST" });
  if (!res.ok) throw new Error("Failed to reset configuration");
  return await res.json();
}
export async function updateOTSConfigValue<K extends keyof OTSConfig>(
  key: K,
  value: OTSConfig[K],
  onError?: (detail: string) => void
): Promise<boolean> {
  const payload = {
    [key]: value,
  };

  const response = await request(`/config/set`, {
    method: "PATCH",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify(payload),
  });

  if (!response.ok) {
    const errorData = await response.json();
    const detail = errorData.detail
      ? (typeof errorData.detail === "string" ? errorData.detail : JSON.stringify(errorData.detail))
      : `Failed to update setting '${String(key)}' (Status ${response.status})`;
    console.error(detail);
    onError?.(detail);
    return false
  } else {
    return response.ok
  }
}

export async function fetchDownloadQueue(): Promise<DownloadQueueItem[]> {
  const res = await request("/queue/downloads");
  if (!res.ok) throw new Error("Failed to fetch download queue");
  const data = await res.json();
  return Array.isArray(data) ? data : Object.values(data);
}

async function identifyError(res: Response, fallback: string): Promise<Error> {
  try {
    const data = await res.json();
    if (typeof data?.detail === "string" && data.detail) return new Error(data.detail);
  } catch {
    // Use the fallback message when the backend did not return JSON.
  }
  return new Error(fallback);
}

export async function searchItunesMatches(payload: IdentifySearchRequest): Promise<IdentifySearchResponse> {
  const res = await request("/metadata/identify/search", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw await identifyError(res, "iTunes search failed");
  return await res.json();
}

export async function applyItunesMatch(payload: IdentifyApplyRequest): Promise<IdentifyApplyResponse> {
  const res = await request("/metadata/identify/apply", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw await identifyError(res, "Could not apply the selected match");
  return await res.json();
}

export async function addToQueue(
  item: string
): Promise<any> {

  const res = await request(`/query/url?q=${encodeURIComponent(item)}`, {
    method: "POST"
  });
  if (!res.ok) {
    let detail = "Failed to add to queue";
    try {
      const body = await res.json();
      if (typeof body?.detail === "string") detail = body.detail;
    } catch {
      // body was not JSON; keep the generic message
    }
    throw new Error(detail);
  }
  return res.body
}

export async function executeQueueAction(
  local_id: number,
  action: "cancel" | "delete" | "retry"
): Promise<void> {
  const res = await request(
    `/queue/downloads/action?lid=${encodeURIComponent(local_id)}&action=${encodeURIComponent(action)}`,
    { method: "POST" }
  );
  if (!res.ok) throw new Error("Failed to execute queue action");
}

export async function executeQueueBatchAction(
  local_ids: number[],
  action: QueueBatchAction,
  options?: { profile_id?: string }
): Promise<void> {
  const res = await request("/queue/downloads/batch", {
    method: "POST",
    body: JSON.stringify({ local_ids, action, ...options }),
  });
  if (!res.ok) throw new Error("Failed to execute batch action");
}

export async function clearCompletedDownloads(): Promise<void> {
  const res = await request("/queue/downloads/clear?status=Downloaded", { method: "POST" });
  if (!res.ok) throw new Error("Failed to clear completed downloads");
}

export async function clearFailedDownloads(): Promise<void> {
  const res = await request("/queue/downloads/clear?status=Failed", { method: "POST" });
  if (!res.ok) throw new Error("Failed to clear failed downloads");
}

export async function retryFailedDownloads(): Promise<void> {
  const res = await request("/queue/downloads/retryfailed", { method: "POST" });
  if (!res.ok) throw new Error("Failed to retry failed downloads");
}

export async function toggleQueuePause(): Promise<boolean> {
  throw new Error("Not implemented yet")
  const diag = await fetchSystemDiagnostics();
  const currentPaused = diag.queue.paused;
  const newPaused = !currentPaused;
  const res = await request(`/queue/downloads/pause?paused=${newPaused ? "true" : "false"}`, {
    method: "POST",
  });
  if (!res.ok) throw new Error("Failed to toggle queue pause");
  return newPaused;
}

export async function fetchAccounts(): Promise<AccountItem[]> {
  const res = await request("/accounts/get");
  if (!res.ok) throw new Error("Failed to fetch accounts");
  return await res.json();
}

export async function addAccount(
  service: string,
  credentials: { username?: string; token?: string; password?: string }
): Promise<AccountItem> {
  if (credentials.password && !credentials.token) {
    credentials.token = credentials.password
  }
  const res = await request(`/accounts/add?service=${encodeURIComponent(service)}`, {
    method: "POST",
    body: JSON.stringify(credentials),
  });
  if (!res.ok) throw new Error("Failed to add account");
  const data = await res.json();
  return data.account || data;
}

export async function removeAccount(uuid: string): Promise<boolean> {
  const res = await request(`/accounts/remove?luuid=${encodeURIComponent(uuid)}`, {
    method: "POST",
  });
  return res.ok;
}

export async function reconnectAccounts(): Promise<boolean> {
  const res = await request("/accounts/reconnect", { method: "POST" });
  return res.ok;
}

async function readErrorDetail(res: Response, fallback: string): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body?.detail === "string" && body.detail) return body.detail;
  } catch {
    // body was not JSON; keep the fallback
  }
  return fallback;
}

export async function startSpotifyDeviceAuth(): Promise<SpotifyDeviceAuthStatus> {
  const res = await request("/accounts/spotify/device-auth/start", { method: "POST" });
  if (!res.ok) {
    throw new Error(await readErrorDetail(res, "Could not get a sign-in code from Spotify."));
  }
  return await res.json();
}

/** Returns null when the server no longer knows the flow (404); treat that as expired. */
export async function getSpotifyDeviceAuthStatus(
  flowId: string
): Promise<SpotifyDeviceAuthStatus | null> {
  const res = await request(
    `/accounts/spotify/device-auth/status?flow_id=${encodeURIComponent(flowId)}`
  );
  if (res.status === 404) return null;
  if (!res.ok) throw new Error("Failed to check Spotify sign-in status");
  return await res.json();
}

export async function cancelSpotifyDeviceAuth(flowId: string): Promise<{ success: boolean }> {
  const res = await request(
    `/accounts/spotify/device-auth/cancel?flow_id=${encodeURIComponent(flowId)}`,
    { method: "POST" }
  );
  if (!res.ok) return { success: false };
  return await res.json();
}

export async function fetchYouTubeAuthenticationStatus(): Promise<YouTubeAuthenticationStatus | null> {
  const res = await request("/accounts/youtube-auth/status");
  if (!res.ok) return null;
  return await res.json();
}

export async function configureYouTubeAuthentication(
  authentication: YouTubeAuthentication
): Promise<boolean> {
  const res = await request("/accounts/youtube-auth", {
    method: "POST",
    body: JSON.stringify(authentication),
  });
  return res.ok;
}

export async function uploadYouTubeCookies(
  file: File
): Promise<YouTubeAuthenticationStatus | null> {
  const form = new FormData();
  form.append("cookies", file);
  const res = await request("/accounts/youtube-auth/upload", {
    method: "POST",
    body: form,
  });
  if (!res.ok) throw new Error("Failed to upload YouTube cookies");
  return await res.json();
}

export async function fetchAccountHealth(): Promise<AccountHealth> {
  const res = await request("/accounts/health");
  if (!res.ok) throw new Error("Failed to fetch account health");
  return await res.json();
}

export async function fetchProfiles(): Promise<DownloadProfile[]> {
  const res = await request("/profiles");
  if (!res.ok) throw new Error("Failed to fetch download profiles");
  const data = await res.json();
  return Array.isArray(data) ? data : data.profiles || [];
}

export async function saveProfile(profile: DownloadProfile): Promise<DownloadProfile> {
  const res = await request("/profiles", {
    method: "POST",
    body: JSON.stringify(profile),
  });
  if (!res.ok) throw new Error("Failed to save profile");
  return await res.json();
}

export async function deleteProfile(profileId: string): Promise<boolean> {
  const res = await request(`/profiles/${encodeURIComponent(profileId)}`, {
    method: "DELETE",
  });
  return res.ok;
}

export async function activateProfile(profileId: string): Promise<boolean> {
  const res = await request("/profiles/active", {
    method: "POST",
    body: JSON.stringify({ profile_id: profileId }),
  });
  return res.ok;
}

export async function fetchSystemDiagnostics(): Promise<SystemDiagnostics> {
  const res = await request("/system/diagnostics");
  if (!res.ok) throw new Error("Failed to fetch system diagnostics");
  return await res.json();
}

export async function fetchUpdateInfo(force = false): Promise<UpdateInfo> {
  const suffix = force ? "?force=true" : "";
  const res = await request(`/updates/check${suffix}`);
  if (!res.ok) throw new Error("Failed to check for updates");
  return await res.json();
}

export async function fetchLogs(): Promise<LogEntry[]> {
  const res = await request("/logs");
  if (!res.ok) throw new Error("Failed to fetch server logs");
  return await res.json();
}

export async function clearLogs(): Promise<void> {
  const res = await request("/logs/clear", { method: "POST" });
  if (!res.ok) throw new Error("Failed to clear server logs");
}


export async function fetchPendingQueue(): Promise<PendingQueueItem[]> {
  const res = await request("/queue/pending");
  if (!res.ok) throw new Error("Failed to fetch pending queue");
  const data = await res.json();
  const items: DownloadQueueItem[] = Array.isArray(data.items) ? data.items : Object.values(data);
  // The backend sends raw queue items, so fill in the fields the staged list reads
  return items.map((item): PendingQueueItem => ({
    ...item,
    id: String(item.local_id),
    status: item.error ? "error" : "ready",
    format: item.download_profile.format.toUpperCase(),
    bitrate: `${item.download_profile.bitrate} kbps`,
  }));
}


export async function removePendingItems(pendingIds: string[]): Promise<boolean> {
  const res = await request("/queue/pending/remove", {
    method: "POST",
    body: JSON.stringify({ local_ids: pendingIds.map(Number) }),
  });
  return res.ok;
}

export async function clearAllPending(): Promise<void> {
  const res = await request("/queue/pending/clear", { method: "POST" });
  if (!res.ok) throw new Error("Failed to clear all pending items");
}
