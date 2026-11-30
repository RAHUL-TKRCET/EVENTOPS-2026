/**
 * EVENTOPS 2026 centralized API configuration and browser client.
 * Keep requests same-origin-safe: only send JSON Content-Type when a JSON body
 * exists, and never send empty auth/tenant headers.
 */
const RAW_API_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL ||
  process.env.NEXT_PUBLIC_API_URL ||
  "http://localhost:5000/api/v1";

export const API_BASE_URL = RAW_API_URL.replace(/\/+$/, "");
const REQUEST_TIMEOUT_MS = 30_000;

export function getAuthToken(): string | null {
  if (typeof window !== "undefined") {
    return localStorage.getItem("eventops_token") || sessionStorage.getItem("eventops_token");
  }
  return null;
}

export function getActiveOrganizationId(): string | null {
  if (typeof window !== "undefined") {
    return localStorage.getItem("eventops_org_id");
  }
  return null;
}

export function getAuthHeaders(extraHeaders: Record<string, string> = {}): Record<string, string> {
  const token = getAuthToken();
  const orgId = getActiveOrganizationId();
  const headers: Record<string, string> = { ...extraHeaders };

  if (token) headers.Authorization = `Bearer ${token}`;
  if (orgId) headers["x-organization-id"] = orgId;
  return headers;
}

export type ApiRequestError = Error & {
  status?: number;
  code?: string;
  endpoint?: string;
  requestId?: string;
  cause?: unknown;
};

function isFormDataBody(body: BodyInit | null | undefined): boolean {
  return typeof FormData !== "undefined" && body instanceof FormData;
}

function isJsonBody(body: BodyInit | null | undefined): boolean {
  return typeof body === "string" && !isFormDataBody(body);
}

function buildRequestHeaders(options: RequestInit): Headers {
  const headers = new Headers(getAuthHeaders());
  new Headers(options.headers).forEach((value, key) => headers.set(key, value));

  // Public API wrappers historically passed Authorization: "" to suppress
  // credentials. Remove empty values instead of sending an empty auth header.
  if (!headers.get("authorization")?.trim()) headers.delete("authorization");
  if (!headers.get("x-organization-id")?.trim()) headers.delete("x-organization-id");

  // Content-Type on a GET/HEAD request causes an unnecessary CORS preflight.
  // Browser-managed multipart boundaries must also remain untouched.
  if (isJsonBody(options.body) && !headers.has("content-type")) {
    headers.set("Content-Type", "application/json");
  }
  if (!options.body) headers.delete("content-type");

  return headers;
}

export async function apiRequest<T = any>(endpoint: string, options: RequestInit = {}): Promise<T> {
  const cleanEndpoint = endpoint.startsWith("/") ? endpoint : `/${endpoint}`;
  const url = `${API_BASE_URL}${cleanEndpoint}`;
  const headers = buildRequestHeaders(options);
  const controller = new AbortController();
  const callerSignal = options.signal;
  let timedOut = false;

  const abortFromCaller = () => controller.abort(callerSignal?.reason);
  if (callerSignal?.aborted) {
    abortFromCaller();
  } else {
    callerSignal?.addEventListener("abort", abortFromCaller, { once: true });
  }

  const timeoutId = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, REQUEST_TIMEOUT_MS);

  let response: Response;
  try {
    response = await fetch(url, {
      ...options,
      headers,
      signal: controller.signal,
    });
  } catch (cause) {
    const abortedByCaller = Boolean(callerSignal?.aborted);
    const message = cause instanceof Error ? cause.message : String(cause);
    const failure = new Error(
      timedOut
        ? `The API request timed out after ${REQUEST_TIMEOUT_MS / 1000} seconds. Endpoint: ${url}`
        : abortedByCaller
          ? `The API request was cancelled. Endpoint: ${url}`
          : `The browser could not complete the API request. Check network access, CORS preflight, TLS, and backend availability. Endpoint: ${url}. Browser detail: ${message}`
    ) as ApiRequestError;
    failure.name = "ApiRequestError";
    failure.code = timedOut ? "REQUEST_TIMEOUT" : abortedByCaller ? "REQUEST_ABORTED" : "NETWORK_ERROR";
    failure.endpoint = url;
    failure.cause = cause;
    throw failure;
  } finally {
    clearTimeout(timeoutId);
    callerSignal?.removeEventListener("abort", abortFromCaller);
  }

  if (!response.ok) {
    let errorDetail = `HTTP ${response.status} ${response.statusText}`;
    let errorCode: string | undefined;
    try {
      const body = await response.json();
      const detail = body?.detail;
      if (typeof detail === "string") {
        errorDetail = detail;
      } else if (detail && typeof detail === "object") {
        errorCode = typeof detail.code === "string" ? detail.code : undefined;
        const parts: string[] = [];
        if (typeof detail.message === "string") parts.push(detail.message);
        if (Array.isArray(detail.problems)) {
          parts.push(...detail.problems.filter((item: unknown): item is string => typeof item === "string"));
        }
        if (Array.isArray(detail.dependencies) && detail.dependencies.every((item: unknown) => typeof item === "string")) {
          parts.push(`Linked records: ${detail.dependencies.join(", ")}.`);
        }
        if (typeof detail.nextStep === "string") parts.push(detail.nextStep);
        errorDetail = parts.join(" ") || JSON.stringify(detail);
      } else if (typeof body?.message === "string" || typeof body?.error === "string") {
        errorDetail = body.message || body.error;
      }
    } catch {
      // Keep the HTTP status and status text when the response is not JSON.
    }

    if (response.status === 401 && headers.has("authorization") && typeof window !== "undefined") {
      // Only clear a session when a request carrying its token is rejected.
      localStorage.removeItem("eventops_token");
      localStorage.removeItem("eventops_org_id");
      localStorage.removeItem("eventops_event_id");
      sessionStorage.removeItem("eventops_token");
      window.dispatchEvent(new CustomEvent("eventops:session-expired"));
    }

    const failure = new Error(errorDetail) as ApiRequestError;
    failure.name = "ApiRequestError";
    failure.status = response.status;
    failure.endpoint = url;
    failure.requestId = response.headers.get("x-request-id") || response.headers.get("request-id") || undefined;
    if (errorCode) failure.code = errorCode;
    throw failure;
  }

  if (response.status === 204) return {} as T;
  return response.json();
}
