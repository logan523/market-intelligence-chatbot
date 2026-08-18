import React, { useRef, useEffect } from "react";
import {
  Chart,
  BarController,
  BarElement,
  LineController,
  LineElement,
  PointElement,
  PolarAreaController,
  DoughnutController,
  ArcElement,
  CategoryScale,
  LinearScale,
  RadialLinearScale,
  Filler,
  Legend,
  Tooltip,
} from "chart.js";

// Register only the chart types we use (tree-shaking)
Chart.register(
  BarController,
  BarElement,
  LineController,
  LineElement,
  PointElement,
  PolarAreaController,
  DoughnutController,
  ArcElement,
  CategoryScale,
  LinearScale,
  RadialLinearScale,
  Filler,
  Legend,
  Tooltip
);

export interface ChartConfig {
  type: "bar" | "line" | "polarArea" | "doughnut";
  title?: string;
  data: {
    labels: string[];
    datasets: Array<Record<string, unknown>>;
  };
  options?: Record<string, unknown>;
  valueLabels?: string[];
  caption?: string | null;
  // WS4 D2 ("Ranked Bars") — set by the backend for geo count rankings.
  orientation?: "vertical" | "horizontal";
  rankLabels?: string[]; // per-bar "#1"/"#2"… for the tooltip
  // Chart redesign (the stakeholder-approved 6-chart, 7/1) — all optional, default-off.
  subtitle?: string | null; // one-line context under the title
  referenceLine?: { value: number; label: string } | null; // benchmark line
  barDeltas?: string[]; // per-bar signed-% vs referenceLine.value
  legend?: boolean; // show the Chart.js legend
  centerTotal?: string | null; // doughnut center label ("N in view")
  series?: Array<{ label: string; values: number[]; style?: string }>; // multi-series line
  annotations?: Array<{ text: string; anchor?: string }>; // callouts ("+36% YTD")
}

// WS4 D2 — click-to-drill bridge. ChartRenderer fires a window CustomEvent that
// ChatPanel listens for and turns into a chat message. Declared here so TS knows
// window.sendPrompt exists.
declare global {
  interface Window {
    sendPrompt?: (text: string) => void;
  }
}

interface Props {
  config: ChartConfig;
}

// Topographic palette
const TOPO_GOLD = "#c4a35a";

// Chart redesign (7/15) — the reference-line ("median · N") label is anchored to
// the left edge just above the line. That assumes the shortest (leftmost,
// ascending-sorted) bars sit well below the line — TRUE for a wide data range,
// FALSE when the range is narrow (min ≈ median): the leftmost bars then sit AT
// the line and their value labels collide with the median label (the maintainer 7/15:
// "median · 90d" tangled over "89d"). Decide placement from box overlap, so the
// decision is unit-testable (the canvas draw itself is NOT — jsdom can't render
// Chart.js; see [[project_chart_browser_qa_mandatory]]). On collision, drop the
// label just BELOW the line — over the bar body, where no bar-top label lives —
// with an opaque pill for legibility. Nothing is hidden.
export interface LabelBox {
  x: number;
  y: number;
  w: number;
  h: number;
}
export function boxesOverlap(a: LabelBox, b: LabelBox): boolean {
  return a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
}
const REF_LABEL_H = 9; // ref-line label font px
// Placement for the horizontal-ref-line label on a VERTICAL bar chart.
// `p` = the line's pixel y; `barLabels` = nearby bar value/delta label boxes.
export function refLineLabelPlacement(
  areaLeft: number,
  p: number,
  labelW: number,
  barLabels: LabelBox[],
): { x: number; y: number; drawPill: boolean } {
  const x = areaLeft + 4;
  const above: LabelBox = { x, y: p - 3 - REF_LABEL_H, w: labelW, h: REF_LABEL_H };
  const collides = barLabels.some((b) => boxesOverlap(above, b));
  // above the line by default; below the line (over the bar body) on collision.
  return { x, y: collides ? p + REF_LABEL_H + 3 : p - 3, drawPill: collides };
}
function fillPill(
  c: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number,
): void {
  c.beginPath();
  c.moveTo(x + r, y);
  c.arcTo(x + w, y, x + w, y + h, r);
  c.arcTo(x + w, y + h, x, y + h, r);
  c.arcTo(x, y + h, x, y, r);
  c.arcTo(x, y, x + w, y, r);
  c.closePath();
  c.fill();
}

