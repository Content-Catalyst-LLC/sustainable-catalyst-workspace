# Shared research graph runtime (authoritative network renderer, SC-019)

One maintained network renderer for every Sustainable Catalyst product. Each product keeps its own experience, data
authority and specialist logic, and draws networks with this runtime instead of its own. It is a renderer, not a
framework: a dependency-free browser script, a standalone stylesheet, and one data contract.

| Part | Path (Workspace repository) |
|---|---|
| Runtime (browser IIFE, `globalThis.SCSharedResearchGraphRuntime`) | `packages/sc-shared-research-graph/dist/sc-shared-research-graph-runtime.js` (Workspace release copy: `standalone/assets/sc-shared-research-graph-runtime-v3840.js`, byte-identical) |
| Stylesheet (scoped, light/dark/system themes) | `dist/sc-shared-research-graph-runtime.css` (release copy `standalone/assets/…-v3840.css`) |
| Contract, Python (standard library only) | `backend/app/shared_research_graph_contract.py` (`normalize_graph`, `profile`, constants) |
| Contract, language-neutral | `schemas/sc-shared-research-graph-1.1.schema.json` |
| Copy tool for other applications | `tools/vendor_runtime.py` (`vendor`, `verify`; writes `SHARED_GRAPH_RUNTIME_LOCK.json`) |

Status: **draft** (Workspace #95). Workspace still loads v3.82.1. Nothing here is deployed or activated.

## Data contract
`sc-shared-research-graph/1.0` with optional revision 1.1 fields. A 1.0 graph is valid unchanged.
- Nodes: `id`, `kind`, `label`, `summary`; optional `community`, `secondaryCommunities`, `membershipStability`,
  `primaryShare` and `uncertain`.
- Edges: `source`, `target`, `relation` and `explicit` (`false` means inferred and is drawn dashed); optional
  `directed`, `weight`, `weightBasis`, `evidenceStrength`, `share` and `uncertain`.
- Graph: optional `communities`, `semantics` (`uncertainBelow`, …), `analysis`, `limitations` and `guardrails`.

Producers supply every scientific value: the runtime never computes communities, weights, confidence or stability.
Each product maps its own data with a small adapter in its own repository, for example sc-library-analysis
`community_graph`, the Library knowledge graph adapter, the Research Hub console adapter and the Lab Graph Studio
adapter.

## Embedding
```html
<link rel="stylesheet" href="…/sc-shared-research-graph-runtime.css">
<script src="…/sc-shared-research-graph-runtime.js"></script>
<script>
  SCSharedResearchGraphRuntime.create().render(element, graph, {
    theme: 'light' | 'dark' /* or omit: an ancestor's data-sgr-theme, else the system scheme */,
    colorBy: 'auto' | 'community' | 'group',
    title, subtitle, labels: {kicker, footLeft, footRight},
    inspector: false,            // the product keeps its own inspector
    onSelect(node, graph) {},    // also dispatched as the 'sc:research-object-selected' DOM event
    onEdgeSelect(edge, graph) {},
    onLens(lens) {}
  });
</script>
```
- Several graphs can share a page: arrow markers are per instance.
- Descendant styles use `:where(.sgr-v3840)` (one class of specificity), so a product skin such as Workspace's
  terrain `.skt-v3822` restyles the runtime without `!important`.
- The runtime makes no network requests and knows no product endpoints.

## Reuse outside Workspace
```
python packages/sc-shared-research-graph/tools/vendor_runtime.py vendor <consumer>/vendor/sc-shared-research-graph --commit <workspace commit>
python packages/sc-shared-research-graph/tools/vendor_runtime.py verify <consumer>/vendor/sc-shared-research-graph
```
Consumers test their copies against the lock, and never edit them; changes are made here and re-vendored. This is the
same pattern as the Graph Studio figure renderer lock. Long term (SC-019), the contract is to be governed by Platform
Core. No Core change or release is part of this draft.

## Compatibility
- **Workspace consumers.** The terrain (`sc-shared-research-terrain-v3823.js`), the research-graph factory and the
  public surface wrap or call the runtime through `create().render()` and its DOM classes. v3.84.0 keeps those classes
  and that API.
- **Legacy class.** The container keeps the v3.82.1 class `sgr-v3821` by default, so existing product skins keep
  applying. Pass `legacyClass:false` to drop it. The container's own appearance has zero specificity
  (`:where(...)`).
- **Adopting it in Workspace** (a release step, not done here) needs three changes:
  1. load `…-v3840.js` as `shared.research-graph-runtime-base`;
  2. add the v3840 stylesheet after the shell stylesheet;
  3. set `data-sgr-theme="dark"` on the Workspace app root.

  Step 3 is required: without it, the stylesheet's light theme shows inside the dark Workspace shell. With all three
  steps, the local regression check found:
  - the 4D terrain and the public surface are identical to v3.82.1;
  - the 2D research map is the same apart from a near-black stage fill;
  - community graphs show only the intended additions.
