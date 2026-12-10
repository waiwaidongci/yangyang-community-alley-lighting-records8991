"""Pure planning core for revision-proof tag handover.

The street renumbers every proof sheet but leaves the body text untouched.
The naive revision summary therefore reports twelve withdrawals and twelve
additions keyed by proof number.  This module realigns the actual sentences
and decides how the single paper tag leaf of each old proof can travel with
exactly one new proof.

Physical and business rules encoded here
----------------------------------------
* The proof-level arrangement is a bijection between old tags and new proofs
  (one old leaf -> at most one new sheet; each new sheet receives at most one
  old tag).
* A tick on an old sentence occurrence offsets one new sentence occurrence
  only when the canonical text is identical.  Equal text printed in several
  places needs one distinct tick per occurrence (count based matching).
* A late wrong-check correction voids a specific ``(old_proof, old_sid)`` tick.
* ``R`` (reread) is the number of new sentence occurrences without a valid
  matching tick; ``U`` (urgent ready) is the number of urgent new proofs whose
  every sentence is covered (whole-sheet print).
* The subset DP keeps the exact ``(R, U)`` frontier for batches of at most
  :data:`MAX_PROOFS` (the operational batch is twelve).  No factorial search
  runs on the request path.
"""
from collections import defaultdict
import unicodedata

MAX_PROOFS = 24
POLICIES = ("reread-first", "urgent-first")


class ProofInputError(ValueError):
    """Raised when a proof handover document is structurally invalid."""


def clean_id(value, field="id"):
    """Canonicalize a business identifier (proof/sentence/correction)."""
    if isinstance(value, bool):
        raise ProofInputError(f"{field} must be a string identifier")
    if isinstance(value, int):
        value = str(value)
    if not isinstance(value, str):
        raise ProofInputError(f"{field} must be a string identifier")
    value = value.strip()
    if not value or len(value) > 80 or any(unicodedata.category(ch) in {"Cc", "Cs"} for ch in value):
        raise ProofInputError(f"{field} must be 1–80 characters without control characters")
    return value


def clean_text(value, field="sentence text", maximum=4000):
    if not isinstance(value, str):
        raise ProofInputError(f"{field} must be text")
    text = unicodedata.normalize("NFC", value).strip()
    if not text or len(text) > maximum or any(
        unicodedata.category(ch) in {"Cc", "Cs"} for ch in text
    ):
        raise ProofInputError(f"{field} is empty, too long, or contains control characters")
    return text


def _truthy(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "y", "urgent", "rush", "express"}
    return bool(value)


def _pick(mapping, aliases, default=None):
    for name in aliases:
        if name in mapping and mapping[name] is not None:
            return mapping[name]
    return default


def _parse_sentence(raw, position):
    checked = None
    if isinstance(raw, str):
        sid = f"s{position + 1}"
        text = clean_text(raw, f"sentence #{position + 1}")
    elif isinstance(raw, dict):
        sid_value = _pick(raw, ("sid", "id", "key", "code", "sentence_id", "line_id"),
                          default=f"s{position + 1}")
        sid = clean_id(sid_value, "sentence sid")
        text_value = _pick(raw, ("text", "content", "body", "sentence", "quote", "words"))
        if text_value is None:
            raise ProofInputError(f"sentence {sid} needs text")
        text = clean_text(text_value, f"sentence {sid}")
        if any(name in raw for name in ("checked", "tick", "ticked", "verified")):
            checked = _truthy(_pick(raw, ("checked", "tick", "ticked", "verified")))
    else:
        raise ProofInputError("each sentence must be a string or an object")
    return {"sid": sid, "pos": position, "text": text, "_checked": checked}


