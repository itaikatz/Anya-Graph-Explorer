import { useEffect, useRef, useState } from "react";
import cytoscape, { type Core, type ElementDefinition } from "cytoscape";
import type { Edge } from "./api/client";

type Tip = { x: number; y: number; text: string };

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
  if (dim) {
    for (const e of edges) {
      if (e.used) {
        usedNodes.add(e.start);
        usedNodes.add(e.end);
      }
    }
  }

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
        nodes.set(n, { data: { id: n, label: n }, classes: cls.join(" ") });
      }
    }
    const id = `${e.start}|${e.relation}|${e.end}`;
    if (seen.has(id)) continue;
    seen.add(id);
    els.push({
      data: { id, source: e.start, target: e.end, label: e.relation, weight: e.weight ?? 1 },
      classes: dim && !e.used ? "faded" : "",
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
        text = `${t.data("source")}  ${t.data("label")}  ${t.data("target")}`;
      } else {
        const facts = t
          .connectedEdges()
          .map((e: cytoscape.EdgeSingular) => `${e.data("source")}  ${e.data("label")}  ${e.data("target")}`);
        text = facts.slice(0, 6).join("\n") + (facts.length > 6 ? `\n+${facts.length - 6} more` : "");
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

    cyRef.current = cy;

    // Keep cytoscape's backing store in sync with the container's display size.
    // A stale size leaves the canvas bitmap stretched vs. the logical coordinate
    // space, which offsets both rendering and hit-detection (hovering one node
    // reports another, and the tooltip lands in the wrong place).
    const ro = new ResizeObserver(() => {
      cy.resize();
      cy.fit(undefined, 30);
    });
    ro.observe(containerRef.current);

    return () => {
      ro.disconnect();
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
    const clamp = (lo: number, hi: number, v: number) => Math.max(lo, Math.min(hi, v));
    const n = cy.nodes().length || 1;
    cy.nodes().style({
      "font-size": Math.round(clamp(11, 30, 34 - 0.28 * n)),
      padding: `${Math.round(clamp(6, 16, 18 - 0.16 * n))}px`,
    });
    // Arrowheads + line width also scale: bigger when few nodes, smaller when many.
    const arrowScale = +clamp(1, 2.6, 2.9 - 0.06 * n).toFixed(2);
    const wf = clamp(1, 2, 2.2 - 0.025 * n); // edge-width multiplier
    cy.edges().style({
      "font-size": Math.round(clamp(8, 18, 20 - 0.16 * n)),
      "arrow-scale": arrowScale,
      width: `mapData(weight, 0, 12, ${(1 * wf).toFixed(2)}, ${(5 * wf).toFixed(2)})`,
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
