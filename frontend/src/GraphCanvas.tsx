import { useEffect, useRef, useState } from "react";
import cytoscape, { type Core, type ElementDefinition } from "cytoscape";
import type { Edge } from "./api/client";

type Tip = { x: number; y: number; text: string };

const clamp = (lo: number, hi: number, v: number) => Math.max(lo, Math.min(hi, v));

// Zoom clamping: as you zoom in, node/label/edge sizes shrink in graph-space so
// their on-screen size stays ~constant. Zooming then buys spacing + readable
// labels (de-cluttering) instead of a photographically enlarged copy.
// MAX_GROW = how much bigger than the fit-view rendering we let things get
// before pinning; MIN_FACTOR = safety floor so graph-space sizes never collapse.
const MAX_GROW = 1.9;
const MIN_FACTOR = 0.3;

// Base (fit-view) style values, sized to node count and reused by the zoom clamp.
type BaseStyle = {
  nodeFont: number;
  nodePad: number;
  edgeFont: number;
  arrowScale: number;
  wLo: number;
  wHi: number;
};

const STYLE: cytoscape.StylesheetCSS[] = [
  {
    selector: "node",
    css: {
      "background-color": "#7c3aed",
      label: "data(label)",
      color: "#fff",
      "font-size": 14,
      "text-valign": "center",
      "text-halign": "center",
      "text-wrap": "wrap",
      "text-max-width": "140px",
      shape: "round-rectangle",
      width: "label",
      height: "label",
      padding: "10px",
    },
  },
  {
    // Anchor nodes = the concepts/endpoints that produced the current view.
    selector: "node.anchor",
    css: { "background-color": "#db2777", "font-weight": "bold" },
  },
  // Cited-by-the-LLM nodes: pink like anchors, but dimmer/distinct (DECISIONS.md D15).
  { selector: "node.cited", css: { "background-color": "#9b3a63" } },
  // Surfaced-but-uncited elements are dimmed (see DECISIONS.md D15).
  { selector: "node.faded", css: { opacity: 0.28 } },
  { selector: "edge.faded", css: { opacity: 0.12 } },
  // Learned (taught) elements: teal outline / dashed edge to distinguish from ConceptNet.
  { selector: "node.learned", css: { "border-width": 3, "border-color": "#14b8a6" } },
  {
    selector: "edge.learned",
    css: { "line-color": "#14b8a6", "target-arrow-color": "#14b8a6", "line-style": "dashed" },
  },
  // Hovering un-dims the element + its neighbours (declared last so it wins).
  { selector: "node.spotlight", css: { opacity: 1 } },
  { selector: "edge.spotlight", css: { opacity: 1 } },
  {
    selector: "edge",
    css: {
      "curve-style": "bezier",
      "target-arrow-shape": "triangle",
      "line-color": "#5b6472",
      "target-arrow-color": "#5b6472",
      width: "mapData(weight, 0, 12, 1, 5)",
      label: "data(label)",
      "font-size": 9,
      color: "#d4d4d8",
      "text-rotation": "autorotate",
      // Opaque chip behind the label: readable and visually above the line.
      // (Edge labels draw below nodes by default, which is what we want.)
      "text-background-color": "#15141b",
      "text-background-opacity": 1,
      "text-background-shape": "roundrectangle",
      "text-background-padding": "2px",
    },
  },
];

function toElements(edges: Edge[], anchors: Set<string>): ElementDefinition[] {
  // Dim non-cited elements only when the LLM cited something (Ask views);
  // explore/path views have no cited edges, so nothing is dimmed.
  const dim = edges.some((e) => e.used);
  const usedNodes = new Set<string>();
  const learnedNodes = new Set<string>();    // touched by a learned edge
  const canonicalNodes = new Set<string>();  // touched by a non-learned edge
  for (const e of edges) {
    if (e.used) {
      usedNodes.add(e.start);
      usedNodes.add(e.end);
    }
    const set = e.source === "learned" ? learnedNodes : canonicalNodes;
    set.add(e.start);
    set.add(e.end);
  }
  // Outline nodes that come ONLY from learned facts (e.g. "fido", "user"); shared
  // nodes like "dog" stay plain and act as the visible bridge to ConceptNet.
  const learnedOnly = (n: string) => learnedNodes.has(n) && !canonicalNodes.has(n);

  const nodes = new Map<string, ElementDefinition>();
  const els: ElementDefinition[] = [];
  const seen = new Set<string>();
  for (const e of edges) {
    for (const n of [e.start, e.end]) {
      if (!nodes.has(n)) {
        const cls: string[] = [];
        if (anchors.has(n)) {
          cls.push("anchor");
        } else if (dim) {
          cls.push(usedNodes.has(n) ? "cited" : "faded");
        }
        if (learnedOnly(n)) cls.push("learned");
        nodes.set(n, { data: { id: n, label: n }, classes: cls.join(" ") });
      }
    }
    const id = `${e.start}|${e.relation}|${e.end}`;
    if (seen.has(id)) continue;
    seen.add(id);
    const ecls: string[] = [];
    if (dim && !e.used) ecls.push("faded");
    if (e.source === "learned") ecls.push("learned");
    els.push({
      data: {
        id,
        source: e.start,
        target: e.end,
        label: e.relation,
        weight: e.weight ?? 1, // width mapping needs a number; rawWeight keeps null for display
        rawWeight: e.weight,
        similarity: e.similarity, // cosine to the question; null off the Ask path
      },
      classes: ecls.join(" "),
    });
  }
  return [...nodes.values(), ...els];
}