def _tick_entries(raw_proof, sentences):
    """Return the set of sentence sids carrying a tick on one old tag."""
    by_position = {sentence["pos"] + 1: sentence["sid"] for sentence in sentences}
    by_sid = {sentence["sid"]: sentence["sid"] for sentence in sentences}
    entries = []
    tag = raw_proof.get("tag", raw_proof.get("proof_tag", raw_proof.get("校签")))
    if isinstance(tag, dict):
        entries.extend(tag.get("checks", tag.get("ticks", tag.get("marks", []))) or [])
    elif isinstance(tag, list):
        entries.extend(tag)
    for name in ("ticks", "checks", "checked", "marks", "tick_marks", "checked_sentences",
                 "checkmarks"):
        value = raw_proof.get(name)
        if isinstance(value, list):
            entries.extend(value)
    # Boolean-aligned check lists are handled from the raw fields below; the
    # flattened ``entries`` list only carries sid/position/dict tick records.
    ticks = set()
    # Re-scan the raw lists directly so boolean-aligned arrays are handled once.
    for name in ("ticks", "checks", "checked", "marks", "tick_marks", "checked_sentences",
                 "checkmarks"):
        value = raw_proof.get(name)
        if isinstance(value, list) and value and all(isinstance(item, bool) for item in value):
            if len(value) != len(sentences):
                raise ProofInputError(f"proof {raw_proof.get('proof', '?')} boolean checks "
                                      "must align with sentences")
            ticks.update(sentence["sid"] for sentence, checked in zip(sentences, value) if checked)
    if isinstance(tag, dict):
        tag_checks = tag.get("checks", tag.get("ticks", tag.get("marks", []))) or []
        if isinstance(tag_checks, list) and tag_checks and all(
                isinstance(item, bool) for item in tag_checks):
            if len(tag_checks) != len(sentences):
                raise ProofInputError("tag boolean checks must align with sentences")
            ticks.update(sentence["sid"] for sentence, checked in zip(sentences, tag_checks)
                         if checked)
    for entry in entries:
        if isinstance(entry, bool):
            continue
        if isinstance(entry, int):
            sid = by_position.get(entry)
            if sid is None:
                raise ProofInputError(f"tick position {entry} is outside the proof sentences")
            ticks.add(sid)
            continue
        if isinstance(entry, dict):
            sid_value = entry.get("sid", entry.get("id", entry.get("sentence_id",
                                    entry.get("sentence", entry.get("line_id")))))
            if sid_value is not None:
                entry = sid_value
            elif "position" in entry:
                position = entry["position"]
                if type(position) is not int or position not in by_position:
                    raise ProofInputError("tick position must be a 1-based sentence position")
                ticks.add(by_position[position])
                continue
            elif "index" in entry:
                index = entry["index"]
                if type(index) is not int or not 0 <= index < len(sentences):
                    raise ProofInputError("tick index must be a 0-based sentence position")
                ticks.add(sentences[index]["sid"])
                continue
            else:
                raise ProofInputError("tick entry needs a sid or position")
        sid = clean_id(entry, "tick sid")
        if sid not in by_sid:
            raise ProofInputError(f"tick references unknown sentence {sid}")
        ticks.add(sid)
    return ticks


def _parse_proof(raw, old=False):
    if not isinstance(raw, dict):
        raise ProofInputError("each proof must be an object")
    pid = clean_id(_pick(raw, ("proof", "proof_id", "id", "code", "sheet", "proof_no")),
                   "proof id")
    raw_sentences = _pick(raw, ("sentences", "lines", "texts", "items", "clauses"))
    if not isinstance(raw_sentences, list) or not raw_sentences:
        raise ProofInputError(f"proof {pid} needs a nonempty sentences list")
    if len(raw_sentences) > MAX_PROOFS * 40:
        raise ProofInputError(f"proof {pid} has too many sentences")
    sentences = []
    seen = set()
    for position, raw_sentence in enumerate(raw_sentences):
        sentence = _parse_sentence(raw_sentence, position)
        sentence_checked = sentence.pop("_checked", None)
        if sentence["sid"] in seen:
            raise ProofInputError(f"proof {pid} repeats sentence sid {sentence['sid']}")
        seen.add(sentence["sid"])
        if old and sentence_checked:
            # Sentence-level tick flags are collected together with tag lists.
            raw_proof.setdefault("_sentence_ticks", []).append(sentence["sid"])
        sentences.append(sentence)
    proof = {
        "proof_id": pid,
        "urgent": _truthy(_pick(raw, ("urgent", "rush", "express", "priority", "is_urgent",
                                      "last_bus"))),
        "sentences": sentences,
    }
    if old:
        ticks = _tick_entries(raw, sentences)
        ticks.update(raw.get("_sentence_ticks", []))
        proof["ticks"] = sorted(ticks)
    return proof


