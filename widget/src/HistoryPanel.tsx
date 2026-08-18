import React, { useEffect, useMemo, useState } from "react";
import { useHistory } from "./hooks/useHistory";
import { ConversationSummary } from "./api/history";
import type { SavedArtifact, SavedChat } from "./api/saved";

interface Props {
  onSelectConversation: (id: string) => void;
  onNewChat: () => void;
  onClose: () => void;
  /** Phase 23.5 — drag handle. ChatPanel passes its useDraggable
   *  onPointerDown so the history header can re-position the panel
   *  in this view (the regular .mc-panel-header isn't rendered when
   *  history is open). */
  dragHandlePointerDown?: (e: React.PointerEvent) => void;
  // Phase B (7/10) — saved items share this panel via a "Chats | Saved"
  // segmented header (replaced the W4 "Chats | Pinned"). All props absent while
  // the backend saved surface is off → no tab, panel byte-identical to pre-B.
  savedChats?: SavedChat[];
  savedArtifacts?: SavedArtifact[];
  savedAvailable?: boolean;
  onStarChat?: (conversationId: string, saved: boolean) => Promise<boolean> | boolean;
  onOpenArtifact?: (artifactId: string) => void;
  onDeleteArtifact?: (artifactId: string) => Promise<boolean> | boolean;
}

function formatDate(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  const now = new Date();
  const diffMs = now.getTime() - d.getTime();
  const diffMins = Math.floor(diffMs / 60000);
  if (diffMins < 1) return "Just now";
  if (diffMins < 60) return `${diffMins}m ago`;
  const diffHrs = Math.floor(diffMins / 60);
  if (diffHrs < 24) return `${diffHrs}h ago`;
  const diffDays = Math.floor(diffHrs / 24);
  if (diffDays < 7) return `${diffDays}d ago`;
  return d.toLocaleDateString();
}

