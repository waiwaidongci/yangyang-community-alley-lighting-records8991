"""Top-level re-export of the revision proof-handover service module."""
from .domain.proof_handover import (  # noqa: F401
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
from .domain.proof_matching import (  # noqa: F401
    align_pair,
    body_diff,
    optimize,
    parse_batch,
    parse_correction,
)
