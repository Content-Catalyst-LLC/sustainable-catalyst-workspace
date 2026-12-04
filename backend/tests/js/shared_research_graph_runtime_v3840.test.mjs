// node --test backend/tests/js/shared_research_graph_runtime_v3840.test.mjs
// Pure helpers of the v3.84.0 shared research graph runtime (SC-019; gaps G1-G6). The runtime file is a browser IIFE
// that attaches SCSharedResearchGraphRuntime to globalThis, so it is loaded with createRequire.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";

const require = createRequire(import.meta.url);
const ASSETS = new URL("../../../standalone/assets/", import.meta.url);
require(new URL("sc-shared-research-graph-runtime-v3840.js", ASSETS).pathname);
const R = globalThis.SCSharedResearchGraphRuntime;
const H = R.helpers;
const fixture = JSON.parse(readFileSync(new URL("../fixtures/shared_graph_community_rev11.json", import.meta.url)));

const LEGACY = {
  schema: "sc-shared-research-graph/1.0",
  nodes: [{ id: "p", kind: "project", group: "project" }, { id: "s", kind: "source", group: "source" }],
  edges: [{ source: "p", target: "s", relation: "contains-source", explicit: true }],
};

test("version and exports", () => {
  assert.equal(R.version, "3.84.0");
  assert.equal(typeof R.create, "function");
  assert.equal(R.create().version, "3.84.0");
});

test("a 1.0 graph keeps the 1.0 presentation: no communities, weights, inferred styling or uncertainty", () => {
  const enc = H.encodings(LEGACY);
  assert.deepEqual(enc, { communities: false, weights: false, inferred: false, documented: true, uncertain: false, secondary: false });
  assert.equal(H.resolveColorBy(LEGACY, {}), "group");
  assert.equal(H.resolveColorBy(LEGACY, { colorBy: "community" }), "group");
  assert.equal(H.clusterKey(LEGACY.nodes[1], "community"), "source");
  assert.equal(H.edgeClass(LEGACY.edges[0]), "sgr-edge documented");
  assert.equal(H.edgeWidth(LEGACY.edges[0], 0), null);
  assert.equal(H.edgeDirected(LEGACY.edges[0]), true);
  assert.deepEqual(H.edgeQualifiers(LEGACY.edges[0]), []);
});

test("community colouring and clustering use the producer's community, in legend order (G1)", () => {
  assert.equal(H.hasCommunities(fixture), true);
  assert.equal(H.resolveColorBy(fixture, {}), "community");
  assert.equal(H.resolveColorBy(fixture, { colorBy: "group" }), "group");
  const order = H.communityOrder(fixture);
  assert.deepEqual(order.slice(0, fixture.communities.length), fixture.communities.map((c) => c.id));
  const idx = H.communityIndex(fixture);
  order.forEach((id, i) => assert.equal(idx.get(id), i % H.PALETTE_SIZE));
  const topic = fixture.nodes.find((n) => n.kind === "topic");
  assert.equal(H.clusterKey(topic, "community"), topic.community);
  assert.equal(H.clusterKey(topic, "group"), topic.group || topic.kind);
  assert.equal(H.communityLabel(fixture, fixture.communities[0].id), fixture.communities[0].label);
});

test("edge weight scales width monotonically and only when declared (G2)", () => {
  const max = H.maxWeight(fixture.edges);
  assert.ok(max > 0);
  const w1 = H.edgeWidth({ weight: 1 }, max), w2 = H.edgeWidth({ weight: max }, max);
  assert.ok(w1 >= 1 && w2 <= 5 && w2 > w1);
  assert.equal(H.edgeWidth({ weight: "3" }, max), null);
  assert.equal(H.edgeWidth({ weight: 0 }, max), null);
});

test("inferred relationships are always distinguishable from documented ones (G3)", () => {
  const co = fixture.edges.find((e) => e.relation === "co-occurs-with");
  assert.match(H.edgeClass(co), /\binferred\b/);
  assert.doesNotMatch(H.edgeClass(co), /\bdocumented\b/);
  assert.match(H.edgeDescription(co), /inferred/);
  assert.equal(H.edgeDirected(co), false);
  assert.ok(H.edgeQualifiers(co).includes("inferred"));
  assert.match(H.edgeDescription({ relation: "supports" }), /documented/);
  assert.equal(H.encodings(fixture).inferred, true);
});

test("uncertainty comes from the producer, never invented (G4)", () => {
  const weak = fixture.nodes.find((n) => n.id === "t:a2");
  assert.equal(H.isUncertain(weak, fixture), true);
  assert.equal(H.isUncertain({ membershipStability: 0.2 }, { semantics: {} }), false); // no declared threshold
  assert.equal(H.isUncertain({ membershipStability: 0.2 }, { semantics: { uncertainBelow: 0.5 } }), true);
  assert.equal(H.isUncertain({ membershipStability: 0.2, uncertain: false }, { semantics: { uncertainBelow: 0.5 } }), false);
  assert.equal(H.isUncertain({}, fixture), false);
});

test("secondary memberships are detected for the ring (primary and secondary memberships)", () => {
  assert.equal(H.encodings(fixture).secondary, true);
  const pub = fixture.nodes.find((n) => (n.secondaryCommunities || []).length);
  assert.ok(pub && pub.community && pub.secondaryCommunities[0].community !== pub.community);
});

test("the standalone stylesheet is scoped and themeable (G5)", () => {
  const css = readFileSync(new URL("sc-shared-research-graph-runtime-v3840.css", ASSETS), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  const selectors = [];
  const strip = (s) => s.replace(/@media[^{]*\{/g, "");
  for (const m of strip(css).matchAll(/([^{}]+)\{[^{}]*\}/g)) selectors.push(...m[1].split(",").map((s) => s.trim()).filter(Boolean));
  assert.ok(selectors.length > 60);
  const scoped = (s) => s.startsWith(":where(.sgr-v3840) ") || s === ":where(.shared-research-graph.sgr-v3840)" || s.startsWith(".sgr-v3840.") || s.startsWith(".shared-research-graph.sgr-v3840")
    || s.startsWith('[data-sgr-theme="dark"] .shared-research-graph.sgr-v3840');
  for (const s of selectors) assert.ok(scoped(s), `unscoped selector: ${s}`);
  // descendant rules carry one class of specificity so product skins override them without !important
  assert.ok(selectors.filter((s) => s.startsWith(":where(.sgr-v3840) ")).length > 60);
  assert.match(css, /data-sgr-theme="dark"/);
  assert.match(css, /prefers-color-scheme:\s*dark/);
  for (let i = 0; i < H.PALETTE_SIZE; i++) assert.match(css, new RegExp(`--sgr-cat-${i}:`));
});

test("embedding: per-instance arrow markers, configurable labels, selection hooks and product inspectors", () => {
  const src = readFileSync(new URL("sc-shared-research-graph-runtime-v3840.js", ASSETS), "utf8");
  assert.doesNotMatch(src, /id="sgr-arrow"/); // a fixed id breaks arrows when several graphs share a page
  assert.match(src, /'-arrow\)'/);
  // the v3.82.1 class stays on the container by default so existing product skins (Workspace shell, terrain) still apply
  assert.ok(src.includes("opts.legacyClass===false?'':' sgr-v3821'"));
  for (const key of ["opts.labels", "opts.onSelect", "opts.onEdgeSelect", "opts.inspector===false", "sc:research-object-selected", "opts.title"]) {
    assert.ok(src.includes(key), key);
  }
  assert.doesNotMatch(src, /workspace-api|sustainablecatalyst\.com|fetch\(/); // no product endpoints or network access
});
