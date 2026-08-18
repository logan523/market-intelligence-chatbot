import React from "react";
import ReactDOM from "react-dom/client";
import { Widget } from "./Widget";

function mount() {
  const container = document.createElement("div");
  container.id = "market-chatbot-root";
  document.body.appendChild(container);

  // Use Shadow DOM for CSS isolation
  const shadow = container.attachShadow({ mode: "open" });

  // Load DM Mono + Syne fonts into host document (font-face propagates into Shadow DOM)
  if (!document.querySelector('link[href*="fonts.googleapis.com/css2?family=DM+Mono"]')) {
    const fontLink = document.createElement("link");
    fontLink.rel = "stylesheet";
    fontLink.href = "https://fonts.googleapis.com/css2?family=DM+Mono:wght@400;500&family=Syne:wght@600;700;800&display=swap";
    document.head.appendChild(fontLink);
  }

  // Inject styles into shadow DOM
  const styleEl = document.createElement("style");
  styleEl.textContent = getStyles();
  shadow.appendChild(styleEl);

  const mountPoint = document.createElement("div");
  shadow.appendChild(mountPoint);

  ReactDOM.createRoot(mountPoint).render(
    <React.StrictMode>
      <Widget />
    </React.StrictMode>
  );
}

function getStyles(): string {
  return `
    /* ===== Market Intelligence — Dark Theme ===== */

    /* --- FAB (pill shape when closed, circle X when open) --- */
    .mc-fab {
      position: fixed;
      bottom: 24px;
      right: 24px;
      display: flex;
      align-items: center;
      gap: 10px;
      padding: 10px 18px 10px 14px;
      border-radius: 28px;
      border: 1px solid #1e3320;
      background: #0d160d;
      color: #d8eeda;
      cursor: pointer;
      z-index: 99999;
      box-shadow: 0 4px 24px rgba(0,0,0,0.5);
      transition: transform 0.2s, box-shadow 0.2s;
      font-family: 'DM Mono', monospace;
      /* Phase 23 (5/11) — FAB is draggable. touch-action:none lets
         pointer-events capture cleanly on touch devices instead of
         being hijacked by the browser's native scroll gesture.
         user-select:none prevents the FAB text from highlighting on
         a press-and-hold while the user is deciding click vs drag.
         The click-vs-drag heuristic (5px threshold in useDraggable)
         preserves the open-on-click behavior. */
      touch-action: none;
      user-select: none;
    }
    .mc-fab:hover { transform: translateY(-2px); box-shadow: 0 8px 32px rgba(0,0,0,0.6); }
    /* Phase 23 — visual feedback during active drag. Suppresses the
       hover lift (the FAB tracks the cursor now, no need for the
       hint) and elevates the shadow so it reads as "lifted off the
       page" while moving. transition:none avoids fighting the
       per-pointermove inline-style updates. */
    .mc-fab--dragging {
      cursor: grabbing;
      transform: none !important;
      box-shadow: 0 24px 64px rgba(0, 0, 0, 0.7);
      transition: none;
    }
    .mc-fab--close {
      padding: 12px;
      border-radius: 50%;
      width: 48px;
      height: 48px;
      justify-content: center;
    }
    .mc-fab-icon {
      width: 20px;
      height: 20px;
      fill: #4a9e5c;
      stroke: none;
      flex-shrink: 0;
    }
    .mc-fab--close .mc-fab-icon {
      fill: none;
      stroke: #d8eeda;
      stroke-width: 2;
      stroke-linecap: round;
      stroke-linejoin: round;
    }
    .mc-fab-text {
      display: flex;
      flex-direction: column;
      line-height: 1.2;
    }
    .mc-fab-title {
      font-family: 'Syne', sans-serif;
      font-weight: 700;
      font-size: 13px;
    }
    .mc-fab-sub {
      font-size: 10px;
      color: #7a9f7a;
      display: flex;
      align-items: center;
      gap: 5px;
      letter-spacing: 0.05em;
    }
    .mc-fab-dot {
      width: 6px;
      height: 6px;
      border-radius: 50%;
      background: #4a9e5c;
      animation: mc-pulse 2s infinite;
    }
    @keyframes mc-pulse {
      0%, 100% { opacity: 1; box-shadow: 0 0 0 0 rgba(74,158,92,0.4); }
      50% { opacity: 0.8; box-shadow: 0 0 0 4px rgba(74,158,92,0); }
    }

    /* --- Panel --- */
    .mc-panel {
      position: fixed;
      bottom: 92px;
      right: 24px;
      width: 340px;
      height: 440px;
      background: #0a110a;
      border: 1px solid #1e3320;
      border-radius: 16px;
      box-shadow: 0 16px 48px rgba(0,0,0,0.6);
      display: flex;
      flex-direction: column;
      z-index: 99998;
      overflow: hidden;
      font-family: 'DM Mono', monospace;
      animation: mc-panel-in 0.25s ease-out;
      transform-origin: bottom right;
      transition: width 0.2s ease, height 0.2s ease;
    }
    .mc-panel--expanded {
      width: min(640px, calc(100vw - 48px));
      height: min(720px, calc(100vh - 120px));
    }
    /* Phase 14e (5/7) — fullscreen panel mode. Panel covers the whole
       viewport; FAB is hidden by the panel (in-panel close button takes
       over). Border + radius removed for the edge-to-edge look. */
    .mc-panel--fullscreen {
      top: 0 !important;
      left: 0 !important;
      right: 0 !important;
      bottom: 0 !important;
      width: 100vw !important;
      height: 100vh !important;
      border-radius: 0;
      border: none;
      box-shadow: none;
    }
    @keyframes mc-panel-in {
      from { opacity: 0; transform: scale(0.9) translateY(10px); }
      to { opacity: 1; transform: scale(1) translateY(0); }
    }

    @media (max-width: 480px) {
      .mc-panel, .mc-panel--expanded, .mc-panel--fullscreen {
        bottom: 0;
        right: 0;
        width: 100%;
        height: 100%;
        border-radius: 0;
        border: none;
      }
      /* Phase 23 — drag is disabled on mobile (useDraggable
         enabled flag flips off when viewport <= 480px). Reset
         touch-action so the FAB respects the OS native scroll/
         tap gesture handling. */
      .mc-fab {
        bottom: 16px;
        right: 16px;
        touch-action: auto;
        user-select: auto;
      }
    }

    /* --- Header --- */
    .mc-panel-header {
      display: flex;
      align-items: center;
      padding: 14px 16px;
      background: #0d160d;
      border-bottom: 1px solid #1e3320;
      /* Phase 14d (5/6) — drag handle. cursor:move signals drag
         affordance; user-select:none prevents the panel header text
         from highlighting on accidental drag-start. Inner buttons
         override these (cursor:pointer, etc.) so they still feel
         like buttons. */
      cursor: move;
      user-select: none;
      touch-action: none;
    }
    .mc-panel--dragging {
      /* Slight elevation while dragging — gives the user feedback
         that the panel is responding to their pointer. */
      box-shadow: 0 24px 64px rgba(0, 0, 0, 0.7);
      transition: none; /* override the default 0.2s width/height transition */
    }
    .mc-panel--dragging .mc-panel-header {
      cursor: grabbing;
    }
    /* Phase 14e (5/7) — fullscreen panel disables drag (nothing to
       drag toward when the panel covers the viewport). Reset the
       header cursor so it doesn't lie about interactivity. */
    .mc-panel--fullscreen .mc-panel-header {
      cursor: default;
      user-select: auto;
      touch-action: auto;
    }
    /* Mobile: drag is disabled (panel is full-screen). Reset cursor
       so the header doesn't look interactive when it isn't. */
    @media (max-width: 480px) {
      .mc-panel-header {
        cursor: default;
        user-select: auto;
        touch-action: auto;
      }
    }
    .mc-header-logo {
      width: 32px;
      height: 32px;
      border-radius: 8px;
      background: #1e3320;
      display: flex;
      align-items: center;
      justify-content: center;
      flex-shrink: 0;
      margin-right: 10px;
    }
    .mc-header-logo-icon { width: 18px; height: 18px; fill: #4a9e5c; }
    .mc-header-info { flex: 1; min-width: 0; }
    .mc-header-name-row { display: flex; align-items: center; gap: 6px; }
    .mc-header-name {
      font-family: 'Syne', sans-serif;
      font-weight: 700;
      font-size: 14px;
      color: #d8eeda;
    }
    /* Phase 2.2 (Jun 2 2026): BETA badge removed per the stakeholder. The chatbot is
       moving to the main page and graduating out of beta. */
    .mc-header-subtitle { font-size: 11px; color: #7a9f7a; }

    /* Vertical column wrapping the header logo. */
    .mc-header-logo-col {
      display: flex;
      flex-direction: column;
      align-items: center;
      flex-shrink: 0;
    }
    .mc-header-status {
      display: flex;
      align-items: center;
      gap: 5px;
      font-size: 11px;
      color: #4a9e5c;
      flex-shrink: 0;
    }
    .mc-header-status-dot {
      width: 6px;
      height: 6px;
      border-radius: 50%;
      background: #4a9e5c;
      animation: mc-pulse 2s infinite;
    }

    /* --- Messages area --- */
    .mc-messages {
      flex: 1;
      overflow-y: auto;
      padding: 16px;
      display: flex;
      flex-direction: column;
      gap: 10px;
      background: #0a110a;
    }


    /* the stakeholder 6/29 — "jump to latest" pill, shown only when the user scrolled up
       during a stream. Anchored to the (positioned) draggable panel. */
    .mc-jump-latest {
      position: absolute;
      bottom: 84px;
      right: 18px;
      z-index: 6;
      background: #1e3320;
      color: #c4a35a;
      border: 1px solid rgba(196, 163, 90, 0.45);
      border-radius: 14px;
      padding: 5px 12px;
      font-size: 12px;
      font-family: inherit;
      cursor: pointer;
      box-shadow: 0 2px 10px rgba(0, 0, 0, 0.35);
    }
    .mc-jump-latest:hover { background: #2d6b3a; }

    .mc-msg { max-width: 85%; }
    .mc-msg-user { align-self: flex-end; }
    .mc-msg-assistant { align-self: flex-start; max-width: 100%; }

    .mc-msg-content {
      padding: 10px 14px;
      border-radius: 12px;
      font-size: 13px;
      line-height: 1.55;
      word-wrap: break-word;
      color: #d8eeda;
    }
    .mc-msg-content p { margin: 0 0 6px 0; color: #d8eeda; }
    .mc-msg-content p:last-child { margin-bottom: 0; }
    .mc-msg-content h3 { margin: 12px 0 6px 0; font-size: 14px; color: #c4a35a; font-family: 'Syne', sans-serif; font-weight: 700; }
    .mc-msg-content h3:first-child { margin-top: 0; }
    .mc-msg-content strong { font-weight: 600; color: #e8f0e8; }
    /* Phase 7X.2 (4/30 — a reviewer): "View on Portal" and other inline
       links should match the surrounding text color, with underline as
       the only style indicator. The browser default blue/purple was
       jarring against the cream/green palette. Override visited so it
       doesn't shift after a click. */
    .mc-msg-content a,
    .mc-msg-content a:visited,
    .mc-msg-content a:hover,
    .mc-msg-content a:active {
      color: #d8eeda;
      text-decoration: underline;
    }

    .mc-msg-user .mc-msg-content {
      background: #162716;
      color: #d8eeda;
      border: 1px solid #1e3320;
      border-bottom-right-radius: 4px;
    }
    .mc-msg-assistant .mc-msg-content {
      background: transparent;
      color: #d8eeda;
      padding: 4px 0;
    }

    /* --- Tables --- */
    .mc-table {
      width: 100%;
      border-collapse: collapse;
      font-size: 11px;
      margin: 8px 0;
      border-radius: 8px;
      overflow: hidden;
      display: block;
      overflow-x: auto;
    }
    .mc-table thead th {
      background: #1e3320;
      color: #7a9f7a;
      padding: 5px 8px;
      text-align: left;
      font-weight: 500;
      font-size: 10px;
      text-transform: uppercase;
      letter-spacing: 0.03em;
      white-space: nowrap;
    }
    .mc-table tbody td {
      padding: 5px 8px;
      border-bottom: 1px solid #1e3320;
      color: #d8eeda;
      white-space: nowrap;
    }
    .mc-table tbody tr:nth-child(even) { background: #0d160d; }
    .mc-table tbody tr:hover { background: #162716; }

    /* --- Blockquotes --- */
    .mc-blockquote {
      margin: 8px 0;
      padding: 8px 12px;
      border-left: 3px solid #4a9e5c;
      background: #0d160d;
      border-radius: 0 8px 8px 0;
      font-size: 12px;
      color: #7a9f7a;
    }
    .mc-blockquote p { margin: 0 0 4px; }
    .mc-blockquote p:last-child { margin-bottom: 0; }

    /* --- Bullet lists --- */
    .mc-list {
      margin: 8px 0;
      padding-left: 18px;
      font-size: 12px;
      color: #d8eeda;
    }
    .mc-list li {
      margin-bottom: 4px;
      line-height: 1.5;
    }

    /* --- Structured content blocks --- */
    .mc-section-header {
      font-family: 'Syne', sans-serif;
      font-weight: 700;
      font-size: 14px;
      color: #c4a35a;
      letter-spacing: 0.02em;
      margin: 12px 0 6px 0;
      padding-bottom: 4px;
      border-bottom: 1px solid #1e3320;
    }
    .mc-section-header:first-child { margin-top: 0; }

    .mc-stat-grid {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 8px;
      margin-bottom: 10px;
    }
    .mc-stat-card {
      background: #0d160d;
      border: 1px solid #1e3320;
      border-radius: 10px;
      padding: 10px 12px;
    }
    .mc-stat-label {
      font-size: 10px;
      color: #7a9f7a;
      font-weight: 500;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      margin-bottom: 2px;
    }
    .mc-stat-value {
      font-size: 18px;
      font-weight: 700;
      color: #d8eeda;
      font-family: 'DM Mono', monospace;
    }

    .mc-context-text {
      font-size: 13px;
      color: #7a9f7a;
      line-height: 1.5;
      margin-bottom: 8px;
      padding: 0 2px;
    }

    .mc-followup-container {
      display: flex;
      justify-content: center;
      margin: 8px 0;
    }
    .mc-followup-btn {
      padding: 8px 20px;
      background: #1e3320;
      color: #d8eeda;
      border: 1px solid #1e3320;
      border-radius: 20px;
      font-size: 13px;
      font-weight: 500;
      cursor: pointer;
      transition: background 0.15s, border-color 0.15s;
      font-family: 'DM Mono', monospace;
    }
    .mc-followup-btn:hover { background: #162716; border-color: #4a9e5c; }

    .mc-plain-text {
      font-size: 13px;
      color: #d8eeda;
      line-height: 1.5;
      margin-bottom: 4px;
    }

    /* --- Streaming text --- */
    .mc-streaming-text {
      white-space: pre-wrap;
      font-size: 13px;
      line-height: 1.6;
    }
    .mc-cursor {
      display: inline-block;
      width: 2px;
      height: 14px;
      background: #4a9e5c;
      margin-left: 1px;
      vertical-align: text-bottom;
      animation: mc-blink 1s infinite;
    }
    @keyframes mc-blink {
      0%, 100% { opacity: 1; }
      50% { opacity: 0; }
    }

    /* --- Typing indicator --- */
    .mc-typing {
      display: flex;
      align-items: center;
      gap: 8px;
      padding: 10px 14px;
      background: #0d160d;
      border: 1px solid #1e3320;
      border-radius: 12px;
      border-bottom-left-radius: 4px;
    }
    .mc-typing-dots {
      display: flex;
      gap: 4px;
    }
    .mc-typing-dots span {
      width: 6px;
      height: 6px;
      background: #4a9e5c;
      border-radius: 50%;
      animation: mc-bounce 1.4s infinite ease-in-out both;
    }
    .mc-typing-dots span:nth-child(1) { animation-delay: -0.32s; }
    .mc-typing-dots span:nth-child(2) { animation-delay: -0.16s; }
    @keyframes mc-bounce {
      0%, 80%, 100% { transform: scale(0); }
      40% { transform: scale(1); }
    }
    .mc-typing-label { font-size: 12px; color: #7a9f7a; }
    /* R1 (7/9): mid-stream watchdog note under partial content */
    .mc-progress-note { display: block; margin-top: 6px; font-style: italic; }

    /* W5 (7/9): drillable county rows — hover affordance only (MVP) */
    .mc-msg-content--drillable .mc-table tbody tr { cursor: pointer; }
    .mc-msg-content--drillable .mc-table tbody tr:hover td {
      background: rgba(74, 158, 92, 0.10);
    }

    /* W4 (7/9): history-panel segmented tabs (Chats | Pinned) */
    .mc-history-tabs { display: inline-flex; gap: 4px; }
    .mc-history-tab {
      background: none; border: 1px solid transparent; border-radius: 10px;
      color: #7a9f7a; font-size: 12px; padding: 3px 10px; cursor: pointer;
    }
    .mc-history-tab--active {
      border-color: #2a4a2a; color: #cfe8cf;
      background: rgba(74, 158, 92, 0.10);
    }

    /* W3 (7/9): refine chips — same rail as followups, distinct affordance */
    .mc-followup-chip--refine {
      border-color: #4a9e5c;
      background: rgba(74, 158, 92, 0.12);
    }
    .mc-followup-chip--refine::before { content: "⊳ "; color: #4a9e5c; }

    /* B4 (7/10): pin ACTION chip — does something (pins), sends nothing.
       Solid-filled so it reads as a button, not another question. */
    .mc-followup-chip--action {
      border-color: #4a9e5c;
      background: rgba(74, 158, 92, 0.22);
      color: #dff2df;
      font-weight: 600;
    }
    .mc-followup-chip--action:disabled { opacity: 0.6; cursor: default; }

    /* --- W2 (7/9): working-set bar (above composer) --- */
    .mc-workingset {
      display: flex; align-items: center; gap: 8px;
      padding: 6px 12px; border-top: 1px solid #1c2e1c;
      background: rgba(74, 158, 92, 0.05);
      min-height: 30px; flex-shrink: 0;
    }
    .mc-workingset-label {
      font-size: 10px; text-transform: uppercase; letter-spacing: 0.06em;
      color: #567a56; white-space: nowrap;
    }
    .mc-workingset-chips {
      display: flex; gap: 6px; overflow-x: auto; scrollbar-width: none;
      flex: 1; min-width: 0;
    }
    .mc-workingset-chips::-webkit-scrollbar { display: none; }
    .mc-workingset-chip {
      display: inline-flex; align-items: center; gap: 4px;
      font-size: 11px; color: #8fbf9a; white-space: nowrap;
      border: 1px solid #2a4a2a; border-radius: 10px; padding: 2px 8px;
      background: rgba(74, 158, 92, 0.08);
    }
    .mc-workingset-chip-x {
      background: none; border: none; color: #567a56; cursor: pointer;
      font-size: 13px; line-height: 1; padding: 0 0 0 2px;
    }
    .mc-workingset-chip-x:hover { color: #d9534f; }
    .mc-workingset-undo {
      background: none; border: 1px solid #2a4a2a; border-radius: 10px;
      color: #8fbf9a; font-size: 11px; padding: 2px 8px; cursor: pointer;
      white-space: nowrap;
    }
    .mc-workingset-undo:hover:not(:disabled) { border-color: #4a9e5c; }
    .mc-workingset-undo:disabled { opacity: 0.5; cursor: default; }

    /* --- Input area --- */
    .mc-input-area {
      display: flex;
      gap: 8px;
      padding: 12px 16px;
      border-top: 1px solid #1e3320;
      background: #0d160d;
      align-items: flex-end;
    }
    .mc-input {
      flex: 1;
      padding: 9px 14px;
      border: 1px solid #1e3320;
      border-radius: 18px;
      font-size: 13px;
      outline: none;
      font-family: 'DM Mono', monospace;
      background: #0a110a;
      color: #d8eeda;
      resize: none;
      overflow-y: auto;
      max-height: 120px;
      min-height: 38px;
      line-height: 1.4;
      box-sizing: border-box;
    }
    .mc-input::placeholder { color: #4a6a4a; }
    /* 8/3 — these fields set outline:none and replaced the native focus ring
       with a border-color shift only. Against this palette that is a very low
       contrast cue, and for keyboard users it is the only signal of where they
       are. The ring is restored as a box-shadow so it does not reflow layout
       the way an outline width would. */
    .mc-input:focus { border-color: #4a9e5c; box-shadow: 0 0 0 2px rgba(74,158,92,0.45); }
    .mc-input:disabled { opacity: 0.5; }

    .mc-send-btn {
      width: 36px;
      height: 36px;
      padding: 0;
      background: #4a9e5c;
      border: none;
      border-radius: 50%;
      cursor: pointer;
      display: flex;
      align-items: center;
      justify-content: center;
      transition: background 0.15s;
      flex-shrink: 0;
    }
    .mc-send-btn svg { width: 16px; height: 16px; fill: none; stroke: #0a110a; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
    .mc-send-btn:hover:not(:disabled) { background: #5cb86e; }
    .mc-send-btn:disabled { opacity: 0.3; cursor: not-allowed; }

    /* Phase 7C W2.J: textarea expand toggle (Gmail-style) */
    .mc-input-area--expanded .mc-input {
      max-height: none;
      min-height: 120px;
    }
    .mc-input-expand-btn {
      width: 28px;
      height: 28px;
      padding: 0;
      background: transparent;
      border: 1px solid #1e3320;
      border-radius: 50%;
      cursor: pointer;
      display: flex;
      align-items: center;
      justify-content: center;
      transition: background 0.15s, border-color 0.15s;
      flex-shrink: 0;
      color: #7a9f7a;
    }
    .mc-input-expand-btn svg {
      fill: none;
      stroke: currentColor;
      stroke-width: 2;
      stroke-linecap: round;
      stroke-linejoin: round;
    }
    .mc-input-expand-btn:hover { background: #1e3320; border-color: #4a9e5c; color: #c4a35a; }

    /* ===== Explorer Welcome ===== */
    .mc-explorer-welcome {
      display: flex;
      flex-direction: column;
      padding: 14px 16px 10px;
      gap: 10px;
      flex: 1;
    }
    .mc-explorer-header { text-align: center; }
    .mc-explorer-title {
      font-family: 'Syne', sans-serif;
      font-weight: 700;
      font-size: 15px;
      color: #d8eeda;
    }
    .mc-explorer-actions {
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .mc-explorer-action {
      display: flex;
      align-items: center;
      gap: 10px;
      padding: 10px 12px;
      background: #0d160d;
      border: 1px solid #1e3320;
      border-radius: 12px;
      cursor: pointer;
      transition: border-color 0.15s, background 0.15s;
      text-align: left;
      font-family: 'DM Mono', monospace;
    }
    .mc-explorer-action:hover:not(:disabled) {
      border-color: #4a9e5c;
      background: #111d11;
    }
    .mc-explorer-action:disabled { opacity: 0.4; cursor: not-allowed; }
    .mc-explorer-icon { font-size: 18px; flex-shrink: 0; }
    .mc-explorer-text {
      display: flex;
      flex-direction: column;
      gap: 2px;
      flex: 1;
      min-width: 0;
    }
    .mc-explorer-action-title {
      font-size: 13px;
      font-weight: 600;
      color: #d8eeda;
    }
    .mc-explorer-action-desc {
      font-size: 10px;
      color: #7a9f7a;
      line-height: 1.3;
    }
    .mc-explorer-chevron {
      width: 16px;
      height: 16px;
      fill: none;
      stroke: #4a6a4a;
      stroke-width: 2;
      stroke-linecap: round;
      stroke-linejoin: round;
      flex-shrink: 0;
    }
    .mc-explorer-action:hover .mc-explorer-chevron { stroke: #4a9e5c; }
    .mc-explorer-hint {
      text-align: center;
      font-size: 11px;
      color: #4a6a4a;
    }

    /* --- Header history button --- */
    .mc-header-history-btn {
      background: none;
      border: none;
      color: #7a9f7a;
      cursor: pointer;
      padding: 4px;
      margin-right: 8px;
      border-radius: 6px;
      display: flex;
      align-items: center;
      justify-content: center;
      transition: color 0.15s, background 0.15s;
    }
    .mc-header-history-btn:hover { color: #4a9e5c; background: #1e3320; }

    .mc-header-expand-btn {
      background: none;
      border: none;
      color: #7a9f7a;
      cursor: pointer;
      padding: 4px;
      margin-right: 8px;
      border-radius: 6px;
      display: flex;
      align-items: center;
      justify-content: center;
      transition: color 0.15s, background 0.15s;
    }
    .mc-header-expand-btn:hover { color: #4a9e5c; background: #1e3320; }

    .mc-header-prefs-btn {
      background: none;
      border: none;
      color: #7a9f7a;
      cursor: pointer;
      padding: 4px;
      margin-right: 8px;
      border-radius: 6px;
      display: flex;
      align-items: center;
      justify-content: center;
      transition: color 0.15s, background 0.15s;
    }
    .mc-header-prefs-btn:hover { color: #4a9e5c; background: #1e3320; }

    /* Phase 14e (5/7) — in-panel close X. Sits at the far right of the
       header via margin-left: auto. Always visible (consistent across
       compact/expanded/fullscreen) and required in fullscreen where the
       FAB is covered by the panel. Slightly more prominent on hover so
       it reads as the primary close affordance. */
    .mc-header-close-btn {
      background: none;
      border: none;
      color: #7a9f7a;
      cursor: pointer;
      padding: 4px;
      margin-left: auto;
      border-radius: 6px;
      display: flex;
      align-items: center;
      justify-content: center;
      transition: color 0.15s, background 0.15s;
    }
    .mc-header-close-btn:hover { color: #ff6b6b; background: #1e3320; }

    /* --- Preferences modal --- */
    .mc-prefs-overlay {
      position: absolute;
      inset: 0;
      background: rgba(0,0,0,0.6);
      display: flex;
      align-items: center;
      justify-content: center;
      z-index: 99999;
      animation: mc-panel-in 0.15s ease-out;
    }
    .mc-prefs-modal {
      background: #0a110a;
      border: 1px solid #2a4a2a;
      border-radius: 12px;
      width: 94%;
      max-width: 560px;
      max-height: 92%;
      display: flex;
      flex-direction: column;
      color: #d8eeda;
      font-family: 'DM Mono', monospace;
      overflow: hidden;
    }
    .mc-prefs-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 14px 18px;
      border-bottom: 1px solid #1e3320;
      background: #0d160d;
      /* Phase 23.5 (5/12) — drag handle when prefs is open. Same
         affordance as .mc-panel-header. Inner close button keeps its
         own pointer cursor via CSS specificity. */
      cursor: move;
      user-select: none;
      touch-action: none;
    }
    .mc-panel--dragging .mc-prefs-header { cursor: grabbing; }
    .mc-prefs-title { font-size: 14px; font-weight: 600; color: #c4a35a; letter-spacing: 0.5px; }
    .mc-prefs-close {
      background: none; border: none; color: #7a9f7a;
      font-size: 24px; line-height: 1; cursor: pointer; padding: 0 6px;
    }
    .mc-prefs-close:hover { color: #c4a35a; }
    .mc-prefs-subtitle {
      font-size: 11px;
      color: #7a9f7a;
      padding: 10px 18px 4px;
      font-style: italic;
    }
    .mc-prefs-body {
      padding: 8px 18px 14px;
      overflow-y: auto;
      flex: 1;
    }
    .mc-prefs-section {
      margin: 14px 0;
      padding-bottom: 14px;
      border-bottom: 1px dashed #1e3320;
    }
    .mc-prefs-section:last-child { border-bottom: none; }
    .mc-prefs-section-title {
      font-size: 12px;
      font-weight: 600;
      color: #a8c2aa;
      margin-bottom: 4px;
      text-transform: uppercase;
      letter-spacing: 0.8px;
    }
    .mc-prefs-count { color: #c4a35a; font-weight: 400; }
    .mc-prefs-section-hint {
      font-size: 10px;
      color: #5a7a5c;
      margin-bottom: 8px;
    }
    /* Phase 7C (Apr 23 2026) — inline hint when acreage min > max */
    .mc-prefs-swap-note {
      color: #c49b5a;
      font-style: italic;
    }
    .mc-prefs-state-grid {
      display: grid;
      grid-template-columns: repeat(10, 1fr);
      gap: 4px;
    }
    .mc-prefs-state-chip {
      background: #0a110a;
      border: 1px solid #1e3320;
      color: #7a9f7a;
      font-family: 'DM Mono', monospace;
      font-size: 11px;
      padding: 6px 0;
      border-radius: 4px;
      cursor: pointer;
      transition: all 0.12s;
    }
    .mc-prefs-state-chip:hover { border-color: #4a9e5c; color: #d8eeda; }
    .mc-prefs-state-chip--active {
      background: #2d6b3a;
      color: #d8eeda;
      border-color: #4a9e5c;
    }
    .mc-prefs-select {
      width: 100%;
      background: #0a110a;
      border: 1px solid #1e3320;
      color: #d8eeda;
      padding: 8px 10px;
      border-radius: 6px;
      font-family: 'DM Mono', monospace;
      font-size: 12px;
    }
    .mc-prefs-select:focus { border-color: #4a9e5c; outline: none; box-shadow: 0 0 0 2px rgba(74,158,92,0.45); }
    .mc-prefs-budget-row {
      display: flex;
      align-items: center;
      gap: 10px;
    }
    .mc-prefs-budget-input {
      flex: 1;
      background: #0a110a;
      border: 1px solid #1e3320;
      color: #d8eeda;
      padding: 8px 10px;
      border-radius: 6px;
      font-family: 'DM Mono', monospace;
      font-size: 12px;
    }
    .mc-prefs-budget-input:focus { border-color: #4a9e5c; outline: none; box-shadow: 0 0 0 2px rgba(74,158,92,0.45); }
    .mc-prefs-budget-to { color: #7a9f7a; font-size: 11px; }
    .mc-prefs-radio-group {
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .mc-prefs-radio-label {
      display: flex;
      align-items: center;
      gap: 8px;
      font-size: 12px;
      color: #d8eeda;
      cursor: pointer;
    }
    .mc-prefs-radio-label input[type="radio"] { accent-color: #4a9e5c; }
    .mc-prefs-actions {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 12px 18px;
      border-top: 1px solid #1e3320;
      background: #0d160d;
    }
    .mc-prefs-action-right { display: flex; align-items: center; gap: 8px; }
    .mc-prefs-saved { font-size: 12px; color: #4a9e5c; }
    .mc-prefs-clear {
      background: none;
      border: 1px solid #1e3320;
      color: #8a6a6a;
      padding: 7px 12px;
      border-radius: 6px;
      font-family: 'DM Mono', monospace;
      font-size: 11px;
      cursor: pointer;
    }
    .mc-prefs-clear:hover { border-color: #8a3a3a; color: #c07070; }
    .mc-prefs-cancel {
      background: none;
      border: 1px solid #1e3320;
      color: #7a9f7a;
      padding: 7px 12px;
      border-radius: 6px;
      font-family: 'DM Mono', monospace;
      font-size: 11px;
      cursor: pointer;
    }
    .mc-prefs-cancel:hover { border-color: #4a9e5c; color: #d8eeda; }
    .mc-prefs-save {
      background: #4a9e5c;
      border: none;
      color: #0a110a;
      padding: 7px 14px;
      border-radius: 6px;
      font-family: 'DM Mono', monospace;
      font-size: 11px;
      font-weight: 600;
      cursor: pointer;
    }
    .mc-prefs-save:hover { background: #5bb06d; }
    .mc-prefs-save:disabled { opacity: 0.5; cursor: not-allowed; }
    .mc-prefs-loading {
      padding: 30px;
      text-align: center;
      color: #7a9f7a;
      font-size: 12px;
    }

    /* --- Preferences onboarding nudge --- */
    .mc-prefs-nudge {
      position: absolute;
      left: 12px;
      right: 12px;
      bottom: 68px;
      background: #1e3320;
      border: 1px solid #4a9e5c;
      border-radius: 8px;
      padding: 10px 12px;
      display: flex;
      align-items: center;
      gap: 10px;
      box-shadow: 0 4px 16px rgba(0,0,0,0.5);
      z-index: 50;
    }
    .mc-prefs-nudge-text {
      flex: 1;
      font-size: 11px;
      color: #d8eeda;
      line-height: 1.4;
    }
    .mc-prefs-nudge-cta {
      background: #4a9e5c;
      border: none;
      color: #0a110a;
      padding: 5px 10px;
      border-radius: 4px;
      font-family: 'DM Mono', monospace;
      font-size: 10px;
      font-weight: 600;
      cursor: pointer;
    }
    .mc-prefs-nudge-cta:hover { background: #5bb06d; }
    .mc-prefs-nudge-dismiss {
      background: none;
      border: none;
      color: #7a9f7a;
      font-size: 20px;
      line-height: 1;
      cursor: pointer;
      padding: 0 4px;
    }
    .mc-prefs-nudge-dismiss:hover { color: #d8eeda; }

    /* --- Phase 5C, PR-B: welcome banner (returning-user market diffs) --- */
    .mc-welcome-banner {
      background: #0d160d;
      border: 1px solid #1e3320;
      border-radius: 10px;
      padding: 12px 14px;
      margin: 4px 0 12px;
      color: #d8eeda;
    }
    .mc-welcome-banner-header {
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 8px;
      margin-bottom: 10px;
    }
    .mc-welcome-banner-greeting {
      font-family: 'Syne', sans-serif;
      font-size: 12px;
      font-weight: 600;
      color: #d8eeda;
      line-height: 1.3;
    }
    .mc-welcome-banner-asof {
      color: #7a9f7a;
      font-weight: 400;
      font-size: 10px;
      letter-spacing: 0.02em;
    }
    .mc-welcome-banner-continuity {
      font-family: 'DM Mono', monospace;
      font-size: 11px;
      color: #c4a35a;
      font-style: italic;
      line-height: 1.5;
      margin-bottom: 10px;
      padding: 6px 10px;
      background: rgba(196, 163, 90, 0.06);
      border-left: 2px solid rgba(196, 163, 90, 0.4);
      border-radius: 4px;
    }
    .mc-welcome-banner-dismiss {
      background: none;
      border: none;
      color: #7a9f7a;
      font-size: 18px;
      line-height: 1;
      cursor: pointer;
      padding: 0 2px;
      flex-shrink: 0;
    }
    .mc-welcome-banner-dismiss:hover { color: #d8eeda; }
    .mc-welcome-banner-list {
      list-style: none;
      margin: 0;
      padding: 0;
      display: flex;
      flex-direction: column;
      gap: 4px;
    }
    .mc-welcome-banner-item {
      font-family: 'DM Mono', monospace;
      font-size: 11px;
      line-height: 1.5;
      color: #d8eeda;
    }
    .mc-welcome-banner-county { font-weight: 600; }
    .mc-welcome-banner-metric { color: #7a9f7a; }
    .mc-welcome-banner-change {
      font-weight: 600;
      margin-left: 4px;
    }
    .mc-welcome-banner-change--up { color: #4a9e5c; }
    .mc-welcome-banner-change--down { color: #c4623a; }
    .mc-welcome-banner-footer {
      margin-top: 8px;
      font-family: 'DM Mono', monospace;
      font-size: 10px;
      color: #7a9f7a;
      font-style: italic;
    }

    /* --- History panel --- */
    .mc-history-panel {
      display: flex;
      flex-direction: column;
      height: 100%;
    }
    .mc-history-header {
      display: flex;
      align-items: center;
      padding: 14px 16px;
      background: #0d160d;
      border-bottom: 1px solid #1e3320;
      gap: 8px;
      /* Phase 23.5 (5/12) — drag handle in history view. Same
         affordance as .mc-panel-header. */
      cursor: move;
      user-select: none;
      touch-action: none;
    }
    .mc-panel--dragging .mc-history-header { cursor: grabbing; }
    .mc-history-back {
      background: none;
      border: none;
      color: #7a9f7a;
      cursor: pointer;
      padding: 4px;
      display: flex;
      align-items: center;
      border-radius: 6px;
      transition: color 0.15s;
    }
    .mc-history-back:hover { color: #4a9e5c; }
    .mc-history-title {
      flex: 1;
      font-family: 'Syne', sans-serif;
      font-weight: 700;
      font-size: 14px;
      color: #d8eeda;
    }
    .mc-history-new-btn {
      background: #1e3320;
      border: 1px solid #1e3320;
      color: #4a9e5c;
      cursor: pointer;
      padding: 6px;
      border-radius: 8px;
      display: flex;
      align-items: center;
      transition: background 0.15s, border-color 0.15s;
    }
    .mc-history-new-btn:hover { border-color: #4a9e5c; background: #162716; }

    .mc-history-list {
      flex: 1;
      overflow-y: auto;
      padding: 8px;
    }
    .mc-history-empty {
      text-align: center;
      color: #4a6a4a;
      font-size: 13px;
      padding: 32px 16px;
    }
    /* the stakeholder 6/29 — paginate the history list ("some are missing"). */
    .mc-history-load-more {
      display: block;
      width: calc(100% - 24px);
      margin: 8px 12px 12px;
      padding: 8px;
      background: transparent;
      color: #7a9f7a;
      border: 1px solid rgba(74, 158, 92, 0.3);
      border-radius: 8px;
      font-size: 12px;
      cursor: pointer;
    }
    .mc-history-load-more:hover { background: rgba(74, 158, 92, 0.08); }
    .mc-history-load-more:disabled { opacity: 0.6; cursor: default; }
    .mc-history-item {
      display: flex;
      align-items: center;
      padding: 10px 12px;
      border-radius: 10px;
      cursor: pointer;
      transition: background 0.15s;
      gap: 8px;
    }
    .mc-history-item:hover { background: #111d11; }
    .mc-history-item-content { flex: 1; min-width: 0; }
    .mc-history-item-title {
      font-size: 13px;
      color: #d8eeda;
      font-weight: 500;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .mc-history-item-meta {
      font-size: 10px;
      color: #4a6a4a;
      margin-top: 2px;
    }
    .mc-history-item-delete {
      background: none;
      border: none;
      color: #4a6a4a;
      cursor: pointer;
      padding: 4px;
      border-radius: 6px;
      display: flex;
      align-items: center;
      opacity: 0;
      transition: opacity 0.15s, color 0.15s;
      flex-shrink: 0;
    }
    .mc-history-item:hover .mc-history-item-delete { opacity: 1; }
    .mc-history-item-delete:hover { color: #e05050; }
    .mc-history-item-delete:disabled { opacity: 0.3; cursor: not-allowed; }

    /* Phase B (7/10) — star toggle on chat rows (Save a chat). Filled ★ (saved)
       stays visible; empty ☆ appears on hover like the delete affordance. */
    .mc-history-item-star {
      background: none;
      border: none;
      color: #d4a017;
      cursor: pointer;
      padding: 4px;
      font-size: 15px;
      line-height: 1;
      border-radius: 6px;
      display: flex;
      align-items: center;
      opacity: 0;
      transition: opacity 0.15s, color 0.15s, transform 0.1s;
      flex-shrink: 0;
    }
    .mc-history-item:hover .mc-history-item-star { opacity: 1; }
    /* A saved row keeps its ★ visible even when not hovered. */
    .mc-history-item-star--active { opacity: 1; }
    .mc-history-item-star:hover { transform: scale(1.15); }

    /* --- Message thumbs feedback --- */
    .mc-msg-feedback {
      display: flex;
      gap: 4px;
      margin-top: 4px;
      opacity: 0;
      transition: opacity 0.15s;
    }
    .mc-msg-assistant:hover .mc-msg-feedback { opacity: 1; }
    .mc-msg-thumb {
      background: none;
      border: 1px solid transparent;
      color: #4a6a4a;
      cursor: pointer;
      padding: 3px;
      border-radius: 6px;
      display: flex;
      align-items: center;
      transition: color 0.15s, border-color 0.15s;
    }
    .mc-msg-thumb:hover { color: #7a9f7a; border-color: #1e3320; }
    .mc-msg-thumb--active { color: #4a9e5c; border-color: #4a9e5c; }

    /* --- Phase 14b.6d (5/6): Action row (Expand + Export CSV) ---
       Side-by-side smaller pills, visually attached to the table
       above. Negative top-margin pulls them flush against the
       table's bottom border. */
    .mc-msg-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      align-items: center;
      margin-top: -4px;        /* pull flush against table */
      margin-bottom: 12px;
      padding: 4px 0;
    }
    .mc-msg-action-btn {
      background: rgba(74, 158, 92, 0.08);
      border: 1px solid rgba(74, 158, 92, 0.3);
      color: #4a9e5c;
      cursor: pointer;
      padding: 4px 10px;
      border-radius: 12px;
      font-size: 12px;
      font-weight: 500;
      line-height: 1.4;
      transition: background 0.15s, border-color 0.15s;
      /* B5 (CEO review 6/8): the "Show on map" action is an <a>; without this it
         renders underlined while the sibling <button>s don't. */
      text-decoration: none;
    }
    .mc-msg-action-btn:hover:not(:disabled) {
      background: rgba(74, 158, 92, 0.16);
      border-color: #4a9e5c;
    }
    .mc-msg-action-btn:disabled {
      opacity: 0.5;
      /* the stakeholder 7/20 #3 — was cursor:wait, which showed the macOS spinning-wait
         cursor FOREVER when hovering the permanently-disabled Saved button
         (the stakeholder's "running loading symbol" that wouldn't screenshot — macOS omits
         the cursor from screenshots). A completed/blocked action is not "system
         busy": use the normal cursor. */
      cursor: default;
    }
    /* the stakeholder 7/20 #3 — post-save confirmation so "what happens after Save?" is
       answered: the view is saved and findable in the History panel's Saved tab. */
    .mc-msg-save-confirm {
      /* width:100% so it breaks to its own caption line BELOW the action
         buttons (the row is display:flex; flex-wrap:wrap), matching
         .mc-msg-csv-error — not packed inline next to "Saved ✓". */
      width: 100%;
      color: #6a8a6a;
      font-size: 11px;
      margin-top: 2px;
    }
    /* Secondary action (Export CSV) — slightly muted vs primary
       (Expand) so the eye lands on Expand first while CSV is
       always one click away. */
    .mc-msg-action-btn--secondary {
      background: transparent;
      color: #7a9f7a;
      border-color: rgba(74, 158, 92, 0.2);
    }
    .mc-msg-action-btn--secondary:hover:not(:disabled) {
      background: rgba(74, 158, 92, 0.06);
      color: #4a9e5c;
    }
    .mc-msg-action-count {
      color: #6a8a6a;
      font-weight: 400;
      font-size: 11px;
    }
    /* the stakeholder #4 — follow-up prompt chips under an answer; tapping one sends it. */
    .mc-followups {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin: 4px 0 10px;
    }
    .mc-followup-chip {
      background: rgba(74, 158, 92, 0.06);
      border: 1px solid rgba(74, 158, 92, 0.25);
      color: #4a9e5c;
      cursor: pointer;
      padding: 6px 12px;
      border-radius: 14px;
      font-size: 12.5px;
      font-weight: 500;
      line-height: 1.35;
      text-align: left;
      font-family: inherit;
      transition: background 0.15s, border-color 0.15s;
    }
    .mc-followup-chip::before { content: "↳ "; opacity: 0.55; }
    .mc-followup-chip:hover {
      background: rgba(74, 158, 92, 0.14);
      border-color: #4a9e5c;
    }
    /* Error message (cache miss / 401) */
    .mc-msg-csv-error {
      color: #b04a4a;
      font-size: 11px;
      margin-top: 4px;
      width: 100%;          /* break to its own line below buttons */
      font-style: italic;
    }

    /* --- Feedback modal overlay --- */
    .mc-feedback-overlay {
      position: absolute;
      inset: 0;
      background: rgba(0,0,0,0.6);
      display: flex;
      align-items: center;
      justify-content: center;
      z-index: 10;
      border-radius: 16px;
    }
    .mc-feedback-modal {
      background: #0d160d;
      border: 1px solid #1e3320;
      border-radius: 14px;
      padding: 20px;
      width: 280px;
      text-align: center;
    }
    .mc-feedback-title {
      font-family: 'Syne', sans-serif;
      font-weight: 700;
      font-size: 14px;
      color: #d8eeda;
      margin-bottom: 14px;
    }
    .mc-feedback-thanks {
      font-size: 14px;
      color: #4a9e5c;
      padding: 24px 0;
    }
    /* B4 (7/10): close-surface payoff line under the feedback actions */
    .mc-feedback-pinned-hint {
      margin-top: 12px;
      padding-top: 10px;
      border-top: 1px solid #1e3320;
      font-size: 11px;
      line-height: 1.5;
      color: #7a9f7a;
      text-align: left;
    }
    /* B4 (7/10): tappable welcome-banner rows */
    .mc-welcome-banner-row-btn {
      background: none;
      border: none;
      padding: 0;
      margin: 0;
      font: inherit;
      color: inherit;
      text-align: left;
      cursor: pointer;
      width: 100%;
    }
    .mc-welcome-banner-row-btn:hover .mc-welcome-banner-county {
      text-decoration: underline;
    }
    .mc-feedback-stars {
      display: flex;
      justify-content: center;
      gap: 6px;
      margin-bottom: 14px;
    }
    .mc-feedback-star {
      background: none;
      border: none;
      font-size: 24px;
      color: #1e3320;
      cursor: pointer;
      padding: 2px;
      transition: color 0.15s, transform 0.1s;
    }
    .mc-feedback-star:hover { transform: scale(1.15); }
    .mc-feedback-star--active { color: #4a9e5c; }
    .mc-feedback-comment {
      width: 100%;
      padding: 8px 10px;
      border: 1px solid #1e3320;
      border-radius: 8px;
      background: #0a110a;
      color: #d8eeda;
      font-family: 'DM Mono', monospace;
      font-size: 12px;
      resize: none;
      outline: none;
      margin-bottom: 12px;
      box-sizing: border-box;
    }
    .mc-feedback-comment::placeholder { color: #4a6a4a; }
    .mc-feedback-comment:focus { border-color: #4a9e5c; box-shadow: 0 0 0 2px rgba(74,158,92,0.45); }
    .mc-feedback-actions {
      display: flex;
      justify-content: center;
      gap: 10px;
    }
    .mc-feedback-skip {
      background: none;
      border: 1px solid #1e3320;
      color: #7a9f7a;
      padding: 6px 16px;
      border-radius: 8px;
      cursor: pointer;
      font-size: 12px;
      font-family: 'DM Mono', monospace;
      transition: border-color 0.15s;
    }
    .mc-feedback-skip:hover { border-color: #4a6a4a; }
    .mc-feedback-submit {
      background: #4a9e5c;
      border: none;
      color: #0a110a;
      padding: 6px 16px;
      border-radius: 8px;
      cursor: pointer;
      font-size: 12px;
      font-weight: 600;
      font-family: 'DM Mono', monospace;
      transition: background 0.15s;
    }
    .mc-feedback-submit:hover:not(:disabled) { background: #5cb86e; }
    .mc-feedback-submit:disabled { opacity: 0.4; cursor: not-allowed; }

    /* --- Phase 5B Commit 2: session farewell summary card --- */
    .mc-summary-card {
      width: 320px;
      text-align: left;
    }
    .mc-summary-loading {
      font-family: 'DM Mono', monospace;
      font-size: 12px;
      color: #7a9f7a;
      padding: 18px 0;
      text-align: center;
    }
    .mc-summary-sections {
      display: flex;
      flex-direction: column;
      gap: 14px;
      margin-bottom: 16px;
    }
    .mc-summary-section {
      border-left: 2px solid #1e3320;
      padding-left: 10px;
    }
    .mc-summary-section-title {
      font-family: 'Syne', sans-serif;
      font-size: 11px;
      font-weight: 700;
      color: #c4a35a;
      letter-spacing: 0.06em;
      text-transform: uppercase;
      margin-bottom: 4px;
    }
    .mc-summary-list {
      margin: 0;
      padding-left: 16px;
      list-style: disc;
    }
    .mc-summary-item {
      font-family: 'DM Mono', monospace;
      font-size: 12px;
      color: #d8eeda;
      line-height: 1.5;
      margin: 2px 0;
    }

    /* Negative feedback 1-10 grid */
    .mc-neg-feedback-grid {
      display: flex;
      flex-wrap: wrap;
      justify-content: center;
      gap: 6px;
      margin-bottom: 14px;
    }
    .mc-neg-feedback-num {
      width: 32px;
      height: 32px;
      border: 1px solid #1e3320;
      border-radius: 6px;
      background: #0a110a;
      color: #7a9f7a;
      font-family: 'DM Mono', monospace;
      font-size: 12px;
      font-weight: 600;
      cursor: pointer;
      display: flex;
      align-items: center;
      justify-content: center;
      transition: border-color 0.15s, color 0.15s, background 0.15s;
    }
    .mc-neg-feedback-num:hover {
      border-color: #c4a35a;
      color: #c4a35a;
    }
    .mc-neg-feedback-num--active {
      border-color: #c4a35a;
      background: rgba(196,163,90,0.15);
      color: #c4a35a;
    }

    /* === Charts (Topographic style) === */
    .mc-charts-wrapper {
      margin-top: 10px;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }
    .mc-chart-container {
      background: #070e07;
      border: 1px solid #2a4a2a;
      border-radius: 6px;
      /* Phase 7L (the stakeholder Test 5, Apr 26 2026): bumped top padding 12→16
         so the "// AVG DAYS ON MARKET BY COUNTY" label has breathing
         room from the rounded border. Combined with the Chart.js
         layout.padding.top in ChartRenderer, fixes the stakeholder's "artifacts
         getting cut off" complaint. */
      padding: 16px 12px 12px 12px;
      position: relative;
      width: 100%;
      max-width: 100%;
      box-sizing: border-box;
      overflow: hidden;
    }
    .mc-chart-label {
      font-family: 'DM Mono', monospace;
      font-size: 10px;
      color: #c4a35a;
      letter-spacing: 1px;
      text-transform: uppercase;
      margin-bottom: 8px;
    }
    .mc-chart-label::before {
      content: "// ";
      color: #4a6a4a;
    }
    /* Chart redesign (7/1) — WS-A subtitle: the "how to read this" line
       under the title (e.g. "Active land listings · lower = faster-moving"). */
    .mc-chart-subtitle {
      font-family: 'DM Mono', monospace;
      font-size: 10px;
      color: #7a9f7a;
      line-height: 1.3;
      margin-top: -4px;
      margin-bottom: 8px;
    }
    .mc-chart-container canvas {
      max-width: 100%;
    }
    /* Phase 27.E (5/14, the stakeholder Bug #4) — fullscreen chart sizing.
       In fullscreen mode the panel takes the entire viewport width
       (~1200px+) and bar charts inherit that, dominating the screen
       and pushing the rest of the response off-screen. Cap chart
       containers at 720px and center them so charts stay readable
       at the same proportions users are used to from non-fullscreen.
       Non-fullscreen (compact / expanded) modes are unaffected. */
    .mc-panel--fullscreen .mc-chart-container {
      max-width: 720px;
      margin-left: auto;
      margin-right: auto;
    }
    .mc-chart-caption {
      font-family: 'DM Mono', monospace;
      font-size: 11px;
      color: #a8c2aa;
      line-height: 1.4;
      margin-top: 8px;
      padding-top: 8px;
      border-top: 1px dashed #2a4a2a;
      font-style: italic;
    }
  `;
}

