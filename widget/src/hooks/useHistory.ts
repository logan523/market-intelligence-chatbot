import { useState, useCallback } from "react";
import {
  fetchConversations,
  fetchConversation,
  deleteConversation,
  createNewConversation,
  ConversationSummary,
  ConversationDetail,
} from "../api/history";

// Phase 45i (5/24, a reviewer issue #7) — error state from the
// discriminated fetchConversations result; HistoryPanel branches on
// this to show the session-expired message instead of "No
// conversations yet".
export type HistoryListError = "unauthorized" | "network" | null;

export function useHistory() {
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [isLoadingList, setIsLoadingList] = useState(false);
  const [isLoadingMore, setIsLoadingMore] = useState(false);
  const [hasMore, setHasMore] = useState(false);
  const [listError, setListError] = useState<HistoryListError>(null);
  // the stakeholder 6/30 — a FAILED "Load more" must NOT nuke the already-loaded list. This is
  // a LOCAL error (existing conversations stay visible; the button offers a retry).
  // Only the INITIAL load failure sets the global listError (which hides the panel).
  const [loadMoreError, setLoadMoreError] = useState(false);

  // the stakeholder 6/29 — conversations past the first page were "missing" because the
  // panel only ever fetched page 0 with no way to load more.
  const PAGE_SIZE = 20;

  const loadConversations = useCallback(async () => {
    setIsLoadingList(true);
    setListError(null);
    try {
      const result = await fetchConversations(PAGE_SIZE, 0);
      if (result.ok) {
        setConversations(result.conversations);
        setHasMore(result.conversations.length === PAGE_SIZE);
      } else {
        setConversations([]);
        setHasMore(false);
        setListError(result.error);
      }
    } finally {
      setIsLoadingList(false);
    }
  }, []);

  // the stakeholder 6/29 — load more so conversations beyond the first 20 are reachable.
  // WS5 hardening (6/30) — GROW-THE-WINDOW: re-fetch the first
  // (length + PAGE_SIZE) and REPLACE the list, rather than fetching the next
  // offset page and appending. The list is ordered `ended_at desc` (a MUTABLE
  // order — continuing a chat bumps it to the top), so offset paging could skip
  // or duplicate a row that moves between requests. A growing prefix-fetch is
  // always internally consistent. Cheap at the <100-conversation scale;
  // keyset/cursor pagination is the >500 upgrade.
  const loadMore = useCallback(async () => {
    setIsLoadingMore(true);
    setLoadMoreError(false);
    try {
      const want = conversations.length + PAGE_SIZE;
      const result = await fetchConversations(want, 0);
      if (result.ok) {
        setConversations(result.conversations);
        setHasMore(result.conversations.length === want);
      } else {
        // Non-destructive (the stakeholder 6/30): KEEP the loaded list and the global
        // listError clear (so the whole panel doesn't vanish behind a
        // "couldn't load history" banner), and KEEP hasMore so the button
        // stays as a retry. Was: setHasMore(false) + setListError(...) — a
        // single failed page wiped the user's visible history (the HIGH bug).
        setLoadMoreError(true);
      }
    } finally {
      setIsLoadingMore(false);
    }
  }, [conversations.length]);

  const loadConversation = useCallback(
    async (id: string): Promise<ConversationDetail | null> => {
      return await fetchConversation(id);
    },
    []
  );

  const removeConversation = useCallback(async (id: string) => {
    const ok = await deleteConversation(id);
    if (ok) {
      setConversations((prev) => prev.filter((c) => c.id !== id));
    }
    return ok;
  }, []);

  const startNewConversation = useCallback(async (): Promise<string | null> => {
    const sessionId = await createNewConversation();
    return sessionId;
  }, []);

  return {
    conversations,
    isLoadingList,
    isLoadingMore,
    hasMore,
    listError,
    loadMoreError,
    loadConversations,
    loadMore,
    loadConversation,
    removeConversation,
    startNewConversation,
  };
}
