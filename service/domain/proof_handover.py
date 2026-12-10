"""Revision proof-tag handover: intake, optimized sheets, print batches, corrections.

A handover is opened from the street's renumbering summary.  The planner in
:mod:`service.domain.proof_matching` decides the one-to-one old-tag -> new-proof
arrangement and the sentence-level carry/recheck decisions.  This module keeps
the operational state in SQLite:

* one immutable intake document per handover id (reopening identical content
  is idempotent, mutated content conflicts);
* append-only plan versions so a successor can inspect every rearrangement;
* print batches with an immutable snapshot of the tag leaves and original
  sentences that physically went to the print shop under a batch number;
* late wrong-check records and the correction sheets derived from the exact
  printed links that relied on the voided ticks.

Every action runs inside the application's ``BEGIN IMMEDIATE`` transaction, so
concurrent window issuance and proofreader correction cannot double-consume a
single tag leaf.
"""
import json
import secrets
from datetime import datetime, timezone

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import proof_matching as pm


def configure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS proof_handovers (
        id TEXT PRIMARY KEY,
        actor TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL DEFAULT '',
        policy TEXT NOT NULL DEFAULT 'reread-first',
        status TEXT NOT NULL CHECK(status IN ('open','partial','complete')),
        intake_digest TEXT NOT NULL,
        intake TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS proof_plan_versions (
        handover TEXT NOT NULL REFERENCES proof_handovers(id),
        version INTEGER NOT NULL,
        scope TEXT NOT NULL,
        policy TEXT NOT NULL,
        plan TEXT NOT NULL,
        reason TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(handover, version)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS proof_corrections (
        id TEXT NOT NULL,
        handover TEXT NOT NULL REFERENCES proof_handovers(id),
        actor TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        entries TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(handover, id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS print_batches (
        batch_no TEXT PRIMARY KEY,
        handover TEXT NOT NULL REFERENCES proof_handovers(id),
        actor TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'issued' CHECK(status IN ('issued','printed','closed')),
        item_count INTEGER NOT NULL,
        snapshot TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS print_batch_items (
        batch_no TEXT NOT NULL REFERENCES print_batches(batch_no),
        handover TEXT NOT NULL REFERENCES proof_handovers(id),
        seq INTEGER NOT NULL,
        old_proof TEXT NOT NULL,
        new_proof TEXT NOT NULL,
        urgent INTEGER NOT NULL,
        whole_sheet INTEGER NOT NULL,
        carried INTEGER NOT NULL,
        reread INTEGER NOT NULL,
        PRIMARY KEY(batch_no, old_proof),
        UNIQUE(handover, old_proof),
        UNIQUE(handover, new_proof)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS print_batch_links (
        batch_no TEXT NOT NULL REFERENCES print_batches(batch_no),
        handover TEXT NOT NULL REFERENCES proof_handovers(id),
        link_order INTEGER NOT NULL,
        old_proof TEXT NOT NULL,
        old_sid TEXT NOT NULL,
        new_proof TEXT NOT NULL,
        new_sid TEXT NOT NULL,
        old_text TEXT NOT NULL,
        new_text TEXT NOT NULL,
        PRIMARY KEY(batch_no, old_proof, old_sid)
    )""")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _field(data, names, what):
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    for name in names:
        if name in data and data[name] is not None:
            return data[name]
    raise ServiceError(422, "missing_field", f"Missing {what}; accepted fields: {', '.join(names)}")


def _handover_id(data):
    return pm.clean_id(_field(data, ("handover", "handover_id", "order_id", "id"), "handover id"),
                       "handover id")


def _load_handover(db, handover_id):
    row = db.execute("SELECT * FROM proof_handovers WHERE id=?", (handover_id,)).fetchone()
    if row is None:
        raise ServiceError(404, "handover_unknown", f"Revision handover {handover_id} is unavailable")
    return dict(row)


def _corrections(db, handover_id):
    rows = db.execute(
        "SELECT id, actor, note, entries, created_at FROM proof_corrections "
        "WHERE handover=? ORDER BY rowid", (handover_id,)).fetchall()
    return [{"correction_id": row["id"], "actor": row["actor"], "note": row["note"],
             "entries": json.loads(row["entries"]), "created_at": row["created_at"]}
            for row in rows]


def _issued_batches(db, handover_id):
    """Return batch snapshots plus the consumed old/new proof id sets."""
    rows = db.execute(
        "SELECT batch_no, handover, actor, status, item_count, snapshot, created_at "
        "FROM print_batches WHERE handover=? ORDER BY rowid", (handover_id,)).fetchall()
    batches = []
    consumed_old, consumed_new = set(), set()
    for row in rows:
        snapshot = json.loads(row["snapshot"])
        items = snapshot["items"]
        for item in items:
            consumed_old.add(item["old_proof"])
            consumed_new.add(item["new_proof"])
        batches.append({
            "batch_no": row["batch_no"], "actor": row["actor"], "status": row["status"],
            "created_at": row["created_at"], "item_count": row["item_count"],
            "items": items,
        })
    return batches, consumed_old, consumed_new


def _latest_version(db, handover_id):
    row = db.execute(
        "SELECT version, reason, created_at FROM proof_plan_versions "
        "WHERE handover=? ORDER BY version DESC LIMIT 1", (handover_id,)).fetchone()
    return dict(row) if row else {"version": 0, "reason": None, "created_at": None}


def _append_version(db, handover_id, plan_doc, reason):
    version = db.execute(
        "SELECT COALESCE(MAX(version), 0) + 1 FROM proof_plan_versions WHERE handover=?",
        (handover_id,)).fetchone()[0]
    scope = ("residual"
             if plan_doc["scope"].get("free", plan_doc["scope"].get("old_total"))
                < plan_doc["scope"].get("old_total", 1)
             else "full")
    db.execute(
        "INSERT INTO proof_plan_versions(handover, version, scope, policy, plan, reason) "
        "VALUES(?,?,?,?,?,?)",
        (handover_id, version, scope, plan_doc["policy"], encode(plan_doc), reason))
    return version


def _current_plan(db, row, corrections=None):
    batch = json.loads(row["intake"])
    if corrections is None:
        corrections = _corrections(db, row["id"])
    pm.resolve_correction_targets(batch, corrections)
    _, consumed_old, consumed_new = _issued_batches(db, row["id"])
    return pm.build_view_plan(batch, corrections, consumed_old, consumed_new, policy=row["policy"])


def _proof_overview(proof):
    return {
        "proof_id": proof["proof_id"],
        "urgent": bool(proof.get("urgent")),
        "sentence_count": len(proof["sentences"]),
        "tick_count": len(proof.get("ticks", [])),
        "ticks": list(proof.get("ticks", [])),
        "sentences": [{"sid": s["sid"], "pos": s["pos"] + 1, "text": s["text"]}
                      for s in proof["sentences"]],
    }


def assemble_view(db, row, plan=None):
    batch = json.loads(row["intake"])
    corrections = _corrections(db, row["id"])
    pm.resolve_correction_targets(batch, corrections)
    issued, consumed_old, consumed_new = _issued_batches(db, row["id"])
    if plan is None:
        plan = pm.build_view_plan(batch, corrections, consumed_old, consumed_new,
                                  policy=row["policy"])
    version = _latest_version(db, row["id"])
    diff = pm.body_diff(batch["old"], batch["new"])
    reported = batch.get("summary", {})
    summary_view = {
        "reported_added": reported.get("reported_added", len(batch["new"])),
        "reported_removed": reported.get("reported_removed", len(batch["old"])),
        "basis": reported.get("basis", "proof-number"),
        "body_added": diff["added_count"],
        "body_removed": diff["removed_count"],
        "renumber_only": diff["identical_body"],
    }
    locked_pairs = [
        {"batch_no": batch_view["batch_no"],
         "old_proof": item["old_proof"], "new_proof": item["new_proof"]}
        for batch_view in issued for item in batch_view["items"]
    ]
    return {
        "handover": row["id"],
        "title": row["title"],
        "actor": row["actor"],
        "status": row["status"],
        "policy": row["policy"],
        "version": version["version"],
        "latest_plan_reason": version["reason"],
        "plan_created_at": version["created_at"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "summary": summary_view,
        "body_diff": diff,
        "proofs": {"old": [_proof_overview(p) for p in batch["old"]],
                   "new": [_proof_overview(p) for p in batch["new"]]},
        "corrections": corrections,
        "issued_batches": issued,
        "locked_pairs": locked_pairs,
        "plan": plan,
        "notice": plan["notice"],
    }


# ---------------------------------------------------------------------------
# Actions: open / read / replan
# ---------------------------------------------------------------------------

def open_handover(db, data):
    """Typesetter opens the renumber summary and takes the handover order."""
    batch = pm.parse_batch(data)
    content = {key: batch[key] for key in
               ("handover", "title", "actor", "summary", "old", "new")}
    digest = payload_hash(content)
    existing = db.execute("SELECT * FROM proof_handovers WHERE id=?",
                          (batch["handover"],)).fetchone()
    if existing is not None:
        row = dict(existing)
        if row["intake_digest"] != digest:
            raise ServiceError(409, "handover_conflict",
                               "Handover id is already used by a different revision summary")
        policy_changed = row["policy"] != batch["policy"]
        if policy_changed:
            db.execute("UPDATE proof_handovers SET policy=?, updated_at=CURRENT_TIMESTAMP "
                        "WHERE id=?", (batch["policy"], row["id"]))
            row["policy"] = batch["policy"]
            plan = _current_plan(db, row)
            _append_version(db, row["id"], plan, "policy")
        else:
            plan = None
        view = assemble_view(db, _load_handover(db, row["id"]), plan=plan)
        view["reopened"] = True
        return view
    db.execute(
        "INSERT INTO proof_handovers(id, actor, title, policy, status, intake_digest, intake) "
        "VALUES(?,?,?,?, 'open', ?, ?)",
        (batch["handover"], batch["actor"], batch["title"], batch["policy"],
         digest, encode(content)))
    row = _load_handover(db, batch["handover"])
    plan = pm.build_view_plan(content, policy=batch["policy"])
    _append_version(db, batch["handover"], plan, "opened")
    view = assemble_view(db, row, plan=plan)
    view["reopened"] = False
    return view


def get_handover(db, data):
    handover_id = _handover_id(data)
    return assemble_view(db, _load_handover(db, handover_id))


def replan(db, data):
    """Rearrange the not-yet-printed proofs with the remaining valid ticks."""
    handover_id = _handover_id(data)
    row = _load_handover(db, handover_id)
    policy = data.get("policy") or row["policy"]
    if policy not in pm.POLICIES:
        raise ValueError(f"policy must be one of {pm.POLICIES}")
    if policy != row["policy"]:
        db.execute("UPDATE proof_handovers SET policy=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                   (policy, handover_id))
        row = _load_handover(db, handover_id)
    plan = _current_plan(db, row)
    version = _append_version(db, handover_id, plan, "replan")
    return {"handover": handover_id, "version": version, "reason": "replan",
            "policy": policy, "plan": plan,
            "reread_min": plan["reread_min"], "urgent_max": plan["urgent_max"],
            "joint_optimum": plan["joint_optimum"], "notice": plan["notice"]}


def list_handovers(db, data):
    limit = data.get("limit", 25)
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")
    rows = db.execute("""
        SELECT h.id, h.title, h.actor, h.status, h.policy, h.created_at, h.updated_at,
               (SELECT MAX(version) FROM proof_plan_versions v WHERE v.handover=h.id) AS version,
               (SELECT COUNT(*) FROM print_batches b WHERE b.handover=h.id) AS batch_count,
               (SELECT COUNT(*) FROM proof_corrections c WHERE c.handover=h.id) AS correction_count,
               (SELECT COUNT(DISTINCT old_proof) FROM print_batch_items i WHERE i.handover=h.id)
                   AS printed_proof_count
        FROM proof_handovers h ORDER BY h.rowid DESC LIMIT ?""", (limit,)).fetchall()
    return {"handovers": [dict(row) for row in rows]}


# ---------------------------------------------------------------------------
# Actions: print batches (window issues the paper sheet; factory queries it)
# ---------------------------------------------------------------------------

def _select_pairs(data, sheet):
    pairs = sheet["pairs"]
    raw_selection = data.get("pairs", data.get("selection", data.get("items")))
    if data.get("urgent_only"):
        selected = [pair for pair in pairs if pair["urgent"] and pair["whole_sheet"]]
        return selected, [pair["new_proof"] for pair in pairs
                          if pair["urgent"] and not pair["whole_sheet"]]
    if raw_selection is None:
        return list(pairs), []
    if not isinstance(raw_selection, list) or not raw_selection:
        raise ValueError("pairs must be a nonempty array of new-proof ids or {old,new} objects")
    by_new = {pair["new_proof"]: pair for pair in pairs}
    by_old = {pair["old_proof"]: pair for pair in pairs}
    selected, seen = [], set()
    for target in raw_selection:
        if isinstance(target, str) or isinstance(target, int):
            new_id = pm.clean_id(target, "selected new proof")
            pair = by_new.get(new_id)
            if pair is None:
                raise ServiceError(422, "pair_not_in_sheet",
                                   f"new proof {new_id} is not on the current handover sheet arrangement")
        elif isinstance(target, dict):
            new_id = target.get("new_proof", target.get("new", target.get("new_proof_id")))
            old_id = target.get("old_proof", target.get("old", target.get("old_proof_id")))
            if new_id is not None:
                new_id = pm.clean_id(new_id, "selected new proof")
                pair = by_new.get(new_id)
                if pair is None:
                    raise ServiceError(422, "pair_not_in_sheet",
                                       f"new proof {new_id} is not on the current handover sheet arrangement")
                if old_id is not None and pm.clean_id(old_id, "selected old proof") != pair["old_proof"]:
                    raise ServiceError(422, "pair_mismatch",
                                       f"old/new pair for {new_id} does not match the handover sheet")
            elif old_id is not None:
                old_id = pm.clean_id(old_id, "selected old proof")
                pair = by_old.get(old_id)
                if pair is None:
                    raise ServiceError(422, "pair_not_in_sheet",
                                       f"old tag {old_id} is not on the current handover sheet arrangement")
            else:
                raise ValueError("each selected pair needs new_proof or old_proof")
        else:
            raise ValueError("pair selection entries must be strings or objects")
        key = (pair["old_proof"], pair["new_proof"])
        if key not in seen:
            seen.add(key)
            selected.append(pair)
    return selected, []


def _new_batch_no():
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    return f"PB-{stamp}-{secrets.token_hex(3)}"


def _batch_public(row, snapshot, replayed=False, later_corrections=None):
    result = {
        "batch_no": row["batch_no"],
        "handover": row["handover"],
        "actor": row["actor"],
        "status": row["status"],
        "created_at": row["created_at"],
        "item_count": row["item_count"],
        "items": snapshot["items"],
        "snapshot": snapshot,
        "replayed": replayed,
    }
    if later_corrections is not None:
        result["later_corrections"] = later_corrections
    return result


def issue_batch(db, data):
    """Window signs the paper print order; each selected tag leaf travels once."""
    handover_id = _handover_id(data)
    row = _load_handover(db, handover_id)
    batch = json.loads(row["intake"])
    policy = data.get("policy") or row["policy"]
    if policy not in pm.POLICIES:
        raise ValueError(f"policy must be one of {pm.POLICIES}")
    actor = data.get("actor") or data.get("window_actor") or ""
    if not isinstance(actor, str):
        raise ValueError("actor must be a string")
    actor = actor.strip()
    batch_no = data.get("batch_no") or data.get("batch_number") or data.get("number") or _new_batch_no()
    batch_no = pm.clean_id(batch_no, "batch number")

    # A client-supplied batch number is the idempotency key for the paper
    # issuance: the stored snapshot is the immutable handover record.
    existing = db.execute("SELECT * FROM print_batches WHERE batch_no=?", (batch_no,)).fetchone()
    if existing is not None:
        existing_row = dict(existing)
        if existing_row["handover"] != handover_id:
            raise ServiceError(409, "batch_conflict",
                               f"Batch number {batch_no} belongs to another handover")
        old_snapshot = json.loads(existing_row["snapshot"])
        return _batch_public(existing_row, old_snapshot, replayed=True)

    corrections = _corrections(db, handover_id)
    pm.resolve_correction_targets(batch, corrections)
    plan = pm.build_view_plan(batch, corrections, *_issued_batches(db, handover_id)[1:],
                               policy=policy)
    sheet = plan["chosen"]
    selected, skipped_urgent = _select_pairs(data, sheet)
    if not selected:
        raise ServiceError(422, "empty_batch", "No proof pairs selected for the print batch")

    voids = pm.void_map(corrections)
    old_by_id = {proof["proof_id"]: proof for proof in batch["old"]}
    new_by_id = {proof["proof_id"]: proof for proof in batch["new"]}
    snapshot_items = []
    for pair in selected:
        old_proof = old_by_id[pair["old_proof"]]
        new_proof = new_by_id[pair["new_proof"]]
        tick_sids = set(old_proof.get("ticks", []))
        tag_checks = [
            {"sid": sentence["sid"], "pos": sentence["pos"] + 1, "text": sentence["text"],
             "ticked": True,
             "valid_at_issue": (old_proof["proof_id"], sentence["sid"]) not in voids}
            for sentence in old_proof["sentences"] if sentence["sid"] in tick_sids
        ]
        snapshot_items.append({
            "seq": pair["seq"],
            "old_proof": old_proof["proof_id"],
            "new_proof": new_proof["proof_id"],
            "urgent": pair["urgent"],
            "whole_sheet": pair["whole_sheet"],
            "carried": pair["carried"],
            "reread": pair["reread"],
            "sentence_total": pair["sentence_total"],
            "tag": {"old_proof": old_proof["proof_id"], "leaf_copies": 1, "checks": tag_checks},
            "old_sentences": [{"sid": s["sid"], "pos": s["pos"] + 1, "text": s["text"]}
                              for s in old_proof["sentences"]],
            "new_sentences": [{"sid": s["sid"], "pos": s["pos"] + 1, "text": s["text"]}
                              for s in new_proof["sentences"]],
            "links": pair["links"],
            "rechecks": pair["rechecks"],
        })
    snapshot = {"batch_no": batch_no, "handover": handover_id, "actor": actor,
                "policy": policy, "items": snapshot_items}
    db.execute(
        "INSERT INTO print_batches(batch_no, handover, actor, status, item_count, snapshot) "
        "VALUES(?,?,?, 'issued', ?, ?)",
        (batch_no, handover_id, actor, len(snapshot_items), encode(snapshot)))
    for item in snapshot_items:
        db.execute(
            "INSERT INTO print_batch_items(batch_no, handover, seq, old_proof, new_proof, "
            "urgent, whole_sheet, carried, reread) VALUES(?,?,?,?,?,?,?,?,?)",
            (batch_no, handover_id, item["seq"], item["old_proof"], item["new_proof"],
             1 if item["urgent"] else 0, 1 if item["whole_sheet"] else 0,
             item["carried"], item["reread"]))
        for order, link in enumerate(item["links"]):
            db.execute(
                "INSERT INTO print_batch_links(batch_no, handover, link_order, old_proof, "
                "old_sid, new_proof, new_sid, old_text, new_text) VALUES(?,?,?,?,?,?,?,?,?)",
                (batch_no, handover_id, order, link["old_proof"], link["old_sid"],
                 link["new_proof"], link["new_sid"], link["old_text"], link["new_text"]))

    printed_count = db.execute(
        "SELECT COUNT(DISTINCT old_proof) FROM print_batch_items WHERE handover=?",
        (handover_id,)).fetchone()[0]
    status = "complete" if printed_count >= len(batch["old"]) else "partial"
    db.execute("UPDATE proof_handovers SET status=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
               (status, handover_id))

    _, consumed_old, consumed_new = _issued_batches(db, handover_id)
    residual = pm.build_view_plan(batch, corrections, consumed_old, consumed_new,
                                  policy=row["policy"])
    version = _append_version(db, handover_id, residual, "batch-issued")

    result = {
        "batch_no": batch_no, "status": "issued", "handover": handover_id, "actor": actor,
        "item_count": len(snapshot_items),
        "items": [{"seq": item["seq"], "old_proof": item["old_proof"],
                   "new_proof": item["new_proof"], "urgent": item["urgent"],
                   "whole_sheet": item["whole_sheet"], "carried": item["carried"],
                   "reread": item["reread"]} for item in snapshot_items],
        "skipped_urgent_not_ready": skipped_urgent,
        "handover_status": status, "version": version, "plan": residual,
        "receipt": payload_hash({"batch_no": batch_no, "pairs": [
            (item["old_proof"], item["new_proof"]) for item in snapshot_items]}),
    }
    return result


def _later_corrections(db, handover_id, snapshot):
    used = {(item["old_proof"], link["old_sid"])
            for item in snapshot["items"] for link in item["links"]}
    hits = []
    for correction in _corrections(db, handover_id):
        targets = [entry for entry in correction["entries"]
                   if (entry["old_proof"], entry["old_sid"]) in used]
        if targets:
            hits.append({"correction_id": correction["correction_id"], "actor": correction["actor"],
                         "created_at": correction["created_at"], "targets": targets})
    return hits


def get_batch(db, data):
    batch_no = pm.clean_id(_field(data, ("batch_no", "batch_number", "batch", "number"),
                                  "batch number"), "batch number")
    row = db.execute("SELECT * FROM print_batches WHERE batch_no=?", (batch_no,)).fetchone()
    if row is None:
        raise ServiceError(404, "print_batch_unknown", f"Print batch {batch_no} is unavailable")
    row = dict(row)
    snapshot = json.loads(row["snapshot"])
    return _batch_public(row, snapshot, later_corrections=_later_corrections(db, row["handover"],
                                                                             snapshot))


def list_batches(db, data):
    handover_id = data.get("handover") or data.get("handover_id")
    if handover_id:
        handover_id = pm.clean_id(handover_id, "handover id")
        rows = db.execute("SELECT batch_no, handover, actor, status, item_count, created_at "
                          "FROM print_batches WHERE handover=? ORDER BY rowid",
                          (handover_id,)).fetchall()
    else:
        rows = db.execute("SELECT batch_no, handover, actor, status, item_count, created_at "
                          "FROM print_batches ORDER BY rowid LIMIT 100").fetchall()
    return {"batches": [dict(row) for row in rows]}


# ---------------------------------------------------------------------------
# Actions: late wrong-check records and correction sheets
# ---------------------------------------------------------------------------

def _sheet_lines(db, handover_id, entries):
    targets = {(entry["old_proof"], entry["old_sid"]) for entry in entries}
    rows = db.execute(
        """SELECT l.batch_no, l.link_order, l.old_proof, l.old_sid, l.new_proof, l.new_sid,
                  l.old_text, l.new_text, b.created_at AS issued_at, b.actor AS batch_actor
           FROM print_batch_links l JOIN print_batches b ON b.batch_no = l.batch_no
           WHERE l.handover=? ORDER BY b.rowid, l.link_order""", (handover_id,)).fetchall()
    lines = []
    for row in rows:
        if (row["old_proof"], row["old_sid"]) not in targets:
            continue
        lines.append({
            "line_no": len(lines) + 1,
            "batch_no": row["batch_no"],
            "issued_at": row["issued_at"],
            "batch_actor": row["batch_actor"],
            "old_proof": row["old_proof"],
            "old_sid": row["old_sid"],
            "old_sentence": row["old_text"],
            "new_proof": row["new_proof"],
            "new_sid": row["new_sid"],
            "printed_sentence": row["new_text"],
        })
    return lines


def record_correction(db, data):
    handover_id = _handover_id(data)
    row = _load_handover(db, handover_id)
    batch = json.loads(row["intake"])
    correction = pm.parse_correction(data, handover=handover_id)
    pm.resolve_correction_targets(batch, [correction])
    correction_id = correction["correction_id"]

    existing = db.execute(
        "SELECT id, actor, note, entries, created_at FROM proof_corrections "
        "WHERE handover=? AND id=?", (handover_id, correction_id)).fetchone()
    if existing is not None:
        old_entries = json.loads(existing["entries"])
        if (old_entries != correction["entries"] or existing["note"] != correction["note"]
                or existing["actor"] != correction["actor"]):
            raise ServiceError(409, "correction_conflict",
                               "Correction id was already recorded with different content")
        stored = {"correction_id": correction_id, "actor": existing["actor"],
                  "note": existing["note"], "entries": old_entries,
                  "created_at": existing["created_at"]}
        lines = _sheet_lines(db, handover_id, old_entries)
        plan = _current_plan(db, row)
        version = _latest_version(db, handover_id)["version"]
        return {"correction_id": correction_id, "status": "recorded", "replayed": True,
                "correction": stored, "printed_sheet": {"lines": lines, "line_count": len(lines)},
                "line_count": len(lines), "version": version, "plan": plan}

    db.execute("INSERT INTO proof_corrections(id, handover, actor, note, entries) "
               "VALUES(?,?,?,?,?)",
               (correction_id, handover_id, correction["actor"], correction["note"],
                encode(correction["entries"])))
    corrections = _corrections(db, handover_id)
    plan = _current_plan(db, row, corrections=corrections)
    version = _append_version(db, handover_id, plan, "correction")
    lines = _sheet_lines(db, handover_id, correction["entries"])
    sheet = {
        "handover": handover_id,
        "correction_id": correction_id,
        "lines": lines,
        "line_count": len(lines),
        "scope": "printed-only",
        "message": "补正单只列依靠该错勾实际付印的句处；未付印校样已用余下有效勾重新排。",
    }
    return {"correction_id": correction_id, "status": "recorded", "replayed": False,
            "correction": correction, "printed_sheet": sheet, "lines": lines,
            "line_count": len(lines), "version": version, "plan": plan,
            "notice": plan["notice"]}


def correction_sheet(db, data):
    handover_id = _handover_id(data)
    correction_id = pm.clean_id(_field(
        data, ("correction", "correction_id", "id", "record_id"), "correction id"),
        "correction id")
    row = db.execute("SELECT actor, note, entries FROM proof_corrections "
                     "WHERE handover=? AND id=?", (handover_id, correction_id)).fetchone()
    if row is None:
        raise ServiceError(404, "correction_unknown",
                           f"Correction {correction_id} is unavailable on {handover_id}")
    entries = json.loads(row["entries"])
    lines = _sheet_lines(db, handover_id, entries)
    return {
        "handover": handover_id,
        "correction_id": correction_id,
        "actor": row["actor"],
        "note": row["note"],
        "title": "错勾补正单",
        "lines": lines,
        "line_count": len(lines),
        "scope": "printed-only",
        "message": "补正单只列靠那个错勾印出去的那几处；未付印部分不在本单内。",
    }
