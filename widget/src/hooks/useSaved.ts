// Phase B (7/10) — saved chats + saved charts/tables state. Replaced usePins.
// `available` starts false and flips true only when the backend surface exists
// (SAVED_ITEMS_ENABLED) — every Save affordance gates on it. Mirrors useHistory.
import { useCallback, useEffect, useState } from "react";
import {
  deleteArtifact,
  listSaved,
  saveArtifact,
  saveChat,
  type SavedArtifact,
  type SavedChat,
} from "../api/saved";

export function useSaved() {
  const [available, setAvailable] = useState(false);
  const [chats, setChats] = useState<SavedChat[]>([]);
  const [artifacts, setArtifacts] = useState<SavedArtifact[]>([]);
  const [status, setStatus] = useState<"idle" | "loading" | "ready" | "error">("idle");

  const refresh = useCallback(async () => {
    setStatus("loading");
    const res = await listSaved();
    if (res.ok) {
      setAvailable(true);
      setChats(res.chats);
      setArtifacts(res.artifacts);
      setStatus("ready");
    } else if (res.error === "unavailable") {
      setAvailable(false);
      setStatus("ready");
    } else {
      setStatus("error");
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const starChat = useCallback(
    async (conversationId: string, saved: boolean) => {
      const ok = await saveChat(conversationId, saved);
      if (ok) void refresh();
      return ok;
    },
    [refresh],
  );

  const saveTableOrChart = useCallback(
    async (queryId: string, label: string, sourceConversationId?: string | null) => {
      const res = await saveArtifact(queryId, label, sourceConversationId);
      if (res.ok) void refresh();
      return res;
    },
    [refresh],
  );

  const removeArtifact = useCallback(async (artifactId: string) => {
    const ok = await deleteArtifact(artifactId);
    if (ok) setArtifacts((prev) => prev.filter((a) => a.id !== artifactId));
    return ok;
  }, []);

  return {
    available,
    chats,
    artifacts,
    status,
    refresh,
    starChat,
    saveTableOrChart,
    removeArtifact,
  };
}