export default function GraphCanvas({
  edges,
  anchors = [],
  onNodeTap,
}: {
  edges: Edge[];
  anchors?: string[];
  onNodeTap?: (name: string) => void;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const cyRef = useRef<Core | null>(null);
  const [tip, setTip] = useState<Tip | null>(null);
  // Keep the latest tap handler without re-registering the listener.
  const tapRef = useRef(onNodeTap);
  tapRef.current = onNodeTap;
  // State for zoom clamping (see MAX_GROW): base sizes, the fit-view zoom we
  // clamp against, and an rAF guard so wheel/pinch don't restyle every tick.
  const baseRef = useRef<BaseStyle | null>(null);
  const refZoomRef = useRef(1);
  const rafRef = useRef<number | null>(null);

  // Re-derive graph-space sizes from the current zoom so rendered size stays
  // pinned near the fit view once you zoom past MAX_GROW.
  const applyZoomClamp = () => {
    const cy = cyRef.current;
    const base = baseRef.current;
    if (!cy || !base) return;
    const factor = clamp(MIN_FACTOR, 1, (MAX_GROW * refZoomRef.current) / cy.zoom());
    cy.nodes().style({
      "font-size": Math.round(base.nodeFont * factor),
      padding: `${Math.round(base.nodePad * factor)}px`,
    });
    cy.edges().style({
      "font-size": Math.round(base.edgeFont * factor),
      "arrow-scale": +(base.arrowScale * factor).toFixed(2),
      width: `mapData(weight, 0, 12, ${(base.wLo * factor).toFixed(2)}, ${(base.wHi * factor).toFixed(2)})`,
    });
  };
  const clampRef = useRef(applyZoomClamp);
  clampRef.current = applyZoomClamp;

  // Initialise cytoscape once.
  useEffect(() => {
    if (!containerRef.current) return;
    const cy = cytoscape({ container: containerRef.current, style: STYLE, elements: [] });
    cy.on("tap", "node", (evt) => tapRef.current?.(evt.target.id()));

    // Hover tooltip: "source relation target" for an edge; the connecting
    // fact(s) for a node.
    cy.on("mouseover", (evt) => {
      const t = evt.target;
      if (t === cy) return; // background
      const p = evt.renderedPosition;
      if (!p) return;
      let text: string;
      if (t.isEdge()) {
        // The triple plus its scores. Provenance/cited status is shown by colour (legend);
        // weight and cosine are the numbers colour can't convey. Cosine is Ask-path only.
        const triple = `${t.data("source")}  ${t.data("label")}  ${t.data("target")}`;
        const w = t.data("rawWeight");
        const sim = t.data("similarity");
        const parts: string[] = [];
        if (w != null) parts.push(`ConceptNet weight ${(+w).toFixed(2)}`);
        if (sim != null) parts.push(`cosine ${(+sim).toFixed(2)}`);
        text = parts.length ? `${triple}\n${parts.join("  ·  ")}` : triple;
      } else {
        // Node: just the connecting fact(s). Its name is on the chip and its
        // classification is shown by colour (legend), so no header is needed.
        const facts = t
          .connectedEdges()
          .map((e: cytoscape.EdgeSingular) => `${e.data("source")}  ${e.data("label")}  ${e.data("target")}`);
        text =
          facts.slice(0, 6).join("\n") + (facts.length > 6 ? `\n+${facts.length - 6} more` : "");
        if (!text) text = t.id();
      }
      // Temporarily un-dim the hovered element and its neighbours.
      const spot = t.isEdge() ? t.union(t.connectedNodes()) : t.closedNeighborhood();
      spot.addClass("spotlight");
      setTip({ x: p.x, y: p.y, text });
    });
    cy.on("mouseout", () => {
      setTip(null);
      cy.elements().removeClass("spotlight");
    });
    cy.on("pan zoom drag", () => {
      setTip(null);
      cy.elements().removeClass("spotlight");
    });

    // Clamp sizes on zoom (rAF-throttled: zoom fires continuously on wheel/pinch).
    cy.on("zoom", () => {
      if (rafRef.current != null) return;
      rafRef.current = requestAnimationFrame(() => {
        rafRef.current = null;
        clampRef.current();
      });
    });

    cyRef.current = cy;

    // Keep cytoscape's backing store in sync with the container's display size.
    // A stale size leaves the canvas bitmap stretched vs. the logical coordinate
    // space, which offsets both rendering and hit-detection (hovering one node
    // reports another, and the tooltip lands in the wrong place).
    const ro = new ResizeObserver(() => {
      cy.resize();
      cy.fit(undefined, 30);
      // fit() changed the zoom; re-anchor the clamp reference to the new fit.
      refZoomRef.current = cy.zoom();
      clampRef.current();
    });
    ro.observe(containerRef.current);

    return () => {
      ro.disconnect();
      if (rafRef.current != null) cancelAnimationFrame(rafRef.current);
      cy.destroy();
      cyRef.current = null;
    };
  }, []);

  // Redraw whenever the edge set or anchors change (replace-per-query).
  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;
    cy.resize(); // ensure correct dimensions before layout / boundingBox
    // Replace elements atomically (more robust than remove()+add()).
    cy.json({ elements: toElements(edges, new Set(anchors)) });

    // Responsive sizing: few nodes -> large nodes/fonts; many -> small to fit.
    // These are the "fit view" base sizes; applyZoomClamp scales them down as
    // you zoom in so the on-screen size stays legible instead of magnifying.
    const n = cy.nodes().length || 1;
    const wf = clamp(1, 2, 2.2 - 0.025 * n); // edge-width multiplier
    baseRef.current = {
      nodeFont: Math.round(clamp(11, 30, 34 - 0.28 * n)),
      nodePad: Math.round(clamp(6, 16, 18 - 0.16 * n)),
      edgeFont: Math.round(clamp(8, 18, 20 - 0.16 * n)),
      arrowScale: +clamp(1, 2.6, 2.9 - 0.06 * n).toFixed(2),
      wLo: 1 * wf,
      wHi: 5 * wf,
    };
    cy.nodes().style({
      "font-size": baseRef.current.nodeFont,
      padding: `${baseRef.current.nodePad}px`,
    });
    cy.edges().style({
      "font-size": baseRef.current.edgeFont,
      "arrow-scale": baseRef.current.arrowScale,
      width: `mapData(weight, 0, 12, ${baseRef.current.wLo.toFixed(2)}, ${baseRef.current.wHi.toFixed(2)})`,
    });

    // cose: built-in force-directed "cloud". Weight-aware — higher-weight edges
    // pull harder (shorter ideal length), so strongly-related nodes sit closer.
    // Weight is mapped gently (log) since ConceptNet weights are unnormalised.
    const len = (e: cytoscape.EdgeSingular) =>
      Math.max(55, 160 - 24 * Math.log2(1 + (e.data("weight") || 1)));
    // Lay out into the canvas's actual aspect ratio so the cloud fills the
    // wide space instead of piling up vertically.
    const elDiv = containerRef.current;
    const boundingBox = elDiv
      ? { x1: 0, y1: 0, w: elDiv.clientWidth, h: elDiv.clientHeight }
      : undefined;
    cy.layout({
      name: "cose",
      animate: false,
      fit: true,
      padding: 30,
      boundingBox,
      nodeRepulsion: () => 12000,
      idealEdgeLength: len,
      edgeElasticity: (e) => 50 + 10 * (e.data("weight") || 1),
      gravity: 0.25,
      nodeOverlap: 24,
      numIter: 1500,
    }).run();

    // Layout ran with fit:true, so cy.zoom() is now the fit zoom — anchor the
    // clamp to it so zooming past it de-clutters rather than magnifies.
    refZoomRef.current = cy.zoom();
    clampRef.current();
  }, [edges, anchors]);

  return (
    <div className="cy-wrap">
      <div className="cy" ref={containerRef} />
      {tip && (
        <div className="cy-tip" style={{ left: tip.x, top: tip.y }}>
          {tip.text}
        </div>
      )}
    </div>
  );
}