def parse_batch(raw):
    """Validate and canonicalize the revision summary + proof/tag document."""
    if not isinstance(raw, dict):
        raise ProofInputError("handover document must be a JSON object")
    handover = clean_id(_pick(raw, ("handover", "handover_id", "batch", "revision", "order_id",
                                    "id")), "handover id")
    old_raw = _pick(raw, ("old_proofs", "old", "removed_proofs", "withdrawn_proofs"))
    new_raw = _pick(raw, ("new_proofs", "new", "added_proofs", "issued_proofs"))
    if not isinstance(old_raw, list) or not isinstance(new_raw, list):
        raise ProofInputError("document needs old_proofs and new_proofs arrays")
    if not 1 <= len(old_raw) <= MAX_PROOFS or not 1 <= len(new_raw) <= MAX_PROOFS:
        raise ProofInputError(f"expected 1–{MAX_PROOFS} proofs on each side")
    if len(old_raw) != len(new_raw):
        raise ProofInputError("old and new proof counts must match for a one-to-one handover")
    old_proofs = [_parse_proof(item, old=True) for item in old_raw]
    new_proofs = [_parse_proof(item) for item in new_raw]
    old_ids = [p["proof_id"] for p in old_proofs]
    new_ids = [p["proof_id"] for p in new_proofs]
    if len(set(old_ids)) != len(old_ids) or len(set(new_ids)) != len(new_ids):
        raise ProofInputError("proof ids must be unique within each side")
    if set(old_ids) & set(new_ids):
        # Renumbered sheets normally carry disjoint ids; sharing an id would make
        # the physical leaf identity ambiguous in stored links.
        raise ProofInputError("old and new proof ids must be disjoint for one revision")
    summary_raw = _pick(raw, ("summary", "change_summary", "revision_summary"))
    summary = {}
    if isinstance(summary_raw, dict):
        added = _pick(summary_raw, ("reported_added", "added", "additions", "added_count",
                                    "new_count"))
        removed = _pick(summary_raw, ("reported_removed", "removed", "removals", "removed_count",
                                      "withdrawn_count"))
        if isinstance(added, int) and not isinstance(added, bool):
            summary["reported_added"] = added
        if isinstance(removed, int) and not isinstance(removed, bool):
            summary["reported_removed"] = removed
        basis = _pick(summary_raw, ("basis", "key", "matched_by"))
        if isinstance(basis, str):
            summary["basis"] = basis
    summary.setdefault("reported_added", len(new_proofs))
    summary.setdefault("reported_removed", len(old_proofs))
    title = raw.get("title") or raw.get("name") or ""
    actor = raw.get("actor") or raw.get("operator") or ""
    if not isinstance(title, str) or not isinstance(actor, str):
        raise ProofInputError("title and actor must be strings")
    policy = raw.get("policy", "reread-first")
    if policy not in POLICIES:
        raise ProofInputError(f"policy must be one of {POLICIES}")
    return {
        "handover": handover,
        "title": clean_text(title, "title", maximum=200) if title.strip() else "",
        "actor": clean_id(actor, "actor") if actor.strip() else "",
        "policy": policy,
        "summary": summary,
        "old": old_proofs,
        "new": new_proofs,
    }


