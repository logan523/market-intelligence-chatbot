/**
 * Phase 5C, PR-B: welcome banner API client.
 *
 * Mirrors the fetch pattern in api/history.ts — pulls backend URL from
 * window.MarketChatbot config, sets credentials:include for WP cookie
 * auth, swallows errors and returns null.
 */

import { authInit, getBackendUrl } from "./_auth";

// Phase 7D: thin alias — now attaches `Authorization: Bearer <jwt>` when
// the WP plugin emits one via `window.MarketChatbot.jwt`.
function fetchOpts(extraHeaders: Record<string, string> = {}): RequestInit {
  return authInit(extraHeaders);
}

export interface WelcomeChange {
  county: string;
  metric: string;
  change_pct: number;
  direction: "up" | "down";
  prior: number | null;
  current: number | null;
  snapshot_date: string | null;
}

export interface WelcomePayload {
  greeting: string;
  personalized: boolean;
  recent_changes: WelcomeChange[];
  /**
   * Phase 6 cross-session continuity hint.
   * Short one-liner pulled from the user's dossier — e.g.,
   * "Last time: you were comparing Anderson + Henderson for flipping."
   * null when the dossier is empty / disabled / user is anonymous.
   */
  continuity_hint: string | null;
  snapshot_date: string | null;
}

export async function fetchWelcome(): Promise<WelcomePayload | null> {
  try {
    const res = await fetch(`${getBackendUrl()}/widget/welcome`, fetchOpts());
    if (!res.ok) return null;
    return (await res.json()) as WelcomePayload;
  } catch {
    return null;
  }
}
