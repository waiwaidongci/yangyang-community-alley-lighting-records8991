"""Alias module for the revision proof handover feature."""
from .proof_handover import (  # noqa: F401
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
from .proof_matching import (  # noqa: F401
    align_pair,
    body_diff,
    build_view_plan,
    optimize,
    parse_batch,
    parse_correction,
)