def parse_correction(raw, handover=None):
    """Parse a late wrong-check record, accepting singular or batch entries."""
    if not isinstance(raw, dict):
        raise ProofInputError("correction document must be a JSON object")
    correction_id = clean_id(_pick(raw, ("correction", "correction_id", "id", "record_id",
                                         "check_record")), "correction id")
    actor = raw.get("actor") or raw.get("proofreader") or ""
    note = raw.get("note") or raw.get("reason") or ""
    if not isinstance(actor, str) or not isinstance(note, str):
        raise ProofInputError("actor and note must be strings")
    raw_entries = raw.get("checks") or raw.get("entries") or raw.get("wrong_checks")
    entries = []
    if isinstance(raw_entries, list) and raw_entries:
        for item in raw_entries:
            entries.append(_parse_correction_entry(item))
    else:
        old_proof = _pick(raw, ("old_proof", "old_proof_id", "old", "proof", "proof_id"))
        old_sid = _pick(raw, ("old_sid", "old_sentence", "old_sentence_id", "sentence", "sid",
                              "sentence_id", "check_sid"))
        position = raw.get("old_position", raw.get("position"))
        if old_proof is None and old_sid is None and position is None:
            raise ProofInputError("correction needs old_proof plus old_sid (or checks list)")
        entry = {"old_proof": clean_id(old_proof, "old_proof"),
                 "old_sid": clean_id(old_sid, "old_sid") if old_sid is not None else None}
        if entry["old_sid"] is None:
            if type(position) is not int or position < 1:
                raise ProofInputError("correction sentence needs sid or 1-based position")
            entry["old_position"] = position
        entries.append(entry)
    normalized = []
    for entry in entries:
        item = _parse_correction_entry(entry)
        normalized.append(item)
    return {
        "correction_id": correction_id,
        "handover": handover or raw.get("handover"),
        "actor": (clean_id(actor, "actor") if actor.strip() else ""),
        "note": note[:500],
        "entries": normalized,
    }


def _parse_correction_entry(item):
    if not isinstance(item, dict):
        # Allow ["old-prof", "s3"] style pairs.
        if isinstance(item, (list, tuple)) and len(item) == 2:
            item = {"old_proof": item[0], "old_sid": item[1]}
        else:
            raise ProofInputError("correction entry must be an object")
    old_proof = clean_id(_pick(item, ("old_proof", "old_proof_id", "old", "proof", "proof_id")),
                          "correction old_proof")
    old_sid = _pick(item, ("old_sid", "old_sentence", "old_sentence_id", "sentence", "sid",
                           "sentence_id", "check_sid"))
    if old_sid is not None:
        return {"old_proof": old_proof, "old_sid": clean_id(old_sid, "correction old_sid")}
    position = _pick(item, ("old_position", "position"))
    if type(position) is int and not isinstance(position, bool) and position >= 1:
        return {"old_proof": old_proof, "old_position": position}
    raise ProofInputError("correction entry needs old_sid or old_position")


def void_map(corrections):
    """Build ``{(old_proof, old_sid): correction_id}`` from stored records."""
    voids = {}
    for correction in corrections:
        cid = correction["correction_id"]
        for entry in correction["entries"]:
            if "old_sid" in entry:
                key = (entry["old_proof"], entry["old_sid"])
                voids.setdefault(key, cid)
    return voids


def resolve_correction_targets(batch, corrections):
    """Expand position based entries and validate every target exists."""
    sids_by_proof = {p["proof_id"]: {s["sid"]: s for s in p["sentences"]} for p in batch["old"]}
    expanded = []
    for correction in corrections:
        entries = []
        for entry in correction["entries"]:
            pid = entry["old_proof"]
            if pid not in sids_by_proof:
                raise ProofInputError(f"correction targets unknown old proof {pid}")
            if "old_sid" in entry:
                sid = entry["old_sid"]
                if sid not in sids_by_proof[pid]:
                    raise ProofInputError(f"correction targets unknown sentence {pid}/{sid}")
            else:
                position = entry["old_position"]
                old_proof_row = next(p for p in batch["old"] if p["proof_id"] == pid)
                sentences = old_proof_row["sentences"]
                if position > len(sentences):
                    raise ProofInputError(f"correction position {position} out of range on {pid}")
                sid = sentences[position - 1]["sid"]
            entries.append({"old_proof": pid, "old_sid": sid})
        correction["entries"] = entries
        expanded.append(correction)
    return expanded


def body_diff(old_proofs, new_proofs):
    """Batch-level multiset diff of body sentence text (ignores proof numbering)."""
    def tally(proofs):
        counts = defaultdict(int)
        locations = defaultdict(list)
        for proof in proofs:
            for sentence in proof["sentences"]:
                text = sentence["text"]
                counts[text] += 1
                locations[text].append({
                    "proof": proof["proof_id"], "sid": sentence["sid"], "pos": sentence["pos"] + 1,
                })
        return counts, locations

    old_counts, old_locations = tally(old_proofs)
    new_counts, new_locations = tally(new_proofs)
    added, removed = [], []
    for text, count in sorted(new_counts.items()):
        extra = count - old_counts.get(text, 0)
        if extra > 0:
            added.append({"text": text, "count": extra, "locations": new_locations[text]})
    for text, count in sorted(old_counts.items()):
        extra = count - new_counts.get(text, 0)
        if extra > 0:
            removed.append({"text": text, "count": extra, "locations": old_locations[text]})
    return {
        "added": added,
        "removed": removed,
        "added_count": sum(item["count"] for item in added),
        "removed_count": sum(item["count"] for item in removed),
        "identical_body": not added and not removed,
    }


