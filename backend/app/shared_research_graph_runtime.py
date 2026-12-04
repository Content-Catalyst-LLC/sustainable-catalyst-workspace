"""Workspace binding of the shared research graph contract (see ``shared_research_graph_contract``).

Everything in the contract module is re-exported here unchanged for existing imports; this module adds only the
Workspace project graph, which needs the Workspace database.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from .personal_research_graph_workspace import build_graph as build_personal_graph
from .shared_research_graph_contract import *  # noqa: F401,F403  (public contract API, unchanged)
from .shared_research_graph_contract import (  # noqa: F401  (explicit names used by importers and tests)
    CONTRACT_REVISION, GRAPH_SCHEMA, LENSES, NODE_KIND_GROUPS, OPTIONAL_EDGE_FIELDS, OPTIONAL_GRAPH_FIELDS,
    OPTIONAL_NODE_FIELDS, PROFILE_SCHEMA, VERSION, _normalize_edge, _normalize_node, demo_graph, normalize_graph,
    profile,
)


def project_graph(db: Session, user_key: str, project_id: str, lens: str | None = None) -> dict[str, Any]:
    return normalize_graph(build_personal_graph(db, user_key, project_id, lens), product="workspace")

