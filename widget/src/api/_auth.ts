/**
 * Shared auth helper for all widget → backend fetch calls.
 *
 * Phase 7D (2026-04-24) — WP JWT auth swap. WordPress's /users/me started
 * returning 401 on cookie-only auth (X-WP-Nonce required). a reviewer's WP plugin
 * now emits a JWT via wp_localize_script; we attach it as
 * `Authorization: Bearer <jwt>` on every backend call.
 *
 * Dual-path during rollout: also keep `credentials: "include"` so the legacy
 * cookie flow still works for dev/staging where the JWT isn't yet plumbed.
 * Backend prefers JWT when both are present.
 *
 * All four widget API clients (chat, history, welcome, preferences) should
 * use `authInit` instead of reimplementing the same credentials toggle.
 */

// Phase 2 (5/27) — map page context parcel. Set by the host page via
// window.MarketChatbot.contextParcel or MC_CHATBOT_UPDATE_CONTEXT().
export interface ContextParcel {
  apn?: string;
  address?: string;
  county?: string;
  state?: string;
  lat?: number;
  lon?: number;
}

interface ChatbotConfig {
  backendUrl?: string;
  devMode?: boolean;
  jwt?: string;
  adminKey?: string;
  contextParcel?: ContextParcel | null;
}

export function getChatbotConfig(): ChatbotConfig {
  return ((window as unknown as Record<string, unknown>).MarketChatbot as ChatbotConfig) ?? {};
}

export function getBackendUrl(): string {
  return getChatbotConfig().backendUrl ?? "http://localhost:8000";
}

export function isDevMode(): boolean {
  return getChatbotConfig().devMode === true;
}

/**
 * Build RequestInit with auth headers + cookie credentials populated.
 * Pass any extra headers (Content-Type, X-Session-ID, etc.) as `extraHeaders`.
 */
export function authInit(extraHeaders: Record<string, string> = {}): RequestInit {
  const cfg = getChatbotConfig();
  const headers: Record<string, string> = { ...extraHeaders };
  if (cfg.jwt) {
    headers["Authorization"] = `Bearer ${cfg.jwt}`;
  }
  const init: RequestInit = { headers };
  if (!isDevMode()) {
    init.credentials = "include" as RequestCredentials;
  }
  return init;
}
