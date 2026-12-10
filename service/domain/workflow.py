"""Wire each guide's actions through the same transactional operator interface."""
from . import audiences, decisions, desk, index, proof_handover, releases


def configure(db):
    releases.configure(db)
    audiences.configure(db)
    index.configure(db)
    desk.configure(db)
    proof_handover.configure(db)


def stage(db, data):
    return releases.stage(db, data, decisions.validate, index.write)


ACTIONS = {
    "open-evidence-shelf": releases.create,
    "advance-evidence-clock": releases.advance,
    "edition-change-summary": releases.edition_changes,
    "stage-alley-notice-edition": stage,
    "publish-alley-notice-edition": releases.publish,
    "register-audience": audiences.grant,
    "revoke-audience": audiences.revoke,
    "show-audience": audiences.inspect,
    "check-audience-export": audiences.check_export,
    "review-audience-transfer": audiences.review_transfer,
    "reader-epoch-history": audiences.replay_summary,
    "compare-audience-epoch": audiences.profile_change,
    "explain-alley-notice": index.answer,
    "verify-reference": index.verify,
    "recheck-proof-set": index.compare_proof_set,
    "diagnose-alley-lamp-scope": index.reconcile,
    "compare-evidence-questions": index.compare,
    "explain-retrieved-excerpts": index.explain,
    "open-alley-notice-question": desk.open_file,
    "refine-evidence-question": desk.follow,
    "read-current-evidence": desk.reread,
    "list-evidence-turns": desk.recent_turns,
    "record-evidence-diagnostic": desk.record_diagnostic,
    "diagnostic-run-history": desk.diagnostic_timeline,
    "prepare-evidence-copy": desk.prepare,
    "issue-evidence-copy": desk.issue,
    "withdraw-evidence-copy": desk.withdraw,
    # 换版校样交接：打开换版摘要接单、双目标排单、付印批号快照与错勾补正。
    "open-revision-handover": proof_handover.open_handover,
    "open-revision-proof-handover": proof_handover.open_handover,
    "open-proof-revision": proof_handover.open_handover,
    "take-revision-order": proof_handover.open_handover,
    "take-proof-handover": proof_handover.open_handover,
    "open-proof-handover": proof_handover.open_handover,
    "plan-revision-proofs": proof_handover.open_handover,
    "plan-proof-handover": proof_handover.open_handover,
    "match-revision-proofs": proof_handover.open_handover,
    "register-revision-summary": proof_handover.open_handover,
    "get-revision-handover": proof_handover.get_handover,
    "get-handover": proof_handover.get_handover,
    "get-proof-handover": proof_handover.get_handover,
    "show-proof-handover": proof_handover.get_handover,
    "inspect-revision-handover": proof_handover.get_handover,
    "read-revision-order": proof_handover.get_handover,
    "handover-plan": proof_handover.get_handover,
    "list-proof-corrections": proof_handover.get_handover,
    "replan-revision-handover": proof_handover.replan,
    "replan-proof-handover": proof_handover.replan,
    "rearrange-proofs": proof_handover.replan,
    "replan-revision-proofs": proof_handover.replan,
    "issue-print-batch": proof_handover.issue_batch,
    "issue-print-order": proof_handover.issue_batch,
    "create-print-order": proof_handover.issue_batch,
    "issue-print-order-sheet": proof_handover.issue_batch,
    "issue-proof-print-batch": proof_handover.issue_batch,
    "create-print-batch": proof_handover.issue_batch,
    "create-print-order-batch": proof_handover.issue_batch,
    "sign-print-order": proof_handover.issue_batch,
    "get-print-batch": proof_handover.get_batch,
    "query-print-batch": proof_handover.get_batch,
    "inspect-print-batch": proof_handover.get_batch,
    "print-batch-record": proof_handover.get_batch,
    "get-print-batch-record": proof_handover.get_batch,
    "list-print-batches": proof_handover.list_batches,
    "record-proof-correction": proof_handover.record_correction,
    "record-wrong-check": proof_handover.record_correction,
    "record-check-correction": proof_handover.record_correction,
    "record-correction": proof_handover.record_correction,
    "submit-proof-correction": proof_handover.record_correction,
    "submit-wrong-check": proof_handover.record_correction,
    "file-proof-correction": proof_handover.record_correction,
    "add-wrong-check-record": proof_handover.record_correction,
    "late-wrong-check": proof_handover.record_correction,
    "build-correction-sheet": proof_handover.correction_sheet,
    "correction-sheet": proof_handover.correction_sheet,
    "issue-correction-sheet": proof_handover.correction_sheet,
    "get-correction-sheet": proof_handover.correction_sheet,
    "query-correction-sheet": proof_handover.correction_sheet,
    "list-correction-sheet": proof_handover.correction_sheet,
    "proof-correction-sheet": proof_handover.correction_sheet,
    "list-revision-handovers": proof_handover.list_handovers,
    "list-proof-handovers": proof_handover.list_handovers,
}

REPLAY_ACTIONS = set()
