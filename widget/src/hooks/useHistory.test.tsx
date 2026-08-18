/**
 * WS5 (#1) — useHistory grow-the-window pagination. The list is ordered
 * `ended_at desc` (mutable), so offset paging could skip/dupe a bumped row.
 * loadMore now re-fetches a growing PREFIX (offset 0) and replaces the list.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { renderHook, act } from "@testing-library/react";

const fetchConversations = vi.fn();
vi.mock("../api/history", () => ({
  fetchConversations: (...args: unknown[]) => fetchConversations(...args),
  fetchConversation: vi.fn(),
  startNewConversation: vi.fn(),
}));

import { useHistory } from "./useHistory";

const mk = (n: number) =>
  Array.from({ length: n }, (_, i) => ({
    id: `c${i}`,
    title: `t${i}`,
    message_count: 1,
    started_at: null,
    ended_at: null,
  }));

describe("useHistory — grow-the-window pagination (#1)", () => {
  beforeEach(() => fetchConversations.mockReset());

  it("loadMore re-fetches the first (length + PAGE_SIZE) at offset 0 and replaces", async () => {
    fetchConversations.mockResolvedValueOnce({ ok: true, conversations: mk(20) });
    const { result } = renderHook(() => useHistory());
    await act(async () => {
      await result.current.loadConversations();
    });
    expect(result.current.conversations).toHaveLength(20);
    expect(fetchConversations).toHaveBeenLastCalledWith(20, 0);

    fetchConversations.mockResolvedValueOnce({ ok: true, conversations: mk(40) });
    await act(async () => {
      await result.current.loadMore();
    });
    // Grow-the-window: request 40 at offset 0 (NOT 20 at offset 20).
    expect(fetchConversations).toHaveBeenLastCalledWith(40, 0);
    expect(result.current.conversations).toHaveLength(40);
    // A consistent prefix — no skips, no duplicates.
    expect(new Set(result.current.conversations.map((c) => c.id)).size).toBe(40);
  });

  it("hasMore is false when fewer than requested come back (last page)", async () => {
    fetchConversations.mockResolvedValueOnce({ ok: true, conversations: mk(7) });
    const { result } = renderHook(() => useHistory());
    await act(async () => {
      await result.current.loadConversations();
    });
    expect(result.current.hasMore).toBe(false);
  });

  it("a failed loadMore keeps the loaded list (no wipe, no panel error) + flags retry (#1, the stakeholder 6/30)", async () => {
    fetchConversations.mockResolvedValueOnce({ ok: true, conversations: mk(20) });
    const { result } = renderHook(() => useHistory());
    await act(async () => {
      await result.current.loadConversations();
    });
    expect(result.current.conversations).toHaveLength(20);

    // The next page FAILS. This must NOT wipe the 20 already-loaded conversations
    // or trip the whole-panel "couldn't load history" banner (the HIGH bug).
    fetchConversations.mockResolvedValueOnce({ ok: false, error: "network" });
    await act(async () => {
      await result.current.loadMore();
    });
    expect(result.current.conversations).toHaveLength(20); // list preserved
    expect(result.current.listError).toBeNull();           // panel-wide error NOT set
    expect(result.current.loadMoreError).toBe(true);       // local retry flag instead
  });
});