// Phase 2 (5/27) — MC_CHATBOT_UPDATE_CONTEXT: called by the map page when the
// user selects a different parcel mid-session. Updates the shared config object
// and fires a DOM event so useChat resets its "parcel sent" flag — the new
// parcel will be attached to the user's next message.
function _exposeContextUpdater(): void {
  const win = window as unknown as Record<string, unknown>;
  const cfg = (win.MarketChatbot as Record<string, unknown>) ?? {};
  win.MarketChatbot = cfg;
  win.MC_CHATBOT_UPDATE_CONTEXT = (parcel: unknown) => {
    cfg.contextParcel = parcel;
    window.dispatchEvent(new CustomEvent("mc:context-updated"));
  };
  // R3 (7/9) — MC_CHATBOT_UPDATE_JWT: the widget-side contract for a WP-side
  // token refresher (a reviewer's half, not yet built). The widget emits
  // `mc:auth-expired` on a 401; a host-page listener can re-issue a JWT and
  // call this — authInit re-reads cfg.jwt on every request, and streamChat
  // retries once when the token changed. Until the WP half exists, 401
  // recovery is the Reload-page CTA (honest, not broken).
  win.MC_CHATBOT_UPDATE_JWT = (jwt: unknown) => {
    if (typeof jwt === "string" && jwt) {
      cfg.jwt = jwt;
      window.dispatchEvent(new CustomEvent("mc:jwt-updated"));
    }
  };
  // WS4 D2 (6/30) — click-to-drill bridge. ChartRenderer calls window.sendPrompt
  // when a bar is clicked; we fire a window CustomEvent that ChatPanel listens
  // for and turns into a chat message (window events cross the Shadow DOM
  // boundary, so the in-shadow ChatPanel listener receives it).
  win.sendPrompt = (text: unknown) => {
    if (typeof text === "string" && text.trim()) {
      window.dispatchEvent(new CustomEvent("mc:send-prompt", { detail: { text } }));
    }
  };
}

// Auto-mount when script loads
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", () => { mount(); _exposeContextUpdater(); });
} else {
  mount();
  _exposeContextUpdater();
}
