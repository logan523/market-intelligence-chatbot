import React, { useState, useRef, useEffect, useCallback, useLayoutEffect } from "react";
import { nextPinnedState } from "./scroll";
import { useChat } from "./hooks/useChat";
// A1/A2 (7/10): the visible working-set bar, Undo, and refine chips were
// removed — pivots are handled conversationally now. WorkingSetBar + the
// workingSet.ts helpers are no longer imported here.
import { useHistory } from "./hooks/useHistory";
import { resolveSessionConversationId } from "./api/history";
import { MessageBubble } from "./MessageBubble";
import { WelcomeExplorer } from "./WelcomeExplorer";
import { HistoryPanel } from "./HistoryPanel";
import { FeedbackModal } from "./FeedbackModal";
import { NegativeFeedbackPopup } from "./NegativeFeedbackPopup";
import { PreferencesModal } from "./PreferencesModal";
import { WelcomeBanner } from "./WelcomeBanner";
import { usePreferences } from "./hooks/usePreferences";
import { useSaved } from "./hooks/useSaved";
import { openArtifact as fetchArtifact } from "./api/saved";
import { useWelcome } from "./hooks/useWelcome";
import { useDraggable } from "./hooks/useDraggable";

// Phase 14e (5/7) — three-state panel sizing. Mirror of Widget.PanelSize.
type PanelSize = "compact" | "expanded" | "fullscreen";

interface Props {
  onClose?: () => void;
  registerCloseHandler?: (handler: () => void) => void;
  panelSize?: PanelSize;
  onCyclePanelSize?: () => void;
  /** the stakeholder off-screen fix (6/12) — the FAB's real rect, captured by
   *  Widget.tsx at click time (the FAB unmounts when the panel opens,
   *  so the panel can't measure it). Replaces the stale hardcoded
   *  FAB_WIDTH/HEIGHT constants (146px constant vs 192px real) that
   *  skewed the open-direction math. Null on non-FAB opens. */
  fabRect?: { left: number; top: number; width: number; height: number } | null;
}