export const ChartRenderer: React.FC<Props> = ({ config }) => {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const chartRef = useRef<Chart | null>(null);

  useEffect(() => {
    if (!canvasRef.current) return;

    // Destroy previous chart instance
    if (chartRef.current) {
      chartRef.current.destroy();
    }

    const ctx = canvasRef.current.getContext("2d");
    if (!ctx) return;

    // Build plugins list
    const plugins: Array<Record<string, unknown>> = [];

    // Value labels plugin for bar charts
    if (config.type === "bar" && config.valueLabels) {
      const labels = config.valueLabels;
      const deltas = config.barDeltas ?? [];
      plugins.push({
        id: "topoValueLabels",
        afterDraw(chart: Chart) {
          const chartCtx = chart.ctx;
          const meta = chart.getDatasetMeta(0);
          const numBars = meta.data.length;
          // WS4 D2 — horizontal bars place the value label at the END of each
          // bar (to its right), not above it; and they stack one-per-row, so
          // there's no horizontal-overlap shrink to do.
          const isHorizontal = config.orientation === "horizontal";

          let fontSize = 10;
          chartCtx.font = `500 ${fontSize}px 'DM Mono', monospace`;
          if (!isHorizontal) {
            const availWidth = chart.chartArea.width / numBars;
            let maxW = 0;
            labels.forEach((l) => {
              maxW = Math.max(maxW, chartCtx.measureText(l).width);
            });
            if (maxW > availWidth * 0.85) {
              fontSize = Math.max(7, Math.floor((fontSize * availWidth * 0.85) / maxW));
              chartCtx.font = `500 ${fontSize}px 'DM Mono', monospace`;
            }
          }

          chartCtx.textAlign = isHorizontal ? "left" : "center";
          chartCtx.textBaseline = isHorizontal ? "middle" : "alphabetic";
          const deltaFont = `500 ${Math.max(7, fontSize - 1)}px 'DM Mono', monospace`;
          const valueFont = `500 ${fontSize}px 'DM Mono', monospace`;
          meta.data.forEach((bar, i) => {
            if (!labels[i]) return;
            // WS-A — the gold value label, plus (when present) a muted per-bar
            // delta vs the reference line. Count rankings leave deltas empty
            // (their story is share, shown in the tooltip), so nothing extra draws.
            const delta = deltas[i];
            chartCtx.fillStyle = TOPO_GOLD;
            chartCtx.font = valueFont;
            if (isHorizontal) {
              chartCtx.fillText(labels[i], bar.x + 6, bar.y); // right of bar end
              if (delta) {
                const vw = chartCtx.measureText(labels[i]).width;
                chartCtx.fillStyle = "#7a9f7a";
                chartCtx.font = deltaFont;
                chartCtx.fillText(delta, bar.x + 6 + vw + 6, bar.y);
              }
            } else {
              chartCtx.fillText(labels[i], bar.x, bar.y - 6); // above the bar
              if (delta) {
                chartCtx.fillStyle = "#7a9f7a";
                chartCtx.font = deltaFont;
                chartCtx.fillText(delta, bar.x, bar.y - 6 - fontSize - 1);
              }
            }
          });
        },
      });
    }

    // WS-A — reference/benchmark line (median / "typical county") across the
    // value axis, with its label. Vertical bars → horizontal line at y=ref;
    // horizontal bars → vertical line at x=ref. Drawn on top so it reads over
    // the bars (matches the mockup).
    if (config.type === "bar" && config.referenceLine) {
      const ref = config.referenceLine;
      const refHorizontal = config.orientation === "horizontal";
      plugins.push({
        id: "topoReferenceLine",
        afterDraw(chart: Chart) {
          const c = chart.ctx;
          const area = chart.chartArea;
          const valueScale = refHorizontal ? chart.scales.x : chart.scales.y;
          if (!valueScale) return;
          const p = valueScale.getPixelForValue(ref.value);
          c.save();
          c.strokeStyle = "rgba(196,163,90,0.55)";
          c.lineWidth = 1;
          c.setLineDash([4, 3]);
          c.beginPath();
          if (refHorizontal) {
            c.moveTo(p, area.top);
            c.lineTo(p, area.bottom);
          } else {
            c.moveTo(area.left, p);
            c.lineTo(area.right, p);
          }
          c.stroke();
          c.setLineDash([]);
          c.fillStyle = "#a8c2aa";
          c.font = "500 9px 'DM Mono', monospace";
          c.textBaseline = "alphabetic";
          if (refHorizontal) {
            c.textAlign = "center";
            c.fillText(ref.label, Math.min(Math.max(p, area.left + 40), area.right - 40), area.top - 3);
          } else {
            // vertical bars — horizontal ref line at y=p, label at the left edge.
            // L1 (7/2) moved it here from the right (where it hit the tallest
            // bar). But a NARROW range (min ≈ median) puts the shortest LEFT bars
            // at the line too, so it now collides on the left (the maintainer 7/15:
            // "median · 90d" over "89d"). Measure the leftmost bars' value+delta
            // boxes; on overlap drop the label below the line over the bar body
            // (clear of every bar-top label) with an opaque pill for legibility.
            c.textAlign = "left";
            const labelW = c.measureText(ref.label).width;
            const meta = chart.getDatasetMeta(0);
            const vlabels = config.valueLabels ?? [];
            const dlabels = config.barDeltas ?? [];
            c.font = "500 10px 'DM Mono', monospace"; // bar-label font, for boxes
            const barBoxes: LabelBox[] = [];
            meta.data.slice(0, 2).forEach((bar, i) => {
              const vl = vlabels[i];
              if (!vl) return;
              const w = c.measureText(vl).width;
              barBoxes.push({ x: bar.x - w / 2, y: bar.y - 16, w, h: 10 }); // value
              if (dlabels[i]) barBoxes.push({ x: bar.x - w / 2, y: bar.y - 27, w, h: 10 }); // delta
            });
            c.font = "500 9px 'DM Mono', monospace"; // restore ref-label font
            const place = refLineLabelPlacement(area.left, p, labelW, barBoxes);
            if (place.drawPill) {
              c.fillStyle = "rgba(10,17,10,0.9)";
              fillPill(c, place.x - 2, place.y - REF_LABEL_H - 1, labelW + 6, REF_LABEL_H + 5, 3);
            }
            c.fillStyle = "#a8c2aa";
            c.fillText(ref.label, place.x, place.y);
          }
          c.restore();
        },
      });
    }

    // WS-B — doughnut center total, drawn in the hole ("N" over "in view").
    if (config.type === "doughnut" && config.centerTotal) {
      const centerLines = config.centerTotal.split("\n");
      plugins.push({
        id: "topoCenterTotal",
        afterDraw(chart: Chart) {
          const c = chart.ctx;
          const area = chart.chartArea;
          const cx = (area.left + area.right) / 2;
          const cy = (area.top + area.bottom) / 2;
          c.save();
          c.textAlign = "center";
          c.textBaseline = "middle";
          c.fillStyle = TOPO_GOLD;
          c.font = "600 18px 'Syne', sans-serif";
          c.fillText(centerLines[0], cx, cy - (centerLines.length > 1 ? 8 : 0));
          if (centerLines[1]) {
            c.fillStyle = "#7a9f7a";
            c.font = "500 9px 'DM Mono', monospace";
            c.fillText(centerLines[1], cx, cy + 10);
          }
          c.restore();
        },
      });
    }

    // WS-D/E — chart annotations (e.g. "+36% YTD") drawn as a corner callout.
    if (config.annotations && config.annotations.length > 0) {
      const anns = config.annotations;
      plugins.push({
        id: "topoAnnotations",
        afterDraw(chart: Chart) {
          const c = chart.ctx;
          const area = chart.chartArea;
          c.save();
          c.font = "600 13px 'Syne', sans-serif";
          c.fillStyle = TOPO_GOLD;
          c.textBaseline = "top";
          anns.forEach((a) => {
            const anchor = a.anchor ?? "top-right";
            const y = anchor.includes("bottom") ? area.bottom - 18 : area.top + 4;
            if (anchor.includes("left")) {
              c.textAlign = "left";
              c.fillText(a.text, area.left + 6, y);
            } else {
              c.textAlign = "right";
              c.fillText(a.text, area.right - 6, y);
            }
          });
          c.restore();
        },
      });
    }

    // Set font defaults for this chart
    Chart.defaults.color = "#7a9f7a";
    Chart.defaults.font.family = "'DM Mono', monospace";
    Chart.defaults.font.size = 11;

    // Phase 7L.1 (the stakeholder Test 5 round 2, Apr 27 2026): line charts need
    // visible Y-axis ticks or they're impossible to read (the stakeholder: "no Y
    // axis so its kinda hard to read"). Bar charts use external value
    // labels (afterDraw plugin), so they don't need axis ticks — adding
    // them would just duplicate the per-bar labels. Polar charts use
    // their own radial scale.
    // Note: ChartConfig.type is "bar" | "line" | "polarArea" — area
    // charts in this codebase ARE just line charts with `fill: true`
    // in dataset options, so the "line" branch covers them.
    const themedScales = config.type === "line"
      ? {
          y: {
            display: true,
            grid: { color: "rgba(74, 158, 92, 0.10)" },
            ticks: { color: "#7a9f7a", font: { size: 10 } },
            border: { color: "rgba(74, 158, 92, 0.25)" },
          },
          x: {
            display: true,
            grid: { display: false },
            ticks: { color: "#a8c2aa", font: { size: 10 } },
            border: { color: "rgba(74, 158, 92, 0.25)" },
          },
        }
      : undefined;

    // WS4 D2 — base options + tooltip/click wiring. config.options carries the
    // backend's indexAxis/scales/plugins (incl. tooltip.enabled for rankings).
    const baseOptions = (config.options as Record<string, unknown>) ?? {};
    const basePlugins = (baseOptions.plugins as Record<string, unknown>) ?? {};
    const tooltipsOn =
      ((basePlugins.tooltip as { enabled?: boolean } | undefined)?.enabled) === true;
    const rankLabels = config.rankLabels ?? [];

    // WS-C — county-name clipping fix (chart 2). On horizontal ranked bars the
    // county names are the Y-axis category ticks; long names clipped in prod
    // ("can be happening in prod" — the maintainer). Bound the label length (real GA
    // names ≤13 chars, e.g. "Chattahoochee", are untouched) AND force the axis
    // wide enough to fit the longest, so a label can never be cut off. Empirical
    // — verified in the browser QA pass; the width heuristic is tuned there.
    if (config.type === "bar" && config.orientation === "horizontal") {
      const scales = (baseOptions.scales ?? {}) as Record<string, unknown>;
      const yAxis = (scales.y ?? {}) as Record<string, unknown>;
      const MAX_CHARS = 16;
      yAxis.ticks = {
        ...((yAxis.ticks as Record<string, unknown>) ?? {}),
        autoSkip: false,
        padding: 4,
        callback(this: { getLabelForValue: (v: number) => string }, value: number) {
          const raw = this.getLabelForValue(value) ?? "";
          return raw.length > MAX_CHARS ? raw.slice(0, MAX_CHARS - 1) + "…" : raw;
        },
      };
      yAxis.afterFit = (scale: { width: number }) => {
        const labels = (config.data.labels ?? []) as string[];
        const longest = labels.reduce((m, l) => Math.max(m, (l ?? "").length), 0);
        const needed = Math.min(longest, MAX_CHARS) * 6 + 12; // ~6px/char @ 9px mono
        if (scale.width < needed) scale.width = needed;
      };
      scales.y = yAxis;
      (baseOptions as Record<string, unknown>).scales = scales;
    }

    chartRef.current = new Chart(ctx, {
      type: config.type,
      data: config.data as never,
      options: {
        ...baseOptions,
        responsive: true,
        maintainAspectRatio: true,
        aspectRatio: config.type === "polarArea" || config.type === "doughnut" ? 1.2 : 2,
        // Phase 7L (the stakeholder Test 5, Apr 26 2026): reserve top padding so the
        // afterDraw value-label plugin can render labels above tall bars
        // without clipping at the canvas top edge. Right padding helps
        // the rightmost bar's label stay inside the canvas.
        layout: {
          // WS4 D2 — horizontal ranked bars draw the value label to the RIGHT
          // of each bar end (afterDraw plugin, bar.x + 6). The longest bar
          // reaches the chart-area edge, so reserve right padding or the label
          // clips (browser QA caught "196.2K" rendering as "19"). Vertical bars
          // label ABOVE, so they only need the top reserve.
          padding: {
            top: 24,
            right: config.orientation === "horizontal" ? 56 : 12,
            bottom: 0,
            left: config.orientation === "horizontal" ? 8 : 0,
          },
        },
        // Phase 7L.1: themed axes for line/area only. For bar/polar,
        // fall back to whatever config.options.scales already specified.
        ...(themedScales ? { scales: themedScales } : {}),
        // WS4 D2 — click-to-drill: clicking a bar asks about that entity via
        // the window.sendPrompt bridge (ChatPanel turns it into a message).
        onClick: (_evt: unknown, elements: Array<{ index: number }>) => {
          if (elements && elements.length > 0) {
            const label = config.data.labels[elements[0].index];
            if (label && typeof window.sendPrompt === "function") {
              window.sendPrompt(`Tell me more about ${label}`);
            }
          }
        },
        onHover: (evt: { native?: Event }, elements: unknown[]) => {
          const t = evt?.native?.target as HTMLElement | undefined;
          if (t) t.style.cursor = elements && elements.length > 0 ? "pointer" : "default";
        },
        // WS4 D2 — themed rank tooltip (only when the backend turned tooltips
        // on, i.e. a ranking). Merge over basePlugins so legend stays as-is.
        plugins: {
          ...basePlugins,
          ...(tooltipsOn
            ? {
                tooltip: {
                  enabled: true,
                  backgroundColor: "rgba(10,17,10,0.95)",
                  titleColor: TOPO_GOLD,
                  bodyColor: "#a8c2aa",
                  borderColor: "rgba(196,163,90,0.3)",
                  borderWidth: 1,
                  callbacks: {
                    label: (item: { dataIndex: number; formattedValue: string }) => {
                      const rank = rankLabels[item.dataIndex];
                      const val = config.valueLabels?.[item.dataIndex] ?? item.formattedValue;
                      return rank ? `${rank} · ${val}` : `${val}`;
                    },
                  },
                },
              }
            : {}),
        },
      } as never,
      plugins: plugins as never,
    });

    return () => {
      if (chartRef.current) {
        chartRef.current.destroy();
        chartRef.current = null;
      }
    };
  }, [config]);

  return (
    <div className="mc-chart-container">
      {config.title && <div className="mc-chart-label">{config.title}</div>}
      {config.subtitle && <div className="mc-chart-subtitle">{config.subtitle}</div>}
      <canvas ref={canvasRef} />
      {config.caption && <div className="mc-chart-caption">{config.caption}</div>}
    </div>
  );
};
