import React, { useEffect, useState } from "react";
import { summarizeConversation, type SessionSummary } from "./api/history";

interface Props {
  conversationId: string;
  onDismiss: () => void;
}

/**
 * Phase 5B Commit 2: 3-bullet farewell card shown when the user closes the
 * widget after a multi-turn conversation. Recaps what they explored, what the
 * bot recommended, and what's worth investigating next.
 *
 * Mirrors FeedbackModal styling. Renders a loading state while Haiku
 * generates the summary, then either the bullets or a graceful error fallback
 * (which still lets the user dismiss + close the widget).
 */
export const SessionSummaryCard: React.FC<Props> = ({ conversationId, onDismiss }) => {
  const [summary, setSummary] = useState<SessionSummary | null>(null);
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const result = await summarizeConversation(conversationId);
      if (cancelled) return;
      if (result) {
        setSummary(result);
        setStatus("ready");
      } else {
        setStatus("error");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [conversationId]);

  return (
    <div className="mc-feedback-overlay" onClick={onDismiss}>
      <div
        className="mc-feedback-modal mc-summary-card"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mc-feedback-title">Before you go...</div>

        {status === "loading" && (
          <div className="mc-summary-loading">
            Putting together a quick recap...
          </div>
        )}

        {status === "error" && (
          <div className="mc-summary-loading">
            Couldn't generate a summary this time. See you soon!
          </div>
        )}

        {status === "ready" && summary && (
          <div className="mc-summary-sections">
            {summary.explored && summary.explored.length > 0 && (
              <Section title="Explored" items={summary.explored} />
            )}
            {summary.top_picks && summary.top_picks.length > 0 && (
              <Section title="Top picks" items={summary.top_picks} />
            )}
            {summary.next_steps && summary.next_steps.length > 0 && (
              <Section title="Worth investigating" items={summary.next_steps} />
            )}
            {!hasAnyBullets(summary) && (
              <div className="mc-summary-loading">
                Short session — come back anytime with a specific market in mind.
              </div>
            )}
          </div>
        )}

        <div className="mc-feedback-actions">
          <button className="mc-feedback-submit" onClick={onDismiss}>
            Close
          </button>
        </div>
      </div>
    </div>
  );
};

function hasAnyBullets(s: SessionSummary): boolean {
  return (
    (s.explored?.length ?? 0) > 0 ||
    (s.top_picks?.length ?? 0) > 0 ||
    (s.next_steps?.length ?? 0) > 0
  );
}

interface SectionProps {
  title: string;
  items: string[];
}

const Section: React.FC<SectionProps> = ({ title, items }) => (
  <div className="mc-summary-section">
    <div className="mc-summary-section-title">{title}</div>
    <ul className="mc-summary-list">
      {items.map((item, i) => (
        <li key={i} className="mc-summary-item">
          {item}
        </li>
      ))}
    </ul>
  </div>
);