export const ChatPanel: React.FC<Props> = ({ onClose, registerCloseHandler, panelSize = "expanded", onCyclePanelSize, fabRect = null }) => {
  const {
    messages,
    isLoading,
    sendMessage,
    loadConversation,
    resetChat,
    sessionId,
    expandMessage,
    collapseMessage,
    appendSavedArtifact,
  } = useChat();
  const { loadConversation: fetchConversation, startNewConversation } = useHistory();
  const { preferences, status: prefsStatus } = usePreferences();
  // Phase B (7/10): saved chats + charts/tables — capability-probed. `available`
  // stays false when SAVED_ITEMS_ENABLED is off, hiding the Save button + tab.
  const {
    available: savedAvailable,
    chats: savedChats,
    artifacts: savedArtifacts,
    starChat,
    saveTableOrChart,
    removeArtifact,
  } = useSaved();
  // W5 (7/9): county-row click → deterministic drill-down. The visible turn
  // reads like something a human would type; the typed payload guarantees the
  // free zero-LLM branch server-side ("County snapshot: " is also on the
  // chip-skip allowlist, so even the fallback path never gambles on Haiku).
  const handleDrillRow = useCallback(
    (entity: string, sourceQueryId: string | undefined) => {
      applyPinned(true);
      sendMessage(`County snapshot: ${entity}`, "answerable", {
        drillDown: { county: entity, source_query_id: sourceQueryId },
      });
    },
    [sendMessage]
  );
  const [input, setInput] = useState("");
  // Phase (6/3): ref to the composer so prefill chips can focus it after setInput.
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const [showHistory, setShowHistory] = useState(false);
  const [showFeedback, setShowFeedback] = useState(false);
  const [hasNegativeFeedback, setHasNegativeFeedback] = useState(false);
  const [showNegFeedback, setShowNegFeedback] = useState(false);
  const [activeConversationId, setActiveConversationId] = useState<string | null>(null);
  const [showPreferences, setShowPreferences] = useState(false);
  const [showPrefsNudge, setShowPrefsNudge] = useState(false);
  // Phase 7C W2.J (Apr 23 2026): Gmail-style textarea expand for long queries.
  // Normal mode: single-line auto-grow up to 120px. Expanded mode: 5 rows, no
  // cap, larger entry zone for paragraph-length multi-criteria questions.
  const [isInputExpanded, setIsInputExpanded] = useState(false);
  // Phase 7W (4/29 — the maintainer member report): only count user messages added
  // SINCE the panel was opened this time. Without this, a returning user
  // who resumes a prior conversation (Phase 7P session resume) sees the
  // "Before you go..." card pop up immediately on close — even if they
  // didn't type anything in this view session — because the resumed
  // messages already satisfy the userMsgCount >= 2 threshold. Capture
  // the count at mount; subtract from current count when deciding whether
  // to show the summary.
  const userMsgCountAtOpenRef = useRef<number>(
    messages.filter((m) => m.role === "user").length,
  );

  // Phase 14d (5/6) — draggable chat panel. The panel ref is attached
  // to the outer `.mc-panel` div; the drag-handle is the header
  // (`onPointerDown` wired below). On mobile the panel is full-screen
  // (CSS @media in main.tsx) so we disable dragging there.
  // Phase 14e (5/7) — drag also disabled in `fullscreen` size; the
  // panel covers the whole viewport so there's nothing to drag to.
  // Phase 23 (5/11) — `persistKey` saves the panel position across
  // sessions. Replaces Phase 14d's "reset on close" behavior, which
  // the maintainer flagged as a wart in the autoplan review.
  //
  // Phase 23.4 (5/12) — DYNAMIC panel direction. The panel no longer
  // persists its own position. Instead it reads the FAB's stored
  // `mc-widget-position` and computes its own initial position based
  // on which quadrant of the viewport the FAB lives in:
  //   - FAB in LEFT half → panel opens to the RIGHT
  //   - FAB in RIGHT half → panel opens to the LEFT
  //   - FAB in TOP half → panel opens DOWN
  //   - FAB in BOTTOM half → panel opens UP
  // Result: panel always opens INTO the screen, never gets cut off.
  //
  // When the user drags the panel header, the same delta is applied
  // back to the FAB's stored position so the widget anchor moves as
  // a single unit (UX-lady directive — drag one piece, the other
  // follows on next state change).
  const panelRef = useRef<HTMLDivElement>(null);
  const isMobileViewport = typeof window !== "undefined" && window.innerWidth <= 480;

  // Tracking for the panel-drag → FAB-position write-back.
  // - fabPositionAtOpenRef captures the FAB's position when this
  //   panel mounted (or last had a panelSize transition). It's the
  //   baseline we add the drag delta to.
  // - panelInitialPosRef captures the panel's computed initial
  //   position from the dynamic-direction logic. Same baseline role
  //   but for the panel side of the relationship.
  const fabPositionAtOpenRef = useRef<{ left: number; top: number } | null>(null);
  const panelInitialPosRef = useRef<{ left: number; top: number } | null>(null);

  const handlePanelDragEnd = useCallback(
    (finalPos: { left: number | null; top: number | null }) => {
      if (finalPos.left === null || finalPos.top === null) return;
      const panelBaseline = panelInitialPosRef.current;
      const fabBaseline = fabPositionAtOpenRef.current;
      if (!panelBaseline || !fabBaseline) return;
      const dx = finalPos.left - panelBaseline.left;
      const dy = finalPos.top - panelBaseline.top;
      const newFab = {
        left: fabBaseline.left + dx,
        top: fabBaseline.top + dy,
      };
      try {
        window.localStorage.setItem(
          "mc-widget-position",
          JSON.stringify(newFab),
        );
      } catch {
        // localStorage may be full or disabled; ignore.
      }
      // Update baselines so subsequent drags in this same panel
      // session compound deltas correctly (each drag is measured
      // from the previous drag-end, not the original mount).
      panelInitialPosRef.current = { left: finalPos.left, top: finalPos.top };
      fabPositionAtOpenRef.current = newFab;
    },
    [],
  );

  const drag = useDraggable(
    panelRef,
    !isMobileViewport && panelSize !== "fullscreen",
    { onDragEnd: handlePanelDragEnd },
  );

  // Phase 23.4 — compute initial panel position from FAB position +
  // viewport. Runs on mount and on panelSize transitions (because
  // panel dimensions change with size). useLayoutEffect runs
  // synchronously before paint so the user sees the computed
  // position, not a flash at the CSS default.
  useLayoutEffect(() => {
    if (panelSize === "fullscreen" || isMobileViewport) return;
    const panel = panelRef.current;
    if (!panel) return;

    // FAB CSS fallbacks — used only when Widget.tsx couldn't capture
    // the real FAB rect at open time. The REAL rect is preferred: the
    // hardcoded 146px drifted from the actual 192px FAB and skewed
    // the open-direction math (the stakeholder off-screen bug, 6/12).
    const FAB_WIDTH = fabRect?.width ?? 146;
    const FAB_HEIGHT = fabRect?.height ?? 77;
    const FAB_RIGHT_OFFSET = 24;
    const FAB_BOTTOM_OFFSET = 24;
    const GAP = 12;
    const MARGIN = 16;

    // FAB position: the real rect captured at click time wins (it
    // already reflects any dragged spot). localStorage is the fallback
    // for opens where no rect was captured; CSS default last.
    let fabPos: { left: number; top: number };
    if (fabRect) {
      fabPos = { left: fabRect.left, top: fabRect.top };
    } else {
      try {
        const raw = window.localStorage.getItem("mc-widget-position");
        if (raw) {
          const parsed = JSON.parse(raw);
          if (
            typeof parsed?.left === "number" &&
            typeof parsed?.top === "number" &&
            isFinite(parsed.left) &&
            isFinite(parsed.top)
          ) {
            fabPos = { left: parsed.left, top: parsed.top };
          } else {
            throw new Error("invalid");
          }
        } else {
          throw new Error("none");
        }
      } catch {
        fabPos = {
          left: window.innerWidth - FAB_RIGHT_OFFSET - FAB_WIDTH,
          top: window.innerHeight - FAB_BOTTOM_OFFSET - FAB_HEIGHT,
        };
      }
    }
    // A saved/captured spot from a larger window can sit outside the
    // current viewport — clamp the anchor itself before deriving.
    fabPos.left = Math.max(0, Math.min(window.innerWidth - FAB_WIDTH, fabPos.left));
    fabPos.top = Math.max(0, Math.min(window.innerHeight - FAB_HEIGHT, fabPos.top));
    fabPositionAtOpenRef.current = fabPos;

    // the stakeholder off-screen fix (6/12) — measure with offsetWidth/offsetHeight,
    // NOT getBoundingClientRect(): this effect runs while the 0.25s
    // `mc-panel-in` entry animation has the panel at scale(0.9), and the
    // bounding rect returns the SCALED size (10% small). The clamp then
    // allowed positions that the full-size panel overflows — reproduced
    // at the default FAB spot as ~40px off the right edge on every open.
    // offsetWidth/offsetHeight return the layout box, transform-immune.
    const panelWidth = panel.offsetWidth;
    const panelHeight = panel.offsetHeight;
    const fabCenterX = fabPos.left + FAB_WIDTH / 2;
    const fabCenterY = fabPos.top + FAB_HEIGHT / 2;
    const openRight = fabCenterX < window.innerWidth / 2;
    const openDown = fabCenterY < window.innerHeight / 2;

    let panelLeft = openRight
      ? fabPos.left
      : fabPos.left + FAB_WIDTH - panelWidth;
    let panelTop = openDown
      ? fabPos.top + FAB_HEIGHT + GAP
      : fabPos.top - GAP - panelHeight;

    // Clamp into viewport with a small margin on every edge so the
    // panel is fully visible (or as close as the panel size allows
    // — viewports smaller than the panel get the panel at MARGIN).
    const maxLeft = window.innerWidth - MARGIN - panelWidth;
    const maxTop = window.innerHeight - MARGIN - panelHeight;
    panelLeft = Math.max(MARGIN, Math.min(maxLeft, panelLeft));
    panelTop = Math.max(MARGIN, Math.min(maxTop, panelTop));

    const initial = { left: panelLeft, top: panelTop };
    panelInitialPosRef.current = initial;
    drag.setPosition(initial);
    // We intentionally omit `drag.setPosition` from deps — it's a
    // stable React state setter.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [panelSize, isMobileViewport, fabRect]);

  // the stakeholder off-screen fix (6/12) — re-clamp on window resize. Shrinking
  // the window (or moving the browser to a smaller display) used to
  // strand an open panel outside the new viewport with no way back
  // short of closing it. Baselines shift by the same delta so a later
  // header-drag still writes the right FAB position back to storage.
  useEffect(() => {
    if (panelSize === "fullscreen" || isMobileViewport) return;
    const MARGIN = 16;
    const onResize = () => {
      const panel = panelRef.current;
      if (!panel) return;
      const left = panel.offsetLeft;
      const top = panel.offsetTop;
      const maxLeft = window.innerWidth - MARGIN - panel.offsetWidth;
      const maxTop = window.innerHeight - MARGIN - panel.offsetHeight;
      const newLeft = Math.max(MARGIN, Math.min(maxLeft, left));
      const newTop = Math.max(MARGIN, Math.min(maxTop, top));
      if (newLeft === left && newTop === top) return;
      const dx = newLeft - left;
      const dy = newTop - top;
      if (panelInitialPosRef.current) {
        panelInitialPosRef.current = {
          left: panelInitialPosRef.current.left + dx,
          top: panelInitialPosRef.current.top + dy,
        };
      }
      if (fabPositionAtOpenRef.current) {
        fabPositionAtOpenRef.current = {
          left: fabPositionAtOpenRef.current.left + dx,
          top: fabPositionAtOpenRef.current.top + dy,
        };
      }
      drag.setPosition({ left: newLeft, top: newTop });
    };
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
    // drag.setPosition is a stable state setter.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [panelSize, isMobileViewport]);

  // Phase 23 (5/11) — fullscreen no longer wipes the drag offset.
  // While fullscreen is active the CSS `!important` rules in main.tsx
  // pin the panel to `0,0` regardless of inline style, so the saved
  // offset is invisible. When the user exits fullscreen, the panel
  // returns to its persisted position (or default if none saved).
  // Pre-Phase 23 we called `drag.reset()` here, which clobbered the
  // user's chosen spot every time they maximized.
  // Phase 5C, PR-B: welcome banner for returning users / first-time global outliers.
  const welcome = useWelcome();
  const [welcomeDismissed, setWelcomeDismissed] = useState<boolean>(
    () => sessionStorage.getItem("mc-welcome-dismissed") === "1"
  );
  const dismissWelcome = () => {
    setWelcomeDismissed(true);
    sessionStorage.setItem("mc-welcome-dismissed", "1");
  };
  const bottomRef = useRef<HTMLDivElement>(null);
  // the stakeholder 6/29 "stuck on scroll" — track whether the user is pinned to the bottom
  // so streaming doesn't fight a user who scrolled up. `nextPinnedState` (./scroll)
  // is the unit-tested hysteresis machine; the effect below auto-scrolls only when
  // the SYNCHRONOUS isPinnedRef (below) says so.
  const messagesRef = useRef<HTMLDivElement>(null);
  // WS5 #6 (6/30) — while WE are programmatically smooth-scrolling, ignore the
  // onScroll handler so the in-flight scroll position can't flip isPinnedToBottom
  // to false mid-animation (the feedback loop the eng-review flagged).
  const isAutoScrollingRef = useRef(false);
  // 7/11 — remember the last scrollTop so we can tell a USER scroll (moves up)
  // from our own programmatic auto-scroll (only ever moves down to the bottom).
  const prevScrollTopRef = useRef(0);
  const [isPinnedToBottom, setIsPinnedToBottom] = useState(true);
  // the maintainer QA 7/21-22 — the autoscroll effect must read the pin state SYNCHRONOUSLY.
  // `isPinnedToBottom` (React state) lags a frame; during a fast stream the next
  // token's autoscroll fired before a scroll-up's unpin committed and snapped the
  // view back to the bottom, so only a fling past the 80px band escaped ("sticky to
  // the bottom, you have to scroll up a lot"). `isPinnedRef` mirrors the state but
  // is written in the SAME tick as the wheel/scroll/touch gesture, so the effect
  // sees the unpin on the very next token. `applyPinned` is the single writer that
  // keeps the ref (read by the effect) and the state (drives the ↓ Latest button)
  // in lockstep.
  const isPinnedRef = useRef(true);
  const applyPinned = useCallback((next: boolean) => {
    isPinnedRef.current = next;
    setIsPinnedToBottom(next);
  }, []);
  const handleMessagesScroll = useCallback(() => {
    const el = messagesRef.current;
    if (!el) return;
    // Drive the pin state from the HYSTERESIS machine (scroll.ts nextPinnedState):
    // re-pin ONLY at the true bottom, unpin on a clear upward move or when clearly
    // away, hold in the neutral band. Covers EVERY scroll input (wheel, scrollbar
    // drag, keyboard, touch) because the upward-move check runs before the
    // programmatic guard. `wasPinned` comes from the ref, never the lagging state,
    // so the re-pin-within-80px feedback loop that made this sticky is gone.
    const prev = prevScrollTopRef.current;
    prevScrollTopRef.current = el.scrollTop;
    const next = nextPinnedState({
      scrollHeight: el.scrollHeight,
      scrollTop: el.scrollTop,
      clientHeight: el.clientHeight,
      prevScrollTop: prev,
      wasPinned: isPinnedRef.current,
      isProgrammatic: isAutoScrollingRef.current,
    });
    if (next !== isPinnedRef.current) applyPinned(next);
  }, [applyPinned]);
  const jumpToLatest = useCallback(() => {
    applyPinned(true);
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, []);

  // Onboarding nudge: after 3+ conversations without preferences, suggest setup.
  // Phase 13.5.3 (5/4) — fixes the stakeholder's recurring "Set up your defaults
  // keeps showing" complaint:
  //  1. Only fire on prefsStatus === "empty" (NOT "error" or "loading").
  //     Pre-13.5.3 the API fallback returned EMPTY_PREFERENCES on any
  //     HTTP error, so a single transient API failure made the nudge
  //     re-appear even after the user had saved prefs.
  //  2. Dismissal flag moved to localStorage (was sessionStorage) so it
  //     survives tab close + browser restart. Pre-13.5.3 the user had
  //     to dismiss the popup every session.
  useEffect(() => {
    // Only the unambiguous "user has no prefs saved" state triggers the nudge.
    // "loading" / "error" are transient and shouldn't fire it.
    if (prefsStatus !== "empty") return;
    if (localStorage.getItem("mc-prefs-nudge-dismissed-v2") === "1") return;
    const conversationCount = parseInt(
      localStorage.getItem("mc-conversation-count") || "0"
    );
    if (conversationCount >= 3) {
      setShowPrefsNudge(true);
    }
  }, [prefsStatus]);

  const dismissPrefsNudge = () => {
    setShowPrefsNudge(false);
    // Persistent across browser sessions (was sessionStorage pre-13.5.3).
    localStorage.setItem("mc-prefs-nudge-dismissed-v2", "1");
  };

  // Auto-scroll to the newest content ONLY when the user is already at the
  // bottom. Pre-6/29 this fired scrollIntoView on every streamed token
  // unconditionally, so a user who scrolled up to read got dragged back down
  // ("stuck on scroll"). Sending a message re-pins (see handleSubmit/handlePreset).
  useEffect(() => {
    // Gate on the SYNCHRONOUS ref, not the lagging state — that one-frame lag WAS
    // the sticky bug (see isPinnedRef above). isPinnedToBottom stays in the deps so
    // re-pinning (applyPinned(true) on send / ↓ Latest) re-runs this and resumes
    // following the stream.
    if (!isPinnedRef.current) return;
    const el = messagesRef.current;
    if (!el) return;
    // the stakeholder 7/20 #2 — INSTANT jump to the bottom (was a per-token SMOOTH animation
    // that kept `isAutoScrollingRef` armed for the whole stream and re-pinned the
    // view on its own late settle events). An instant jump has no animation window.
    isAutoScrollingRef.current = true;
    el.scrollTop = el.scrollHeight;
    // The programmatic scroll fires its `scroll` event asynchronously; release
    // the guard on the next frame once it has landed. (handleMessagesScroll is
    // unpin-only, so even a mistimed release cannot re-pin.)
    const raf = requestAnimationFrame(() => {
      isAutoScrollingRef.current = false;
    });
    return () => cancelAnimationFrame(raf);
  }, [messages, isPinnedToBottom]);

  // M10 (the stakeholder #6) — a user gesture (wheel up / touch) means the human is taking
  // over. Release the auto-scroll guard immediately, and on an upward wheel unpin
  // right away, so scrolling up mid-stream works even while tokens keep arriving
  // (a single successful unpin makes the auto-scroll effect early-return until the
  // user sends again or taps ↓ Latest). Reuses the tested `nextPinnedState` for touch.
  useEffect(() => {
    const el = messagesRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      isAutoScrollingRef.current = false;
      // Scrolling up = the user is reading back. applyPinned writes isPinnedRef
      // SYNCHRONOUSLY, so the very next streamed token's autoscroll effect sees the
      // unpin and does NOT yank — no fling past the band required (the maintainer's trackpad
      // repro). This is the fix the prior setIsPinnedToBottom(false) couldn't be:
      // the state update lagged a frame and the token won the race.
      if (e.deltaY < 0) applyPinned(false);
    };
    const onTouchStart = () => {
      isAutoScrollingRef.current = false;
    };
    // 7/11 touch parity — the real "stuck, can't scroll up" fix. A mouse wheel
    // carries deltaY so onWheel can detect "scrolling up" and unpin directly;
    // touch has no deltaY, and onTouchStart only released the guard, never
    // unpinning. So on a touch device (iPad / touchscreen laptop / phone) every
    // streamed token re-armed the auto-scroll guard and yanked the view back to
    // the bottom — reproducible on touch, invisible on a trackpad (why the maintainer
    // couldn't repro but the stakeholder could). On touchmove, recompute the pinned state
    // from the ACTUAL scroll position, bypassing the guard, so a finger drag-up
    // past the threshold unpins immediately and the auto-scroll effect (:382)
    // early-returns. Reuses the unit-tested nextPinnedState — no new scroll math.
    const onTouchMove = () => {
      isAutoScrollingRef.current = false;
      const elNow = messagesRef.current;
      if (!elNow) return;
      // Same hysteresis + synchronous ref write as the scroll handler (a finger
      // drag is always a user gesture, never programmatic). prevScrollTopRef is
      // owned by the scroll handler; read it here so an upward drag unpins even
      // where touch devices coalesce their scroll events.
      const next = nextPinnedState({
        scrollHeight: elNow.scrollHeight,
        scrollTop: elNow.scrollTop,
        clientHeight: elNow.clientHeight,
        prevScrollTop: prevScrollTopRef.current,
        wasPinned: isPinnedRef.current,
        isProgrammatic: false,
      });
      if (next !== isPinnedRef.current) applyPinned(next);
    };
    el.addEventListener("wheel", onWheel, { passive: true });
    el.addEventListener("touchstart", onTouchStart, { passive: true });
    el.addEventListener("touchmove", onTouchMove, { passive: true });
    return () => {
      el.removeEventListener("wheel", onWheel);
      el.removeEventListener("touchstart", onTouchStart);
      el.removeEventListener("touchmove", onTouchMove);
    };
  }, [applyPinned]);

  // WS4 D2 (6/30) — click-to-drill: ChartRenderer fires a window "mc:send-prompt"
  // event when a chart bar is clicked; turn it into a chat message (and re-pin,
  // since the user just asked something new). The listener lives here because
  // ChatPanel owns sendMessage; window events cross the Shadow DOM boundary.
  useEffect(() => {
    const handler = (ev: Event) => {
      const text = (ev as CustomEvent<{ text?: string }>).detail?.text;
      if (typeof text === "string" && text.trim()) {
        applyPinned(true);
        sendMessage(text);
      }
    };
    window.addEventListener("mc:send-prompt", handler);
    return () => window.removeEventListener("mc:send-prompt", handler);
  }, [sendMessage]);

  // Increment the conversation count once per session (for onboarding nudge).
  useEffect(() => {
    if (messages.length >= 2 && !sessionStorage.getItem("mc-session-counted")) {
      const current = parseInt(localStorage.getItem("mc-conversation-count") || "0");
      localStorage.setItem("mc-conversation-count", String(current + 1));
      sessionStorage.setItem("mc-session-counted", "1");
    }
  }, [messages.length]);

  // Phase 5B Commit 2: after the first round-trip on a fresh session, resolve
  // the backend conversation_id so we can show the farewell summary card on
  // close. Idempotent — runs once per fresh session, skipped if loaded.
  useEffect(() => {
    if (activeConversationId) return; // already known
    if (messages.length < 2 || isLoading) return; // wait for first full turn
    let cancelled = false;
    (async () => {
      const convId = await resolveSessionConversationId(sessionId);
      if (!cancelled && convId) setActiveConversationId(convId);
    })();
    return () => {
      cancelled = true;
    };
  }, [messages.length, isLoading, activeConversationId, sessionId]);

  // WS3-L2 (7/9): tracks the last prefill chip's { prefix, intent } so a send
  // can carry the chip's known intent (backend skips Haiku classify) — but only
  // when the composer text STILL starts with the chip prefix (the user edits it).
  const chipHintRef = useRef<{ prefix: string; intent: string } | null>(null);
  const _chipHintFor = (text: string): string | undefined =>
    chipHintRef.current && text.startsWith(chipHintRef.current.prefix)
      ? chipHintRef.current.intent
      : undefined;
  // B5 (7/10): follow-up chips riding a known deterministic prefix send the
  // intent hint so the backend's chip-skip resolves them — a tap must never
  // gamble on raw classification (live-caught: "County snapshot: Coffee, GA"
  // read as an address lookup without the hint). Mirrors the backend's
  // _CHIP_PREFIX_TO_INTENT allowlist; the backend re-validates the prefix.
  const _FOLLOWUP_PREFIX_INTENTS: Array<[string, string]> = [
    ["County snapshot: ", "answerable"],
    ["Market snapshot for: ", "answerable"],
  ];
  const handleFollowupChip = (text: string) => {
    const hit = _FOLLOWUP_PREFIX_INTENTS.find(([p]) => text.startsWith(p));
    sendMessage(text, hit?.[1]);
  };
  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (input.trim()) {
      applyPinned(true); // sending always returns the view to the latest
      sendMessage(input, _chipHintFor(input));
      chipHintRef.current = null;
      setInput("");
    }
  };

  const handlePreset = (query: string) => {
    applyPinned(true);
    sendMessage(query);
  };

  // Phase B (7/10) — save a chart/table from an answer's action row. Auto-label
  // is computed in MessageBubble; here we persist it and refresh the Saved tab.
  const handleSaveArtifact = useCallback(
    async (queryId: string, label: string) => {
      const res = await saveTableOrChart(queryId, label, activeConversationId);
      return res.ok ? { ok: true } : { ok: false, error: res.error };
    },
    [saveTableOrChart, activeConversationId],
  );

  // Phase B (7/10) — reopen a saved chart/table: re-run its DSL LIVE server-side
  // and append the fresh result as a new assistant message. Closes the panel
  // and scrolls to the newly rendered view.
  const handleOpenArtifact = useCallback(
    async (artifactId: string) => {
      setShowHistory(false);
      const res = await fetchArtifact(artifactId);
      if (res.ok) {
        appendSavedArtifact({
          response: res.artifact.response,
          charts: res.artifact.charts,
          metadata: res.artifact.metadata,
        });
        applyPinned(true);
      }
    },
    [appendSavedArtifact],
  );

  // Phase (6/3, the stakeholder): prefill chips (e.g. "Comp a parcel") drop a starter into
  // the composer and focus it so the user appends the APN/address, instead of
  // sending immediately. Cursor goes to the end of the prefilled text.
  const handlePrefill = (text: string, intent: string) => {
    // WS3-L2 (7/9): remember the chip's intent + exact prefix for the eventual send.
    chipHintRef.current = { prefix: text, intent };
    // Focus synchronously (do not depend on rAF, which is throttled when the
    // tab isn't focused), set the value via state, then move the cursor to the
    // end once the controlled value has committed.
    inputRef.current?.focus();
    setInput(text);
    requestAnimationFrame(() => {
      const el = inputRef.current;
      if (el) el.setSelectionRange(el.value.length, el.value.length);
    });
  };

  const handleSelectConversation = useCallback(
    async (id: string) => {
      const detail = await fetchConversation(id);
      if (detail && detail.messages.length > 0) {
        // the stakeholder 6/29 (#1) — ADOPT the loaded conversation's own session so new
        // turns continue THIS chat, not the current one. WS5 hardening (6/30):
        // REFUSE a blank/undefined session_id instead of falling back to the
        // current session (the old `?? sessionId` re-introduced the merge bug
        // whenever the API returned no session_id). Refuse + leave the history
        // panel open so the user can pick another.
        const adoptedSessionId = detail.session_id;
        if (!adoptedSessionId) {
          console.warn(
            "[MI] history: conversation is missing session_id; refusing to load to avoid merging it into the current chat.",
          );
          return;
        }
        loadConversation(
          detail.messages.map((m) => ({
            id: m.id,
            role: m.role as "user" | "assistant",
            content: m.content,
            // Phase 14.8.4 (5/7) — pass query_metadata through so the
            // widget can restore Expand/Export buttons on historic chats.
            query_metadata: m.query_metadata ?? null,
            // Phase 40 (5/19, a reviewer Bug B) — pass persisted chart specs
            // through so MessageBubble can re-render ChartRenderer on
            // history reload (was: marker text rendered as plain prose).
            charts: m.charts ?? null,
          })),
          adoptedSessionId,
        );
        setActiveConversationId(id);
        applyPinned(true); // WS5 #6 — scroll the loaded chat to its bottom
      }
      setShowHistory(false);
    },
    [fetchConversation, loadConversation]
  );

  const handleNewChat = useCallback(async () => {
    // Phase 7W.2 (4/30): "New Chat" no longer triggers the feedback modal.
    // the maintainer/team decided one feedback collection point on close, not two.
    // Clicking "New Chat" means the user is committed to continuing work —
    // interrupting them with a star-rating modal at that moment was friction
    // at the wrong point in the flow.
    const newId = await startNewConversation();
    if (newId) {
      resetChat(newId);
      setActiveConversationId(null);
      // Reset the baseline — fresh chat starts a new view session.
      userMsgCountAtOpenRef.current = 0;
    }
    setShowHistory(false);
  }, [startNewConversation, resetChat]);

  const handleRequestClose = useCallback(() => {
    if (hasNegativeFeedback) {
      setShowNegFeedback(true);
      return;
    }
    // Phase 7W.2 (4/30): on close with a real multi-turn conversation,
    // show the FeedbackModal (5-star rating + optional comment) — replaces
    // the prior SessionSummaryCard which was informational only and didn't
    // collect any feedback. Threshold + view-session baseline (Phase 7W)
    // unchanged: only fire when the user sent 2+ messages in THIS view
    // session. Returning users who immediately close a resumed conversation
    // (Phase 7P) skip the modal because their fresh-message count is 0.
    const userMsgCount = messages.filter((m) => m.role === "user").length;
    const userMsgsThisView = userMsgCount - userMsgCountAtOpenRef.current;
    if (activeConversationId && userMsgsThisView >= 2) {
      setShowFeedback(true);
      return;
    }
    onClose?.();
  }, [hasNegativeFeedback, onClose, messages, activeConversationId]);

  useEffect(() => {
    registerCloseHandler?.(handleRequestClose);
  }, [registerCloseHandler, handleRequestClose]);

  // Phase 14d (5/6) — apply the dragged offset as inline style. When the
  // user hasn't dragged (left/top both null), default CSS positioning
  // applies (`bottom: 92px; right: 24px`). Once dragged, we override with
  // explicit top/left and clear the right/bottom anchors so the panel
  // tracks the cursor cleanly.
  const draggedStyle: React.CSSProperties =
    drag.position.left !== null && drag.position.top !== null
      ? {
          left: drag.position.left,
          top: drag.position.top,
          right: "auto",
          bottom: "auto",
        }
      : {};

  // Phase 14e (5/7) — compose the panel className from panelSize.
  // `mc-panel--expanded` keeps Phase 7L's larger size; `mc-panel--fullscreen`
  // is the new full-viewport mode. Both classes are mutually exclusive
  // (only one applies per render), so CSS specificity is straightforward.
  const sizeClass =
    panelSize === "fullscreen" ? " mc-panel--fullscreen" :
    panelSize === "expanded" ? " mc-panel--expanded" : "";

  if (showHistory) {
    return (
      <div className={`mc-panel${sizeClass}`} ref={panelRef} style={draggedStyle}>
        <HistoryPanel
          onSelectConversation={handleSelectConversation}
          onNewChat={handleNewChat}
          onClose={() => setShowHistory(false)}
          dragHandlePointerDown={drag.onPointerDown}
          // Phase B (7/10): Saved tab + star toggle only when the backend surface exists.
          savedAvailable={savedAvailable}
          savedChats={savedAvailable ? savedChats : undefined}
          savedArtifacts={savedAvailable ? savedArtifacts : undefined}
          onStarChat={savedAvailable ? starChat : undefined}
          onOpenArtifact={savedAvailable ? handleOpenArtifact : undefined}
          onDeleteArtifact={savedAvailable ? removeArtifact : undefined}
        />
      </div>
    );
  }

  return (
    <div
      className={`mc-panel${sizeClass}${drag.isDragging ? " mc-panel--dragging" : ""}`}
      ref={panelRef}
      style={draggedStyle}
    >
      {/* Header — Phase 14d (5/6) drag handle. Pointer events on the
          header start a drag; child buttons (close, expand, history,
          prefs) have their own click handlers which don't trigger drag
          because `useDraggable` ignores button-typed targets. */}
      <div className="mc-panel-header" onPointerDown={drag.onPointerDown}>
        {/* Phase 2.2 (Jun 2 2026): BETA badge removed per the stakeholder. The chatbot
            is moving to the main page and graduating out of beta. */}
        <div className="mc-header-logo-col">
          <div className="mc-header-logo">
            <svg viewBox="0 0 24 24" className="mc-header-logo-icon">
              <rect x="3" y="14" width="4" height="7" rx="1" />
              <rect x="10" y="10" width="4" height="11" rx="1" />
              <rect x="17" y="6" width="4" height="15" rx="1" />
            </svg>
          </div>
        </div>
        <div className="mc-header-info">
          <div className="mc-header-name-row">
            <span className="mc-header-name">Market Intelligence</span>
          </div>
          <div className="mc-header-subtitle">Market Intelligence</div>
        </div>
        <button
          className="mc-header-history-btn"
          onClick={() => setShowHistory(true)}
          aria-label="Chat history"
          title="Chat history"
        >
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <circle cx="12" cy="12" r="10" />
            <polyline points="12 6 12 12 16 14" />
          </svg>
        </button>
        <button
          className="mc-header-prefs-btn"
          onClick={() => setShowPreferences(true)}
          aria-label="Preferences"
          title="Preferences"
        >
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <circle cx="12" cy="12" r="3" />
            <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
          </svg>
        </button>
        {onCyclePanelSize && (
          <button
            className="mc-header-expand-btn"
            onClick={onCyclePanelSize}
            aria-label={
              panelSize === "compact" ? "Expand panel" :
              panelSize === "expanded" ? "Maximize panel" :
              "Shrink panel"
            }
            title={
              panelSize === "compact" ? "Expand" :
              panelSize === "expanded" ? "Maximize" :
              "Restore"
            }
          >
            <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              {panelSize === "compact" && (
                /* Phase 14e: compact → expanded — outward arrows (existing icon) */
                <>
                  <polyline points="15 3 21 3 21 9" />
                  <polyline points="9 21 3 21 3 15" />
                  <line x1="21" y1="3" x2="14" y2="10" />
                  <line x1="3" y1="21" x2="10" y2="14" />
                </>
              )}
              {panelSize === "expanded" && (
                /* Phase 14e: expanded → fullscreen — four corner brackets,
                   the universal "fullscreen" icon (video players, browsers).
                   Solid-square v1 read as a stop button — the maintainer flagged 5/7. */
                <>
                  <polyline points="3 9 3 3 9 3" />
                  <polyline points="15 3 21 3 21 9" />
                  <polyline points="21 15 21 21 15 21" />
                  <polyline points="9 21 3 21 3 15" />
                </>
              )}
              {panelSize === "fullscreen" && (
                /* Phase 14e: fullscreen → compact — overlapping squares (restore-down) */
                <>
                  <rect x="3" y="7" width="14" height="14" rx="1" />
                  <polyline points="7 7 7 3 21 3 21 17 17 17" />
                </>
              )}
            </svg>
          </button>
        )}
        <div className="mc-header-status">
          <span className="mc-header-status-dot" />
          live
        </div>
        {/* Phase 14e (5/7) — in-panel close X. Always visible (consistent
            UX across all sizes), and required in fullscreen where the FAB
            is covered by the panel. Sits at the far right of the header
            via `margin-left: auto` in the CSS. */}
        <button
          className="mc-header-close-btn"
          onClick={() => handleRequestClose()}
          aria-label="Close chat"
          title="Close"
        >
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <line x1="18" y1="6" x2="6" y2="18" />
            <line x1="6" y1="6" x2="18" y2="18" />
          </svg>
        </button>
      </div>

      {/* Messages */}
      <div className="mc-messages" ref={messagesRef} onScroll={handleMessagesScroll}>
        {/* Phase 5C, PR-B: welcome banner — only on empty state, only when
            data is ready, only if not dismissed in this session. Shows
            either a personalized "since you were here" or global outliers
            fallback, with snapshot date in the headline (no staleness lie). */}
        {messages.length === 0
          && welcome.status === "ready"
          && welcome.payload
          && (welcome.payload.recent_changes?.length ?? 0) > 0
          && !welcomeDismissed && (
          <WelcomeBanner
            payload={welcome.payload}
            onDismiss={dismissWelcome}
            // B4 (7/10): rows pay off the return — a tap runs the market
            // snapshot via the chip-skip prefix (deterministic, no Haiku gamble).
            onRowTap={(county) =>
              sendMessage(`Market snapshot for: ${county}`, "answerable")
            }
          />
        )}
        {messages.length === 0 && (
          <WelcomeExplorer onSelect={handlePreset} onPrefill={handlePrefill} disabled={isLoading} preferences={preferences} />
        )}
        {messages.map((msg) => (
          <MessageBubble
            key={msg.id}
            message={msg}
            onFollowup={handleFollowupChip}
            // 8/3 — replay the ORIGINAL send, recorded on this bubble when the
            // turn started. The first version walked backwards to the nearest
            // user message and re-sent its text; that dropped chipIntent and
            // the drill-down payload, so retrying a chip turn re-entered full
            // classification — the exact gamble those hints exist to prevent.
            // No handler when the send wasn't captured, so the button simply
            // does not render rather than guessing.
            onRetry={
              msg.role === "assistant" &&
              msg.status === "error" &&
              !msg.notRetryable &&
              msg.sourceSend?.text
                ? () => {
                    // Match every other send path: return the view to the
                    // latest so the retried answer streams into sight.
                    applyPinned(true);
                    const s = msg.sourceSend!;
                    sendMessage(s.text, s.chipIntent, s.extra);
                  }
                : undefined
            }
            retryDisabled={isLoading}
            // A2 (7/10): the clickable refine chips were removed — filters now
            // change through plain conversation ("only counties over 40%
            // sell-through"), not a chip rail. No onRefine → none render.
            // Phase B (7/10): Save button on chart/table answers (capability-gated).
            onSave={savedAvailable ? handleSaveArtifact : undefined}
            onDrillRow={handleDrillRow}
            onNegativeFeedback={() => setHasNegativeFeedback(true)}
            onExpand={expandMessage}
            onCollapse={collapseMessage}
          />
        ))}
        <div ref={bottomRef} />
      </div>
      {/* the stakeholder 6/29 — when the user has scrolled up during a stream, offer a way
          back to the newest content instead of silently dragging them down. */}
      {!isPinnedToBottom && messages.length > 0 && (
        <button
          type="button"
          className="mc-jump-latest"
          onClick={jumpToLatest}
          aria-label="Jump to latest"
        >
          ↓ Latest
        </button>
      )}

      {/* A1 (7/10): the visible working-set bar + Undo were removed in the
          conversational-cleanup review. The bot now resets filters on explicit
          pivots (new state / query type / "forget the filters") through
          conversation alone, so there's no bar to clear and no Undo button.
          The backend still emits active_filters (harmless; feeds the dark W5
          drill capability) — it just isn't rendered. */}

      {/* Input */}
      <form className={`mc-input-area${isInputExpanded ? " mc-input-area--expanded" : ""}`} onSubmit={handleSubmit}>
        <textarea
          ref={inputRef}
          className="mc-input"
          // 8/3 — the placeholder is the only name this field had, and a
          // placeholder is not an accessible name (it disappears on input and
          // several screen readers skip it outright).
          aria-label="Ask about any market"
          placeholder={isInputExpanded ? "Take your time..." : "Ask about any market..."}
          value={input}
          onChange={(e) => {
            setInput(e.target.value);
            if (!isInputExpanded) {
              // Auto-grow: reset then set to scrollHeight, capped at max-height CSS
              e.target.style.height = "auto";
              e.target.style.height = Math.min(e.target.scrollHeight, 120) + "px";
            }
          }}
          onKeyDown={(e) => {
            // Enter submits, Shift+Enter inserts newline (standard chat UX).
            // Phase 45d (5/21, a reviewer): explicit branch + IME composing guard
            // so Shift+Enter reliably falls through to the browser's default
            // newline insertion and Enter during IME composition (CJK input
            // candidate selection) doesn't accidentally send the message.
            if (e.key !== "Enter") return;
            if ((e.nativeEvent as KeyboardEvent).isComposing) return;
            if (e.shiftKey) {
              // Let the browser insert a literal newline.
              return;
            }
            e.preventDefault();
            if (input.trim() && !isLoading) {
              applyPinned(true);
              sendMessage(input, _chipHintFor(input));
              chipHintRef.current = null;
              setInput("");
              // Reset height after send
              if (!isInputExpanded) {
                (e.currentTarget as HTMLTextAreaElement).style.height = "auto";
              }
            }
          }}
          disabled={isLoading}
          maxLength={500}
          rows={isInputExpanded ? 5 : 1}
        />
        {/* Phase 7C W2.J: Gmail-style expand/collapse for the input area. */}
        <button
          className="mc-input-expand-btn"
          type="button"
          onClick={() => setIsInputExpanded((v) => !v)}
          aria-label={isInputExpanded ? "Shrink input" : "Expand input"}
          title={isInputExpanded ? "Shrink input" : "Expand for longer questions"}
        >
          <svg viewBox="0 0 24 24" width="14" height="14">
            {isInputExpanded ? (
              // Collapse glyph: two inward arrows
              <>
                <polyline points="4 14 10 14 10 20" />
                <polyline points="20 10 14 10 14 4" />
              </>
            ) : (
              // Expand glyph: two outward arrows
              <>
                <polyline points="15 3 21 3 21 9" />
                <polyline points="9 21 3 21 3 15" />
                <line x1="21" y1="3" x2="14" y2="10" />
                <line x1="3" y1="21" x2="10" y2="14" />
              </>
            )}
          </svg>
        </button>
        <button
          className="mc-send-btn"
          type="submit"
          disabled={isLoading || !input.trim()}
          aria-label="Send"
        >
          <svg viewBox="0 0 24 24">
            <line x1="22" y1="2" x2="11" y2="13" />
            <polygon points="22 2 15 22 11 13 2 9 22 2" />
          </svg>
        </button>
      </form>

      {/* Feedback modal — Phase 7W.2 (4/30): only triggered from close
          (handleRequestClose). After the user submits, skips, or dismisses,
          we both hide the modal AND close the panel (the trigger context
          implies they intended to leave). */}
      {showFeedback && activeConversationId && (
        <FeedbackModal
          conversationId={activeConversationId}
          onClose={() => {
            setShowFeedback(false);
            onClose?.();
          }}
        />
      )}

      {/* Negative feedback popup (shown on close after thumbs-down) */}
      {showNegFeedback && (
        <NegativeFeedbackPopup
          conversationId={activeConversationId || sessionId}
          onClose={() => { setShowNegFeedback(false); onClose?.(); }}
        />
      )}

      {/* Preferences modal */}
      {showPreferences && (
        <PreferencesModal
          onClose={() => setShowPreferences(false)}
          dragHandlePointerDown={drag.onPointerDown}
        />
      )}

      {/* Phase 7W.2 (4/30): SessionSummaryCard removed from close flow.
          The FeedbackModal above replaces it — collects an actual rating
          instead of a bullet recap. SessionSummaryCard.tsx is preserved
          for now in case we want a separate recap-only button later. */}

      {/* Onboarding nudge — shown inline above the input after 3+ conversations */}
      {showPrefsNudge && !showPreferences && (
        <div className="mc-prefs-nudge">
          <span className="mc-prefs-nudge-text">
            Set your defaults once so you don't have to repeat them every time.
          </span>
          <button
            className="mc-prefs-nudge-cta"
            onClick={() => {
              setShowPreferences(true);
              dismissPrefsNudge();
            }}
          >
            Set up
          </button>
          <button
            className="mc-prefs-nudge-dismiss"
            onClick={dismissPrefsNudge}
            aria-label="Dismiss"
          >
            ×
          </button>
        </div>
      )}
    </div>
  );
};
