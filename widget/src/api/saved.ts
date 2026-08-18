// Phase B (7/10) — saved chats + saved charts/tables API client. Replaced
// api/pins.ts. The backend surface is flag-gated (SAVED_ITEMS_ENABLED, default
// ON): a 404 on list is the capability probe — the widget hides every Save
// affordance if the flag is off. Mirrors api/history.ts's sentinel pattern.
import { authInit, getBackendUrl } from "./_auth";
import type { ChartConfig } from "../ChartRenderer";
import type { QueryMetadata } from "../hooks/useChat";

export interface SavedChat {
  id: string;
  title: string | null;
  message_count: number;
  started_at: string | null;
  ended_at: string | null;
  is_saved: boolean;
}

export interface SavedArtifact {
  id: string;
  label: string;
  table_kind: string;
  source_conversation_id: string | null;
  created_at: string | null;
}

export type SavedListResult =
  | { ok: true; chats: SavedChat[]; artifacts: SavedArtifact[] }
  | { ok: false; error: "unavailable" | "unauthorized" | "network" };

export async function listSaved(): Promise<SavedListResult> {
  try {
    const res = await fetch(`${getBackendUrl()}/chat/saved`, authInit());
    if (res.status === 404) return { ok: false, error: "unavailable" };
    if (res.status === 401) return { ok: false, error: "unauthorized" };
    if (!res.ok) return { ok: false, error: "network" };
    const data = (await res.json()) as { chats: SavedChat[]; artifacts: SavedArtifact[] };
    return { ok: true, chats: data.chats ?? [], artifacts: data.artifacts ?? [] };
  } catch {
    return { ok: false, error: "network" };
  }
}

/** Star / un-star a conversation. Returns true on success. */
export async function saveChat(conversationId: string, saved: boolean): Promise<boolean> {
  try {
    const init = authInit({ "Content-Type": "application/json" });
    const res = await fetch(`${getBackendUrl()}/chat/save-chat`, {
      method: "POST",
      ...init,
      body: JSON.stringify({ conversation_id: conversationId, saved }),
    });
    return res.ok;
  } catch {
    return false;
  }
}

export type SaveArtifactResult =
  | { ok: true; artifact: SavedArtifact }
  | { ok: false; error: string };

/** Save an answer's chart/table by its query_id (stored as DSL, re-run live). */
export async function saveArtifact(
  queryId: string, label: string, sourceConversationId?: string | null,
): Promise<SaveArtifactResult> {
  try {
    const init = authInit({ "Content-Type": "application/json" });
    const res = await fetch(`${getBackendUrl()}/chat/save-artifact`, {
      method: "POST",
      ...init,
      body: JSON.stringify({
        query_id: queryId,
        label,
        source_conversation_id: sourceConversationId ?? null,
      }),
    });
    if (!res.ok) {
      let detail = "Couldn't save this view.";
      try {
        detail = ((await res.json()) as { detail?: string }).detail || detail;
      } catch {
        // keep the fallback copy
      }
      return { ok: false, error: detail };
    }
    return { ok: true, artifact: (await res.json()) as SavedArtifact };
  } catch {
    return { ok: false, error: "Network error — try again." };
  }
}

export async function deleteArtifact(artifactId: string): Promise<boolean> {
  try {
    const res = await fetch(`${getBackendUrl()}/chat/saved-artifact/${artifactId}`, {
      method: "DELETE",
      ...authInit(),
    });
    return res.ok;
  } catch {
    return false;
  }
}

export interface OpenedArtifact {
  id: string;
  label: string;
  response: string;
  charts?: ChartConfig[];
  metadata?: QueryMetadata;
  query_id: string;
  table_kind: string;
  source_conversation_id: string | null;
}

export type OpenArtifactResult =
  | { ok: true; artifact: OpenedArtifact }
  | { ok: false; error: string };

/** Re-run a saved chart/table LIVE and return the fresh rendered payload. */
export async function openArtifact(artifactId: string): Promise<OpenArtifactResult> {
  try {
    const res = await fetch(
      `${getBackendUrl()}/chat/saved-artifact/${artifactId}`,
      authInit(),
    );
    if (!res.ok) {
      let detail = "Couldn't refresh this saved view.";
      try {
        detail = ((await res.json()) as { detail?: string }).detail || detail;
      } catch {
        // keep the fallback copy
      }
      return { ok: false, error: detail };
    }
    return { ok: true, artifact: (await res.json()) as OpenedArtifact };
  } catch {
    return { ok: false, error: "Network error — try again." };
  }
}
