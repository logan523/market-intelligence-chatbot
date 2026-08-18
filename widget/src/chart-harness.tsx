// DEV-ONLY chart-render QA harness (chart redesign, 7/1). NOT shipped — the
// IIFE build uses vite lib mode with a different entry, so this file is ignored
// by `npm run build`. It renders the real ChartRenderer with faithful
// backend-emitted configs (chart-harness-data.json) so canvas rendering
// (ref-line, deltas, donut center, county-name clipping) can be browser-QA'd
// deterministically without a backend/SSE round-trip.
import { createRoot } from "react-dom/client";
import { ChartRenderer, type ChartConfig } from "./ChartRenderer";
import configs from "./chart-harness-data.json";

const TITLES = [
  "Chart 1 — vertical DOM bar (median ref-line + per-bar deltas + subtitle)",
  "Chart 2 — horizontal ranked buildable (clip test: 'Chattahoochee' + share labels + typical-county line)",
  "Chart 4 — doughnut property-type (center total 'N in view' + legend)",
  "Chart 5 — line: this-year (solid gold) vs last-year (faint dashed) + '+36% YTD' annotation + legend",
  "Chart 6 — 4-county multi-series line (brighter = higher final price) + legend",
];

function App() {
  return (
    <div
      style={{
        background: "#0a110a",
        minHeight: "100vh",
        padding: 24,
        color: "#a8c2aa",
        fontFamily: "'DM Mono', monospace",
      }}
    >
      <h1 style={{ color: "#c4a35a", fontSize: 15, fontWeight: 600 }}>
        Chart redesign render harness — WS-A / WS-B / WS-C
      </h1>
      {(configs as ChartConfig[]).map((cfg, i) => (
        <div
          key={i}
          style={{
            maxWidth: 560,
            margin: "20px 0",
            padding: 16,
            border: "1px solid #2a4a2a",
            borderRadius: 8,
            background: "#0d150d",
          }}
        >
          <div style={{ fontSize: 11, color: "#7a9f7a", marginBottom: 10 }}>{TITLES[i]}</div>
          <ChartRenderer config={cfg} />
        </div>
      ))}
    </div>
  );
}

createRoot(document.getElementById("root")!).render(<App />);