def align_pair(old_proof, new_proof, voids=None):
    """Align one matched old tag/new proof pair at sentence-occurrence level.

    Returns carried links (each consumes one valid tick and one new occurrence)
    and the uncovered new occurrences with the reason they must be re-proofed.
    """
    voids = voids or {}
    old_sentences = old_proof["sentences"]
    new_sentences = new_proof["sentences"]
    tick_set = set(old_proof.get("ticks", []))
    valid_ticks = {sid for sid in tick_set
                   if (old_proof["proof_id"], sid) not in voids}

    old_by_text = defaultdict(list)
    new_by_text = defaultdict(list)
    for sentence in old_sentences:
        old_by_text[sentence["text"]].append(sentence)
    for sentence in new_sentences:
        new_by_text[sentence["text"]].append(sentence)

    links = []
    linked_new = set()
    for text, new_occurrences in new_by_text.items():
        old_occurrences = old_by_text.get(text, [])
        ticked_old = [s for s in old_occurrences if s["sid"] in valid_ticks]
        # Maximum count matching inside one exact-text class; order-stable so
        # correction propagation always names a deterministic old sentence.
        matched = min(len(ticked_old), len(new_occurrences))
        for index in range(matched):
            old_sentence = ticked_old[index]
            new_sentence = new_occurrences[index]
            links.append({
                "old_proof": old_proof["proof_id"],
                "old_sid": old_sentence["sid"],
                "old_pos": old_sentence["pos"] + 1,
                "old_text": old_sentence["text"],
                "new_proof": new_proof["proof_id"],
                "new_sid": new_sentence["sid"],
                "new_pos": new_sentence["pos"] + 1,
                "new_text": new_sentence["text"],
            })
            linked_new.add(new_sentence["sid"])

    links.sort(key=lambda link: link["new_pos"])
    rechecks = []
    for sentence in new_sentences:
        if sentence["sid"] in linked_new:
            continue
        same_text_old = old_by_text.get(sentence["text"], [])
        valid_for_text = [s for s in same_text_old if s["sid"] in valid_ticks]
        if not same_text_old:
            reason = "changed_text"
            message = "旧样对应位置没有同句文字，属于真换字，该句必须再校"
        else:
            reason = "missing_check"
            message = ("旧样有同句但有效勾数不足（同一句印多处时每处都要有勾），"
                       "该句必须再校")
        rechecks.append({
            "new_proof": new_proof["proof_id"],
            "new_sid": sentence["sid"],
            "new_pos": sentence["pos"] + 1,
            "text": sentence["text"],
            "reason": reason,
            "message": message,
            "same_text_old_count": len(same_text_old),
            "valid_tick_count": len(valid_for_text),
        })

    total = len(new_sentences)
    carried = len(links)
    return {
        "old_proof": old_proof["proof_id"],
        "new_proof": new_proof["proof_id"],
        "urgent": bool(new_proof.get("urgent")),
        "sentence_total": total,
        "carried": carried,
        "reread": total - carried,
        "whole_sheet": total > 0 and carried == total,
        "links": links,
        "rechecks": rechecks,
    }