export const HistoryPanel: React.FC<Props> = ({
  onSelectConversation,
  onNewChat,
  onClose,
  dragHandlePointerDown,
  savedChats,
  savedArtifacts,
  savedAvailable,
  onStarChat,
  onOpenArtifact,
  onDeleteArtifact,
}) => {
  const {
    conversations, isLoadingList, isLoadingMore, hasMore,
    listError, loadMoreError, loadConversations, loadMore, removeConversation,
  } = useHistory();
  const [deletingId, setDeletingId] = useState<string | null>(null);
  // Phase B: which segment is showing. The Saved tab only exists when the
  // saved-items capability probe succeeded.
  const [tab, setTab] = useState<"chats" | "saved">("chats");
  const showSavedTab = savedAvailable === true;
  const savedCount = (savedChats?.length ?? 0) + (savedArtifacts?.length ?? 0);
  // Which conversations are starred (drives the ☆/★ toggle in the Chats list).
  const starredIds = useMemo(
    () => new Set((savedChats ?? []).map((c) => c.id)),
    [savedChats],
  );

  useEffect(() => {
    loadConversations();
  }, [loadConversations]);

  const handleDelete = async (e: React.MouseEvent, conv: ConversationSummary) => {
    e.stopPropagation();
    setDeletingId(conv.id);
    await removeConversation(conv.id);
    setDeletingId(null);
  };

  const handleStar = async (e: React.MouseEvent, convId: string) => {
    e.stopPropagation();
    if (!onStarChat) return;
    await onStarChat(convId, !starredIds.has(convId));
  };

  const handleArtifactDelete = async (e: React.MouseEvent, art: SavedArtifact) => {
    e.stopPropagation();
    if (!onDeleteArtifact) return;
    setDeletingId(art.id);
    await onDeleteArtifact(art.id);
    setDeletingId(null);
  };

  return (
    <div className="mc-history-panel">
      {/* Header */}
      <div className="mc-history-header" onPointerDown={dragHandlePointerDown}>
        <button className="mc-history-back" onClick={onClose} aria-label="Back to chat">
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <polyline points="15 18 9 12 15 6" />
          </svg>
        </button>
        {showSavedTab ? (
          <span className="mc-history-title mc-history-tabs">
            <button
              className={`mc-history-tab${tab === "chats" ? " mc-history-tab--active" : ""}`}
              onClick={() => setTab("chats")}
            >
              Chats
            </button>
            <button
              className={`mc-history-tab${tab === "saved" ? " mc-history-tab--active" : ""}`}
              onClick={() => setTab("saved")}
            >
              Saved{savedCount ? ` (${savedCount})` : ""}
            </button>
          </span>
        ) : (
          <span className="mc-history-title">Chat History</span>
        )}
        <button className="mc-history-new-btn" onClick={onNewChat} aria-label="New chat">
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <line x1="12" y1="5" x2="12" y2="19" />
            <line x1="5" y1="12" x2="19" y2="12" />
          </svg>
        </button>
      </div>

      {/* Phase B — Saved tab: starred chats + saved charts/tables (reuses the
          .mc-history-item chrome). Chats reopen normally; artifacts re-run live. */}
      {showSavedTab && tab === "saved" ? (
        <div className="mc-history-list">
          {savedCount === 0 && (
            <div className="mc-history-empty">
              Nothing saved yet — tap “☆ Save” under any chart or table, or the
              star on a chat, and it’ll live here.
            </div>
          )}
          {(savedArtifacts ?? []).map((art) => (
            <div
              key={art.id}
              className="mc-history-item"
              onClick={() => onOpenArtifact?.(art.id)}
            >
              <div className="mc-history-item-content">
                <div className="mc-history-item-title">📊 {art.label}</div>
                <div className="mc-history-item-meta">
                  Saved {art.table_kind === "comp" ? "comps" : "view"} · {formatDate(art.created_at)}
                </div>
              </div>
              {onDeleteArtifact && (
                <button
                  className="mc-history-item-delete"
                  onClick={(e) => handleArtifactDelete(e, art)}
                  disabled={deletingId === art.id}
                  aria-label="Delete saved item"
                >
                  <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <polyline points="3 6 5 6 21 6" />
                    <path d="M19 6v14a2 2 0 01-2 2H7a2 2 0 01-2-2V6m3 0V4a2 2 0 012-2h4a2 2 0 012 2v2" />
                  </svg>
                </button>
              )}
            </div>
          ))}
          {(savedChats ?? []).map((chat) => (
            <div
              key={chat.id}
              className="mc-history-item"
              onClick={() => onSelectConversation(chat.id)}
            >
              <div className="mc-history-item-content">
                <div className="mc-history-item-title">★ {chat.title}</div>
                <div className="mc-history-item-meta">
                  {chat.message_count} messages · {formatDate(chat.ended_at)}
                </div>
              </div>
              {onStarChat && (
                <button
                  className="mc-history-item-delete"
                  onClick={(e) => handleStar(e, chat.id)}
                  aria-label="Remove from saved"
                  title="Remove from saved"
                >
                  ★
                </button>
              )}
            </div>
          ))}
        </div>
      ) : (
      <div className="mc-history-list">
        {isLoadingList && (
          <div className="mc-history-empty">Loading...</div>
        )}
        {/* Phase 45i (5/24, a reviewer issue #7) — auth-aware empty state.
            Pre-45i a stale JWT produced a 401 that fetchConversations
            swallowed into an empty array; the panel rendered "No
            conversations yet" — silent auth failure. The discriminated
            ConversationsResult now lets us branch on listError so the
            user sees a refresh-and-sign-in prompt instead. Copy is
            verbatim from csv.ts:98 / chat.ts:37 for consistency. */}
        {!isLoadingList && listError === "unauthorized" && (
          <div className="mc-history-empty">
            Your session expired. Please refresh the page and sign in again.
          </div>
        )}
        {!isLoadingList && listError === "network" && (
          <div className="mc-history-empty">
            Couldn't load your conversation history. Please try again in a moment.
          </div>
        )}
        {!isLoadingList && !listError && conversations.length === 0 && (
          <div className="mc-history-empty">No conversations yet</div>
        )}
        {conversations.map((conv) => (
          <div
            key={conv.id}
            className="mc-history-item"
            onClick={() => onSelectConversation(conv.id)}
          >
            <div className="mc-history-item-content">
              <div className="mc-history-item-title">{conv.title}</div>
              <div className="mc-history-item-meta">
                {conv.message_count} messages · {formatDate(conv.ended_at)}
              </div>
            </div>
            {/* Phase B — star toggle (only when the saved surface exists). */}
            {showSavedTab && onStarChat && (
              <button
                className={`mc-history-item-star${starredIds.has(conv.id) ? " mc-history-item-star--active" : ""}`}
                onClick={(e) => handleStar(e, conv.id)}
                aria-label={starredIds.has(conv.id) ? "Remove from saved" : "Save this chat"}
                title={starredIds.has(conv.id) ? "Saved" : "Save this chat"}
              >
                {starredIds.has(conv.id) ? "★" : "☆"}
              </button>
            )}
            <button
              className="mc-history-item-delete"
              onClick={(e) => handleDelete(e, conv)}
              disabled={deletingId === conv.id}
              aria-label="Delete conversation"
            >
              <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <polyline points="3 6 5 6 21 6" />
                <path d="M19 6v14a2 2 0 01-2 2H7a2 2 0 01-2-2V6m3 0V4a2 2 0 012-2h4a2 2 0 012 2v2" />
              </svg>
            </button>
          </div>
        ))}
        {/* the stakeholder 6/29 — reach conversations past the first page (the "some are
            missing" complaint: the list used to fetch only the first 20). */}
        {!isLoadingList && !listError && hasMore && (
          <button
            className="mc-history-load-more"
            onClick={loadMore}
            disabled={isLoadingMore}
          >
            {isLoadingMore
              ? "Loading…"
              : loadMoreError
                ? "Couldn't load more — Retry"
                : "Load more"}
          </button>
        )}
      </div>
      )}
    </div>
  );
};
