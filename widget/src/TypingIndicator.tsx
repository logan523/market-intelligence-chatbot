import React from "react";

interface Props {
  status: "thinking" | "querying";
  // R1 (7/9) — watchdog "still working…" note from the `status` SSE event.
  // When present it replaces the stage label so a 30s+ turn visibly reports
  // progress instead of looking hung. The animated dots stay.
  note?: string;
}

const labels: Record<string, string> = {
  thinking: "Understanding your question...",
  querying: "Searching market data...",
};

// 8/3 — client-side reassurance for the mid-answer dead zone.
//
// Average prod latency is 18.8s and the first token typically lands around
// 9-10s. The backend fires "querying" BEFORE DSL generation starts, so
// "Searching market data..." then sits frozen through DSL gen, the ES round
// trip AND formatter startup — the longest stretch of the wait has the least
// movement behind it.
//
// The server watchdog that would say something only fires at 30s, so on a
// typical turn it never fires at all. These are the gap-fillers for the turns
// the watchdog will never reach. A real `note` from the watchdog always wins.
const LOCAL_NOTES: { after: number; text: string }[] = [
  { after: 7000, text: "Still pulling records..." },
  { after: 14000, text: "Larger search than usual — still going..." },
];

export const TypingIndicator: React.FC<Props> = ({ status, note }) => {
  const [localNote, setLocalNote] = React.useState<string | null>(null);

  React.useEffect(() => {
    // Mount-once: this component mounts when the turn starts and unmounts as
    // soon as the first token streams, so the timers are scoped to the wait
    // and cleanup is automatic.
    setLocalNote(null);
    const timers = LOCAL_NOTES.map(({ after, text }) =>
      setTimeout(() => setLocalNote(text), after)
    );
    return () => timers.forEach(clearTimeout);
  }, []);

  return (
    <div className="mc-typing" role="status" aria-live="polite">
      <div className="mc-typing-dots" aria-hidden="true">
        <span /><span /><span />
      </div>
      <span className="mc-typing-label">
        {note || localNote || labels[status]}
      </span>
    </div>
  );
};