def _materialize_sheet(policy, point, old_proofs, new_proofs, cells):
    assignment = point["assignment"]
    pairs = []
    sentence_results = []
    for column, old_index in enumerate(assignment):
        alignment = cells[old_index][column]
        old_proof = old_proofs[old_index]
        new_proof = new_proofs[column]
        pair = {
            "seq": column + 1,
            "old_proof": old_proof["proof_id"],
            "new_proof": new_proof["proof_id"],
            "old_tag_ticks": len(old_proof.get("ticks", [])),
            "urgent": bool(new_proof.get("urgent")),
            "sentence_total": alignment["sentence_total"],
            "carried": alignment["carried"],
            "reread": alignment["reread"],
            "whole_sheet": alignment["whole_sheet"],
            "links": alignment["links"],
            "rechecks": alignment["rechecks"],
        }
        pairs.append(pair)
        link_by_new_sid = {link["new_sid"]: link for link in alignment["links"]}
        for sentence in new_proof["sentences"]:
            link = link_by_new_sid.get(sentence["sid"])
            if link is not None:
                sentence_results.append({
                    "new_proof": new_proof["proof_id"],
                    "new_sid": sentence["sid"],
                    "pos": sentence["pos"] + 1,
                    "text": sentence["text"],
                    "status": "carried",
                    "old_proof": link["old_proof"],
                    "old_sid": link["old_sid"],
                    "old_pos": link["old_pos"],
                })
            else:
                recheck = next(item for item in alignment["rechecks"]
                               if item["new_sid"] == sentence["sid"])
                sentence_results.append({
                    "new_proof": new_proof["proof_id"],
                    "new_sid": sentence["sid"],
                    "pos": sentence["pos"] + 1,
                    "text": sentence["text"],
                    "status": "recheck",
                    "reason": recheck["reason"],
                    "message": recheck["message"],
                })
    urgent_total = sum(1 for proof in new_proofs if proof.get("urgent"))
    ready_urgent = [pair["new_proof"] for pair in pairs
                    if pair["urgent"] and pair["whole_sheet"]]
    return {
        "policy": policy,
        "reread": point["reread"],
        "urgent_ready": point["urgent_ready"],
        "urgent_total": urgent_total,
        "carried": sum(pair["carried"] for pair in pairs),
        "new_sentences": sum(pair["sentence_total"] for pair in pairs),
        "ready_urgent": ready_urgent,
        "assignment": [{"seq": column + 1,
                        "old_proof": old_proofs[old_index]["proof_id"],
                        "new_proof": new_proofs[column]["proof_id"]}
                       for column, old_index in enumerate(assignment)],
        "pairs": pairs,
        "sentence_results": sentence_results,
    }


