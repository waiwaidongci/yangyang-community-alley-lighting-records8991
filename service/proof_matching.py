"""Top-level re-export of the pure proof matching planner."""
from .domain.proof_matching import (  # noqa: F401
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
