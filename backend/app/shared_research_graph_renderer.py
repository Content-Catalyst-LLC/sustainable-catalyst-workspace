from __future__ import annotations

RENDERER_VERSION = "3.82.1"

def renderer_profile() -> dict:
    return {
        "schema": "sc-shared-research-graph-renderer-profile/1.0",
        "version": RENDERER_VERSION,
        "renderer": "shared-research-graph-visual-interaction-engine",
        "layouts": ["force", "cluster", "timeline", "provenance"],
        "forceDirected": True,
        "semanticClustering": True,
        "dragAndPin": True,
        "pan": True,
        "wheelZoom": True,
        "minimap": True,
        "curvedDirectedEdges": True,
        "edgeLabelsOnDemand": True,
        "degreeScaledNodes": True,
        "collisionAvoidance": True,
        "dynamicLabels": True,
        "hoverNeighborhoodHighlighting": True,
        "clickToFocus": True,
        "directRelationshipTrace": True,
        "connectedSubgraphFocus": True,
        "clusterCollapse": True,
        "fullscreen": True,
        "searchToNode": True,
        "lensTransitions": True,
        "timelineLayout": True,
        "provenanceLayout": True,
        "geographicLayoutHook": True,
        "inspectorSynchronization": True,
        "dataAuthoritySeparatedFromRenderer": True,
        "databaseMigrationRequired": False,
        "automaticTruthDetermination": False,
        "automaticEvidenceRanking": False,
    }


COMMUNITY_RENDERER_VERSION = "3.84.0"
COMMUNITY_RENDERER_ASSET = "sc-shared-research-graph-runtime-v3840.js"
COMMUNITY_RENDERER_STYLESHEET = "sc-shared-research-graph-runtime-v3840.css"


def community_renderer_profile() -> dict:
    """The v3.84.0 runtime: a backward-compatible superset of v3.82.1 (SC-019, gaps G1-G6). Not yet in any asset
    manifest; v3.82.1 remains the runtime Workspace loads until a release adopts this one."""
    return {
        **renderer_profile(),
        "version": COMMUNITY_RENDERER_VERSION,
        "asset": COMMUNITY_RENDERER_ASSET,
        "stylesheet": COMMUNITY_RENDERER_STYLESHEET,
        "contractRevision": "1.1",
        "backwardCompatibleWith": ["3.82.1"],
        "communityColouring": True,
        "communityClusterLayout": True,
        "weightedEdges": True,
        "inferredEdgesDistinguished": True,
        "membershipUncertainty": True,
        "secondaryMemberships": True,
        "evidenceThresholdFilter": True,
        "standaloneThemeableStyles": True,
        "themes": ["light", "dark", "auto"],
        "derivesScientificValues": False,
        "automaticTruthDetermination": False,
        "automaticEvidenceRanking": False,
    }
