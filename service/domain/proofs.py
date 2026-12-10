"""Convenience import surface for the revision proof-handover feature."""
from .proof_matching import (
    MAX_PROOFS,
    POLICIES,
    ProofInputError,
    align_pair,
    body_diff,
    build_view_plan,
    optimize,
    parse_batch,
    parse_correction,
    resolve_correction_targets,
    void_map,
)
from .proof_handover import (
    assemble_view,
    configure,
    correction_sheet,
    get_batch,
    get_handover,
    issue_batch,
    list_batches,
    list_handovers,
    open_handover,
    record_correction,
    replan,
)

__all__ = [
    "MAX_PROOFS", "POLICIES", "ProofInputError", "align_pair", "body_diff",
    "build_view_plan", "optimize", "parse_batch", "parse_correction",
    "resolve_correction_targets", "void_map",
    "assemble_view", "configure", "correction_sheet", "get_batch",
    "get_handover", "issue_batch", "list_batches", "list_handovers",
    "open_handover", "record_correction", "replan",
]
