/**
 * WS4 D2 ("Ranked Bars") — ChartRenderer wiring tests.
 *
 * jsdom can't actually RENDER Chart.js (no real canvas 2d context), so we mock
 * chart.js to capture the config passed to `new Chart(...)` and assert the D2
 * wiring: horizontal orientation, click-to-drill (window.sendPrompt), and the
 * rank tooltip callback. (The real bar geometry / pixel rendering is verified in
 * the browser QA — the eng-review's canvas-free strategy.)
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render } from "@testing-library/react";

// Capture the config handed to `new Chart()`.
let lastChartConfig: any = null;
vi.mock("chart.js", () => {
  class Chart {
    static register() {}
    static defaults: any = { color: "", font: {} };
    constructor(_ctx: unknown, config: any) {
      lastChartConfig = config;
    }
    destroy() {}
  }
  // Every named export ChartRenderer imports must exist (registered, unused here).
  const stub = {};
  return {
    Chart,
    BarController: stub, BarElement: stub, LineController: stub, LineElement: stub,
    PointElement: stub, PolarAreaController: stub, DoughnutController: stub, ArcElement: stub,
    CategoryScale: stub, LinearScale: stub, RadialLinearScale: stub,
    Filler: stub, Legend: stub, Tooltip: stub,
  };
});

import { ChartRenderer, refLineLabelPlacement, boxesOverlap } from "./ChartRenderer";

const horizontalConfig = {
  type: "bar" as const,
  title: "BUILDABLE PARCELS BY COUNTY",
  data: {
    labels: ["Fulton", "Gwinnett", "Cobb"],
    datasets: [{ data: [196187, 173507, 154665] }],
  },
  options: { indexAxis: "y", plugins: { tooltip: { enabled: true } } },
  orientation: "horizontal" as const,
  rankLabels: ["#1", "#2", "#3"],
  valueLabels: ["196,187", "173,507", "154,665"],
};

beforeEach(() => {
  lastChartConfig = null;
  // jsdom returns null from getContext by default → ChartRenderer's effect bails
  // before `new Chart`. Stub a truthy context so the wiring runs.
  (HTMLCanvasElement.prototype as any).getContext = vi.fn(() => ({}));
  delete (window as any).sendPrompt;
});

describe("ChartRenderer — D2 ranked bars wiring", () => {
  it("passes horizontal indexAxis through to Chart.js", () => {
    render(<ChartRenderer config={horizontalConfig} />);
    expect(lastChartConfig).not.toBeNull();
    expect(lastChartConfig.options.indexAxis).toBe("y");
  });

  it("clicking a bar calls window.sendPrompt with that county", () => {
    const sendPrompt = vi.fn();
    (window as any).sendPrompt = sendPrompt;
    render(<ChartRenderer config={horizontalConfig} />);
    // Simulate Chart.js invoking the wired onClick for bar index 1 (Gwinnett).
    lastChartConfig.options.onClick({}, [{ index: 1 }]);
    expect(sendPrompt).toHaveBeenCalledWith("Tell me more about Gwinnett");
  });

  it("does nothing on a click that hit no bar", () => {
    const sendPrompt = vi.fn();
    (window as any).sendPrompt = sendPrompt;
    render(<ChartRenderer config={horizontalConfig} />);
    lastChartConfig.options.onClick({}, []); // empty = clicked outside any bar
    expect(sendPrompt).not.toHaveBeenCalled();
  });

  it("tooltip label prepends the rank", () => {
    render(<ChartRenderer config={horizontalConfig} />);
    const labelCb = lastChartConfig.options.plugins.tooltip.callbacks.label;
    expect(labelCb({ dataIndex: 0, formattedValue: "196187" })).toBe("#1 · 196,187");
  });

  it("a vertical market chart gets no rank tooltip override (regression guard)", () => {
    const verticalMarket = {
      type: "bar" as const,
      data: { labels: ["A", "B"], datasets: [{ data: [1, 2] }] },
      options: { plugins: { tooltip: { enabled: false }, legend: { display: false } } },
      // no orientation / rankLabels → not a D2 ranking
    };
    render(<ChartRenderer config={verticalMarket} />);
    expect(lastChartConfig.options.indexAxis).toBeUndefined();
    // tooltip stays as the backend left it (disabled) — no D2 callback injected
    expect(lastChartConfig.options.plugins.tooltip.callbacks).toBeUndefined();
  });

  it("horizontal bars reserve right padding so end-labels don't clip", () => {
    // Browser QA (6/30): the value label sits to the RIGHT of each bar end;
    // the longest bar reaches the chart edge, so without a right reserve
    // "196.2K" rendered as "19". Horizontal must reserve > the vertical default.
    render(<ChartRenderer config={horizontalConfig} />);
    expect(lastChartConfig.options.layout.padding.right).toBe(56);
  });

  it("vertical bars keep the small right padding (labels sit ABOVE, not beside)", () => {
    const vertical = { ...horizontalConfig, orientation: "vertical" as const };
    render(<ChartRenderer config={vertical} />);
    expect(lastChartConfig.options.layout.padding.right).toBe(12);
  });
});

describe("refLineLabelPlacement — median-label collision (the maintainer 7/15)", () => {
  // The horizontal ref line is at pixel y = p; the label defaults ABOVE it at
  // (areaLeft+4, p-3). A NARROW data range puts the leftmost bar's value label
  // right at the line → collision → drop the label BELOW the line + pill. A WIDE
  // range leaves the leftmost bars well below the line → stays above, no pill.
  const p = 100;
  const labelW = 66; // ~ "median · 90d"

  it("narrow range (leftmost bar at the line) → drops below + pill", () => {
    const barLabels = [{ x: 30, y: p - 15, w: 18, h: 10 }]; // "89d" straddling the line
    const place = refLineLabelPlacement(0, p, labelW, barLabels);
    expect(place.drawPill).toBe(true);
    expect(place.y).toBeGreaterThan(p); // below the line, over the bar body
  });

  it("wide range (leftmost bar far below the line) → stays above, no pill", () => {
    const barLabels = [{ x: 30, y: p + 120, w: 18, h: 10 }]; // short bar, label way down
    const place = refLineLabelPlacement(0, p, labelW, barLabels);
    expect(place.drawPill).toBe(false);
    expect(place.y).toBeLessThan(p); // above the line (unchanged behavior)
    expect(place.x).toBe(4);
  });

  it("no bar labels → default above-line placement, no pill", () => {
    const place = refLineLabelPlacement(0, p, labelW, []);
    expect(place.drawPill).toBe(false);
    expect(place.y).toBe(p - 3);
  });

  it("boxesOverlap is a correct AABB intersection (edge-touch is NOT overlap)", () => {
    const a = { x: 0, y: 0, w: 10, h: 10 };
    expect(boxesOverlap(a, { x: 5, y: 5, w: 10, h: 10 })).toBe(true);
    expect(boxesOverlap(a, { x: 20, y: 0, w: 10, h: 10 })).toBe(false); // clear right
    expect(boxesOverlap(a, { x: 0, y: 20, w: 10, h: 10 })).toBe(false); // clear below
    expect(boxesOverlap(a, { x: 10, y: 0, w: 10, h: 10 })).toBe(false); // touching edge
  });
});