def optimize(old_proofs, new_proofs, voids=None, policy="reread-first"):
    """Exact bi-objective assignment over the free old/new proof sets.

    Returns the Pareto frontier and two canonical sheets:
    ``reread-first`` (minimum R, then maximum U) and ``urgent-first``
    (maximum U, then minimum R).
    """
    if policy not in POLICIES:
        raise ProofInputError(f"policy must be one of {POLICIES}")
    n = len(old_proofs)
    if n != len(new_proofs):
        raise ProofInputError("old and new proof counts must match")
    if n > MAX_PROOFS:
        raise ProofInputError(f"planning supports at most {MAX_PROOFS} proofs per side")
    voids = voids or {}
    cells = [[align_pair(old, new, voids) for new in new_proofs] for old in old_proofs]

    # dp[mask] maps accumulated reread R -> (urgent U, assignment tuple where
    # assignment[column] is the old index used for new proof ``column``).
    dp = [dict() for _ in range(1 << n)]
    dp[0][0] = (0, ())
    for mask in range(1 << n):
        column = mask.bit_count()
        if column == n:
            continue
        for reread_total, (urgent_total, assignment) in list(dp[mask].items()):
            for old_index in range(n):
                if mask & (1 << old_index):
                    continue
                cell = cells[old_index][column]
                next_mask = mask | (1 << old_index)
                label = (reread_total + cell["reread"],
                         urgent_total + (1 if cell["urgent"] and cell["whole_sheet"] else 0))
                candidate_assignment = assignment + (old_index,)
                bucket = dp[next_mask].get(label[0])
                if (bucket is None or label[1] > bucket[0]
                        or (label[1] == bucket[0] and candidate_assignment < bucket[1])):
                    dp[next_mask][label[0]] = (label[1], candidate_assignment)

    terminal = dp[-1]
    points = [{"reread": r, "urgent_ready": u, "assignment": assignment}
              for r, (u, assignment) in terminal.items()]
    if not points:  # pragma: no cover - n >= 1 always yields assignments
        raise ProofInputError("no feasible one-to-one arrangement")
    reread_min = min(point["reread"] for point in points)
    urgent_max = max(point["urgent_ready"] for point in points)

    reread_point = min(
        (point for point in points if point["reread"] == reread_min),
        key=lambda point: (-point["urgent_ready"], point["assignment"]),
    )
    urgent_point = min(
        (point for point in points if point["urgent_ready"] == urgent_max),
        key=lambda point: (point["reread"], point["assignment"]),
    )
    joint_optimum = reread_point["urgent_ready"] == urgent_max

    ordered = sorted(points, key=lambda point: (point["reread"], -point["urgent_ready"]))
    frontier = []
    best_urgent = -1
    for point in ordered:
        if point["urgent_ready"] > best_urgent:
            frontier.append({
                "reread": point["reread"],
                "urgent_ready": point["urgent_ready"],
                "assignment": [{"new_proof": new_proofs[j]["proof_id"],
                                 "old_proof": old_proofs[point["assignment"][j]]["proof_id"]}
                                for j in range(n)],
            })
            best_urgent = point["urgent_ready"]

    sheets = {
        "reread-first": _materialize_sheet("reread-first", reread_point,
                                           old_proofs, new_proofs, cells),
        "urgent-first": _materialize_sheet("urgent-first", urgent_point,
                                          old_proofs, new_proofs, cells),
    }
    chosen = sheets[policy]
    rf, uf = sheets["reread-first"], sheets["urgent-first"]
    more_urgent = uf["urgent_ready"] - rf["urgent_ready"]
    more_reread = uf["reread"] - rf["reread"]
    if joint_optimum:
        notice = (f"存在同时达到全批重读最少（{reread_min} 句）与可整张付印急件最多"
                  f"（{urgent_max} 张）的安排，按本交印单交接。")
    elif policy == "urgent-first":
        notice = (f"两项目标不能同时最优；服务按急件优先定单：可整张付印急件 "
                  f"{chosen['urgent_ready']}/{chosen['urgent_total']} 张，全批重读 "
                  f"{chosen['reread']} 句。改用重读优先安排可少重读 {more_reread} 句，"
                  f"但少赶上 {more_urgent} 张急件。")
    else:
        notice = (f"两项目标不能同时最优；服务按重读优先定单：全批重读 {chosen['reread']} 句"
                  f"（最少），可整张付印急件 {chosen['urgent_ready']}/{chosen['urgent_total']} 张。"
                  f"换用急件优先安排能多赶上 {more_urgent} 张急件，但要多重读 {more_reread} 句。")
    return {
        "scope": {"old_total": len(old_proofs), "new_total": len(new_proofs), "free": n},
        "policy": policy,
        "reread_min": reread_min,
        "urgent_max": urgent_max,
        "joint_optimum": joint_optimum,
        "selected_policy": policy,
        "chosen": chosen,
        "sheets": sheets,
        "frontier": frontier,
        "tradeoff": {
            "reread_first": {"reread": rf["reread"], "urgent_ready": rf["urgent_ready"]},
            "urgent_first": {"reread": uf["reread"], "urgent_ready": uf["urgent_ready"]},
            "more_urgent_if_urgent_first": more_urgent,
            "more_reread_if_urgent_first": more_reread,
            "fewer_reread_if_reread_first": more_reread,
            "lost_urgent_if_reread_first": more_urgent,
        },
        "notice": notice,
    }


def build_view_plan(batch, corrections=None, consumed_old=None, consumed_new=None,
                    policy=None):
    """Plan the free residual after corrections and already-issued leaves."""
    corrections = corrections or []
    voids = void_map(corrections)
    consumed_old = set(consumed_old or ())
    consumed_new = set(consumed_new or ())
    old_free = [p for p in batch["old"] if p["proof_id"] not in consumed_old]
    new_free = [p for p in batch["new"] if p["proof_id"] not in consumed_new]
    selected_policy = policy or batch.get("policy") or "reread-first"
    plan = optimize(old_free, new_free, voids=voids, policy=selected_policy)
    plan["scope"]["locked_old"] = sorted(consumed_old)
    plan["scope"]["locked_new"] = sorted(consumed_new)
    plan["scope"]["locked_pairs"] = len(consumed_old)
    return plan
