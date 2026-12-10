"""Regression tests for the revision proof-tag handover feature."""
from concurrent.futures import ThreadPoolExecutor
import itertools
import json
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest

from service.application import Application
from service.domain import proof_matching as pm
from service.domain import workflow
from service.errors import ServiceError
from service.http_api import ApiServer
from service.scenario import load_steps, play
from tests import FIXTURE_DIRECTORY


TWELVE_FIXTURE = FIXTURE_DIRECTORY / "proof_revision_intake.json"
EXPECTED_TWELVE = {
    "N-01": "O-07", "N-02": "O-02", "N-03": "O-11", "N-04": "O-04",
    "N-05": "O-09", "N-06": "O-01", "N-07": "O-12", "N-08": "O-05",
    "N-09": "O-03", "N-10": "O-10", "N-11": "O-08", "N-12": "O-06",
}


class ProofHandoverCase(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.db = Path(self.temporary.name) / "proofs.sqlite3"
        self.app = Application(self.db, workflow.configure, workflow.ACTIONS,
                              workflow.REPLAY_ACTIONS)

    def call(self, action, data):
        return self.app.dispatch(action, data)[0]

    def expect_error(self, action, data, status, code=None):
        with self.assertRaises(ServiceError) as caught:
            self.call(action, data)
        self.assertEqual(caught.exception.status, status)
        if code is not None:
            self.assertEqual(caught.exception.code, code)
        return caught.exception

    def twelve_intake(self, handover="rev-20261210-twelve"):
        document = json.loads(TWELVE_FIXTURE.read_text(encoding="utf-8"))
        document["handover"] = handover
        return document


class TwelveProofBatchTests(ProofHandoverCase):
    def test_open_recovers_renumber_permutation_and_zero_body_diff(self):
        view = self.call("open-revision-handover", self.twelve_intake())
        self.assertFalse(view["reopened"])
        self.assertEqual(view["status"], "open")
        self.assertEqual(view["version"], 1)
        summary = view["summary"]
        self.assertEqual(summary["reported_added"], 12)
        self.assertEqual(summary["reported_removed"], 12)
        self.assertEqual(summary["body_added"], 0)
        self.assertEqual(summary["body_removed"], 0)
        self.assertTrue(summary["renumber_only"])
        plan = view["plan"]
        self.assertEqual(plan["reread_min"], 0)
        self.assertEqual(plan["urgent_max"], 3)
        self.assertTrue(plan["joint_optimum"])
        chosen = plan["chosen"]
        assignment = {item["new_proof"]: item["old_proof"] for item in chosen["assignment"]}
        self.assertEqual(assignment, EXPECTED_TWELVE)
        self.assertEqual(chosen["reread"], 0)
        self.assertEqual(chosen["carried"], 61)
        self.assertEqual(chosen["new_sentences"], 61)
        self.assertEqual(chosen["ready_urgent"], ["N-02", "N-05", "N-08"])
        # Every one of the 61 sentence occurrences is a carry decision.
        decisions = chosen["sentence_results"]
        self.assertEqual(len(decisions), 61)
        self.assertTrue(all(row["status"] == "carried" for row in decisions))
        # The duplicated hotline on C-03/N-09 consumes two distinct ticks O-03/s4,s6.
        pair_n09 = next(p for p in chosen["pairs"] if p["new_proof"] == "N-09")
        self.assertEqual(pair_n09["old_proof"], "O-03")
        self.assertEqual(pair_n09["sentence_total"], 6)
        hotline_links = [link for link in pair_n09["links"]
                         if link["old_text"].startswith("如遇灯柱不亮")]
        self.assertEqual(len(hotline_links), 2)
        self.assertEqual({link["old_sid"] for link in hotline_links}, {"s4", "s6"})

    def test_alias_action_and_reopen_is_idempotent_view(self):
        first = self.call("take-revision-order", self.twelve_intake("alias-batch"))
        self.assertEqual(first["handover"], "alias-batch")
        second = self.call("open-proof-handover", self.twelve_intake("alias-batch"))
        self.assertTrue(second["reopened"])
        self.assertEqual(second["version"], 1)
        # Same content via the canonical action does not create a second version.
        again = self.call("get-revision-handover", {"handover": "alias-batch"})
        self.assertEqual(again["version"], 1)

    def test_conflicting_intake_content_is_rejected(self):
        self.call("open-revision-handover", self.twelve_intake("conflict-id"))
        mutated = self.twelve_intake("conflict-id")
        mutated["new_proofs"][0]["sentences"][0]["text"] = "真的换了一个字的新句子。"
        self.expect_error("open-revision-handover", mutated, 409, "handover_conflict")

    def test_order_taking_latency_p95_under_200ms(self):
        intake = self.twelve_intake("perf-base")
        parsed = pm.parse_batch(intake)
        olds, news = parsed["old"], parsed["new"]
        samples = []
        for _ in range(120):
            started = time.perf_counter()
            pm.optimize(olds, news)
            samples.append((time.perf_counter() - started) * 1000)
        samples.sort()
        self.assertLess(samples[int(len(samples) * 0.95) - 1], 200.0)
        # End-to-end 接单 (dispatch + SQLite + audit) with unique batch ids.
        timings = []
        for index in range(51):
            doc = self.twelve_intake(f"perf-{index:03d}")
            started = time.perf_counter()
            self.call("open-revision-handover", doc)
            timings.append((time.perf_counter() - started) * 1000)
        timings.sort()
        self.assertLess(timings[int(len(timings) * 0.95) - 1], 200.0)


class SentenceRuleTests(ProofHandoverCase):
    def batch_doc(self, old, new, handover="rule-batch", policy="reread-first"):
        return {"handover": handover, "policy": policy,
                "summary": {"reported_added": len(new), "reported_removed": len(old)},
                "old_proofs": old, "new_proofs": new}

    def test_changed_character_marks_that_sentence_for_recheck(self):
        doc = self.batch_doc(
            [{"proof": "O1", "sentences": [{"sid": "a", "text": "原文句子甲。"}],
              "ticks": ["a"]},
             {"proof": "O2", "sentences": [{"sid": "b", "text": "另一句乙。"}], "ticks": ["b"]}],
            [{"proof": "N1", "sentences": [{"sid": "x", "text": "原文句子甲。"}]},
             {"proof": "N2", "sentences": [{"sid": "y", "text": "原文句子乙改了字。"}]}])
        view = self.call("open-revision-handover", doc)
        self.assertEqual(view["summary"]["body_added"], 1)
        self.assertEqual(view["summary"]["body_removed"], 1)
        self.assertFalse(view["summary"]["renumber_only"])
        plan = view["plan"]
        self.assertEqual(plan["reread_min"], 1)
        changed = [row for row in plan["chosen"]["sentence_results"] if row["status"] == "recheck"]
        self.assertEqual(len(changed), 1)
        self.assertEqual(changed[0]["new_proof"], "N2")
        self.assertEqual(changed[0]["reason"], "changed_text")

    def test_same_sentence_in_two_places_needs_two_checks(self):
        def build(ticks, handover):
            return self.batch_doc(
                [{"proof": "O1", "sentences": [
                    {"sid": "a", "text": "重复句。"}, {"sid": "b", "text": "重复句。"},
                    {"sid": "c", "text": "独有旧句。"}], "ticks": ticks},
                 {"proof": "O2", "sentences": [{"sid": "d", "text": "其他句。"}], "ticks": ["d"]}],
                [{"proof": "N1", "urgent": True, "sentences": [
                    {"sid": "x", "text": "重复句。"}, {"sid": "y", "text": "重复句。"},
                    {"sid": "z", "text": "独有旧句。"}]},
                 {"proof": "N2", "sentences": [{"sid": "q", "text": "其他句。"}]}],
                handover=handover)
        one_tick = self.call("open-revision-handover", build(["a", "c"], "dup-one"))
        pair = next(p for p in one_tick["plan"]["chosen"]["pairs"] if p["new_proof"] == "N1")
        self.assertEqual(pair["carried"], 2)  # one duplicate tick + unique sentence
        self.assertEqual(pair["reread"], 1)
        self.assertFalse(pair["whole_sheet"])
        recheck = pair["rechecks"][0]
        self.assertEqual(recheck["new_sid"], "y")
        self.assertEqual(recheck["reason"], "missing_check")
        two_ticks = self.call("open-revision-handover", build(["a", "b", "c"], "dup-two"))
        pair2 = next(p for p in two_ticks["plan"]["chosen"]["pairs"] if p["new_proof"] == "N1")
        self.assertEqual(pair2["carried"], 3)
        self.assertTrue(pair2["whole_sheet"])
        self.assertIn("N1", two_ticks["plan"]["chosen"]["ready_urgent"])

    def test_boolean_aligned_checks_and_tag_alias(self):
        doc = self.batch_doc(
            [{"proof": "O1",
              "tag": {"checks": [True, False, True]},
              "sentences": [{"sid": "s1", "text": "甲句。"},
                            {"sid": "s2", "text": "乙句。"},
                            {"sid": "s3", "text": "丙句。"}]}],
            [{"proof": "N1", "urgent": True, "sentences": [
                {"sid": "n1", "text": "甲句。"}, {"sid": "n2", "text": "乙句。"},
                {"sid": "n3", "text": "丙句。"}]}],
            handover="bool-checks")
        view = self.call("open-revision-handover", doc)
        pair = view["plan"]["chosen"]["pairs"][0]
        self.assertEqual(pair["carried"], 2)
        self.assertEqual(pair["reread"], 1)
        self.assertEqual([row["new_sid"] for row in pair["rechecks"]], ["n2"])

    def test_optimizer_matches_brute_force_random_batches(self):
        import random
        rng = random.Random(4242)
        for n in range(1, 7):
            for _ in range(10):
                old, new = [], []
                for i in range(n):
                    sentences = [{"sid": f"s{k}", "pos": k, "text": f"T{rng.randrange(4)}"}
                                  for k in range(rng.randint(1, 5))]
                    ticks = [s["sid"] for s in sentences if rng.random() < 0.7]
                    old.append({"proof_id": f"O{i}", "urgent": False,
                                "sentences": sentences, "ticks": ticks})
                for j in range(n):
                    sentences = [{"sid": f"t{j}-{k}", "pos": k, "text": f"T{rng.randrange(4)}"}
                                 for k in range(rng.randint(1, 5))]
                    new.append({"proof_id": f"N{j}", "urgent": rng.random() < 0.5,
                                 "sentences": sentences})
                plan = pm.optimize(old, new)
                best_r, best_u = n * 99, -1
                for perm in itertools.permutations(range(n)):
                    reread = urgent = 0
                    for column, old_index in enumerate(perm):
                        alignment = pm.align_pair(old[old_index], new[column])
                        reread += alignment["reread"]
                        urgent += 1 if new[column]["urgent"] and alignment["whole_sheet"] else 0
                    best_r = min(best_r, reread)
                    best_u = max(best_u, urgent)
                self.assertEqual(plan["reread_min"], best_r)
                self.assertEqual(plan["urgent_max"], best_u)
                self.assertGreaterEqual(len(plan["frontier"]), 1)


CONFLICT_DOC = {
    "handover": "conflict-gadget",
    "policy": "reread-first",
    "summary": {"reported_added": 3, "reported_removed": 3},
    "old_proofs": [
        {"proof": "O1", "sentences": [
            {"sid": "s1", "text": "果园里 4 弄改线公告正文。"},
            {"sid": "s2", "text": "灯柱编号 L01 与现场标牌一致。"},
            {"sid": "s3", "text": "施工时间窗为 1210 至 1258。"},
            {"sid": "s4", "text": "灯柱编号 L01 与现场标牌一致。"}],
         "ticks": ["s1", "s3", "s4"]},
        {"proof": "O2", "sentences": [
            {"sid": "s1", "text": "施工时间窗为 1210 至 1258。"},
            {"sid": "s2", "text": "抢修电话 95598 保持畅通。"},
            {"sid": "s3", "text": "抢修电话 95598 保持畅通。"},
            {"sid": "s4", "text": "果园里 4 弄改线公告正文。"}],
         "ticks": ["s1", "s2"]},
        {"proof": "O3", "sentences": [
            {"sid": "s1", "text": "施工时间窗为 1210 至 1258。"},
            {"sid": "s2", "text": "施工时间窗为 1210 至 1258。"},
            {"sid": "s3", "text": "抢修电话 95598 保持畅通。"},
            {"sid": "s4", "text": "果园里 4 弄改线公告正文。"},
            {"sid": "s5", "text": "果园里 4 弄改线公告正文。"},
            {"sid": "s6", "text": "抢修电话 95598 保持畅通。"}],
         "ticks": ["s2", "s3", "s4", "s5", "s6"]},
    ],
    "new_proofs": [
        {"proof": "N1", "urgent": True, "sentences": [
            {"sid": "n1", "text": "抢修电话 95598 保持畅通。"},
            {"sid": "n2", "text": "施工时间窗为 1210 至 1258。"},
            {"sid": "n3", "text": "抢修电话 95598 保持畅通。"}]},
        {"proof": "N2", "urgent": True, "sentences": [
            {"sid": "n1", "text": "果园里 4 弄改线公告正文。"},
            {"sid": "n2", "text": "灯柱编号 L01 与现场标牌一致。"},
            {"sid": "n3", "text": "果园里 4 弄改线公告正文。"},
            {"sid": "n4", "text": "抢修电话 95598 保持畅通。"}]},
        {"proof": "N3", "urgent": False, "sentences": [
            {"sid": "n1", "text": "果园里 4 弄改线公告正文。"},
            {"sid": "n2", "text": "灯柱编号 L01 与现场标牌一致。"}]},
    ],
}


class TradeoffTests(ProofHandoverCase):
    def test_service_sheet_and_alternative_deltas_expose_tradeoff(self):
        view = self.call("open-revision-handover", CONFLICT_DOC)
        plan = view["plan"]
        self.assertFalse(plan["joint_optimum"])
        parsed = pm.parse_batch(CONFLICT_DOC)
        old_docs, new_docs = parsed["old"], parsed["new"]
        # Independent brute-force expectations for this gadget.
        best_r, best_u = 99, -1
        for perm in itertools.permutations(range(3)):
            r = u = 0
            for column, old_index in enumerate(perm):
                alignment = pm.align_pair(old_docs[old_index], new_docs[column])
                r += alignment["reread"]
                u += 1 if new_docs[column]["urgent"] and alignment["whole_sheet"] else 0
            best_r = min(best_r, r)
            best_u = max(best_u, u)
        self.assertEqual(plan["reread_min"], best_r)
        self.assertEqual(plan["urgent_max"], best_u)
        chosen = plan["chosen"]
        urgent_sheet = plan["sheets"]["urgent-first"]
        self.assertEqual(chosen["policy"], "reread-first")
        self.assertEqual(chosen["reread"], best_r)
        self.assertEqual(chosen["urgent_ready"], 0)  # R* arrangement leaves both urgent gapped
        self.assertEqual(urgent_sheet["urgent_ready"], best_u)
        self.assertEqual(urgent_sheet["reread"], 3)
        tradeoff = plan["tradeoff"]
        self.assertEqual(tradeoff["more_urgent_if_urgent_first"], 1)
        self.assertEqual(tradeoff["more_reread_if_urgent_first"], 1)
        self.assertIn("多赶上 1 张急件", plan["notice"])
        self.assertIn("多重读 1 句", plan["notice"])
        # The frontier is ordered and each point is a feasible sheet.
        self.assertEqual([(point["reread"], point["urgent_ready"]) for point in plan["frontier"]],
                         [(2, 0), (3, 1)])

    def test_urgent_first_policy_can_be_selected_at_open_and_replan(self):
        doc = dict(CONFLICT_DOC, handover="conflict-urgent", policy="urgent-first")
        view = self.call("open-revision-handover", doc)
        self.assertEqual(view["plan"]["chosen"]["policy"], "urgent-first")
        self.assertEqual(view["plan"]["chosen"]["urgent_ready"], 1)
        replanned = self.call("replan-revision-handover",
                               {"handover": "conflict-urgent", "policy": "reread-first"})
        self.assertEqual(replanned["plan"]["chosen"]["policy"], "reread-first")
        self.assertEqual(replanned["plan"]["chosen"]["reread"], 2)
        self.assertEqual(replanned["version"], 2)
        # Reopening keeps the switched policy and appends no duplicate version.
        again = self.call("get-revision-handover", {"handover": "conflict-urgent"})
        self.assertEqual(again["policy"], "reread-first")
        self.assertEqual(again["version"], 2)


class PrintBatchAndCorrectionTests(ProofHandoverCase):
    def setUp(self):
        super().setUp()
        self.intake = self.twelve_intake("flow-12")
        self.view = self.call("open-revision-handover", self.intake)

    def test_urgent_batch_snapshot_and_factory_query(self):
        issued = self.call("issue-print-batch", {
            "handover": "flow-12", "batch_no": "PB-URGENT-001",
            "actor": "window-wang", "urgent_only": True})
        self.assertEqual(issued["status"], "issued")
        self.assertEqual(issued["item_count"], 3)
        self.assertEqual(issued["handover_status"], "partial")
        self.assertEqual({item["new_proof"] for item in issued["items"]},
                         {"N-02", "N-05", "N-08"})
        batch = self.call("get-print-batch", {"batch_no": "PB-URGENT-001"})
        self.assertEqual(batch["handover"], "flow-12")
        self.assertEqual(batch["item_count"], 3)
        snapshot = batch["snapshot"]
        self.assertEqual(len(snapshot["items"]), 3)
        first = next(item for item in snapshot["items"] if item["new_proof"] == "N-02")
        self.assertEqual(first["old_proof"], "O-02")
        # The snapshot preserves the physical tag checks and the original sentences.
        tag_sids = {check["sid"] for check in first["tag"]["checks"]}
        self.assertEqual(tag_sids, {"s1", "s2", "s3", "s4", "s5"})
        self.assertTrue(all(check["ticked"] for check in first["tag"]["checks"]))
        self.assertEqual(len(first["old_sentences"]), 5)
        self.assertEqual(len(first["new_sentences"]), 5)
        self.assertEqual(len(first["links"]), 5)
        self.assertEqual(batch["later_corrections"], [])
        # Same batch number + same pairs replays instead of duplicating paper.
        replay = self.call("issue-print-batch", {
            "handover": "flow-12", "batch_no": "PB-URGENT-001", "urgent_only": True})
        self.assertTrue(replay["replayed"])
        batches = self.call("list-print-batches", {"handover": "flow-12"})["batches"]
        self.assertEqual([(b["batch_no"], b["item_count"]) for b in batches],
                         [("PB-URGENT-001", 3)])

    def test_batch_number_conflict_and_unknown_batch(self):
        self.call("issue-print-batch", {"handover": "flow-12", "batch_no": "PB-X"})
        other = self.twelve_intake("other-handover")
        self.call("open-revision-handover", other)
        self.expect_error("issue-print-batch",
                          {"handover": "other-handover", "batch_no": "PB-X"},
                          409, "batch_conflict")
        self.expect_error("get-print-batch", {"batch_no": "PB-MISSING"}, 404,
                          "print_batch_unknown")

    def test_late_wrong_check_on_printed_tick_yields_exact_correction_sheet(self):
        self.call("issue-print-batch", {
            "handover": "flow-12", "batch_no": "PB-URGENT-002", "urgent_only": True})
        recorded = self.call("record-proof-correction", {
            "handover": "flow-12", "correction": "corr-printed-1",
            "actor": "proofreader-zhao", "note": "O-02 首句勾错",
            "old_proof": "O-02", "old_sid": "s1"})
        self.assertEqual(recorded["line_count"], 1)
        line = recorded["lines"][0]
        self.assertEqual(line["batch_no"], "PB-URGENT-002")
        self.assertEqual((line["old_proof"], line["old_sid"]), ("O-02", "s1"))
        self.assertEqual((line["new_proof"], line["new_sid"]), ("N-02", "n1"))
        self.assertIn("果园里二弄", line["old_sentence"])
        self.assertEqual(line["old_sentence"], line["printed_sentence"])
        sheet = self.call("build-correction-sheet",
                          {"handover": "flow-12", "correction": "corr-printed-1"})
        self.assertEqual(sheet["line_count"], 1)
        self.assertEqual(sheet["lines"], [line])
        batch = self.call("get-print-batch", {"batch_no": "PB-URGENT-002"})
        self.assertEqual(len(batch["later_corrections"]), 1)
        self.assertEqual(batch["later_corrections"][0]["correction_id"], "corr-printed-1")
        # The historical snapshot is immutable: the disputed tick still shows ticked.
        item = next(i for i in batch["snapshot"]["items"] if i["new_proof"] == "N-02")
        disputed = next(c for c in item["tag"]["checks"] if c["sid"] == "s1")
        self.assertTrue(disputed["ticked"])
        self.assertTrue(disputed["valid_at_issue"])  # correction arrived after issuance

    def test_wrong_check_on_unprinted_tag_replans_with_remaining_checks(self):
        self.call("issue-print-batch", {
            "handover": "flow-12", "batch_no": "PB-URGENT-003", "urgent_only": True})
        recorded = self.call("record-wrong-check", {
            "handover": "flow-12", "correction": "corr-unprinted-1",
            "actor": "proofreader-qian",
            "checks": [{"old_proof": "O-01", "old_sid": "s1"}]})
        self.assertEqual(recorded["line_count"], 0)
        plan = recorded["plan"]
        # O-01 pairs with N-06 in the recovered permutation; its unique alley
        # sentence now lacks a valid tick and must be re-read.
        n06 = next(p for p in plan["chosen"]["pairs"] if p["new_proof"] == "N-06")
        self.assertEqual(n06["old_proof"], "O-01")
        self.assertEqual(n06["reread"], 1)
        self.assertEqual(n06["rechecks"][0]["new_sid"], "n1")
        self.assertEqual(n06["rechecks"][0]["reason"], "missing_check")
        self.assertEqual(recorded["version"], 3)  # opened v1, batch v2, correction v3
        # The consumed urgent leaf O-02 can never be assigned to another sheet.
        self.expect_error("issue-print-batch", {
            "handover": "flow-12", "batch_no": "PB-REUSE",
            "pairs": [{"old_proof": "O-02", "new_proof": "N-02"}]},
            422, "pair_not_in_sheet")
        # Issuing the remaining residual works and closes the handover.
        rest = self.call("issue-print-batch",
                         {"handover": "flow-12", "batch_no": "PB-REST-001",
                          "actor": "window-sun"})
        self.assertEqual(rest["item_count"], 9)
        self.assertEqual(rest["handover_status"], "complete")
        self.assertEqual(rest["plan"]["scope"]["free"], 0)
        self.assertEqual(self.call("get-revision-handover", {"handover": "flow-12"})["status"],
                         "complete")

    def test_correction_target_must_point_at_real_sentence(self):
        self.expect_error("record-proof-correction", {
            "handover": "flow-12", "correction": "bad-target",
            "old_proof": "O-02", "old_sid": "does-not-exist"}, 422)
        self.expect_error("record-proof-correction", {
            "handover": "flow-12", "correction": "bad-proof",
            "old_proof": "O-99", "old_sid": "s1"}, 422)
        self.expect_error("build-correction-sheet",
                          {"handover": "flow-12", "correction": "ghost"}, 404,
                          "correction_unknown")

    def test_correction_id_conflict_and_domain_replay(self):
        payload = {"handover": "flow-12", "correction": "corr-dup",
                   "old_proof": "O-01", "old_sid": "s2"}
        first = self.call("record-proof-correction", payload)
        self.assertFalse(first["replayed"])
        replay = self.call("record-proof-correction", payload)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["version"], first["version"])
        changed = dict(payload, note="different note")
        self.expect_error("record-proof-correction", changed, 409, "correction_conflict")

    def test_state_survives_application_restart(self):
        self.call("issue-print-batch", {"handover": "flow-12", "batch_no": "PB-PERSIST",
                                        "pairs": ["N-02"]})
        self.call("record-proof-correction", {"handover": "flow-12",
                                              "correction": "corr-persist",
                                              "old_proof": "O-02", "old_sid": "s3"})
        restarted = Application(self.db, workflow.configure, workflow.ACTIONS,
                                workflow.REPLAY_ACTIONS)
        view = restarted.dispatch("get-revision-handover", {"handover": "flow-12"})[0]
        self.assertEqual(view["status"], "partial")
        self.assertEqual(len(view["issued_batches"]), 1)
        self.assertEqual(len(view["corrections"]), 1)
        batch = restarted.dispatch("get-print-batch", {"batch_no": "PB-PERSIST"})[0]
        self.assertEqual(batch["item_count"], 1)
        self.assertEqual(batch["later_corrections"][0]["correction_id"], "corr-persist")


class ConcurrencyTests(ProofHandoverCase):
    def test_concurrent_identical_full_issues_consume_each_leaf_once(self):
        self.call("open-revision-handover", self.twelve_intake("race-12"))
        outcomes = []
        barrier = threading.Barrier(8)

        def issue(index):
            barrier.wait()
            try:
                result = self.app.dispatch("issue-print-batch", {
                    "handover": "race-12", "batch_no": f"PB-RACE-{index:02d}"})[0]
                outcomes.append(("ok", result["batch_no"], result["item_count"]))
            except ServiceError as exc:
                outcomes.append(("err", exc.status, exc.code))

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(issue, range(8)))
        winners = [item for item in outcomes if item[0] == "ok"]
        self.assertEqual(len(winners), 1, outcomes)
        self.assertEqual(winners[0][2], 12)
        # Every loser is rejected as a state/input conflict, never a crash.
        self.assertTrue(all(item[0] == "err" and item[1] in (409, 422, 503)
                            for item in outcomes if item[0] == "err"))
        with self.app.storage.connection() as db:
            batches = db.execute(
                "SELECT COUNT(*) AS n FROM print_batches WHERE handover='race-12'").fetchone()["n"]
            items = db.execute(
                "SELECT COUNT(*) AS n FROM print_batch_items WHERE handover='race-12'").fetchone()["n"]
            distinct_old = db.execute(
                "SELECT COUNT(DISTINCT old_proof) AS n FROM print_batch_items "
                "WHERE handover='race-12'").fetchone()["n"]
            distinct_new = db.execute(
                "SELECT COUNT(DISTINCT new_proof) AS n FROM print_batch_items "
                "WHERE handover='race-12'").fetchone()["n"]
        self.assertEqual(batches, 1)
        self.assertEqual(items, 12)
        self.assertEqual(distinct_old, 12)
        self.assertEqual(distinct_new, 12)

    def test_concurrent_disjoint_batches_and_corrections_all_commit(self):
        self.call("open-revision-handover", self.twelve_intake("mix-12"))
        errors = []

        def issue_pair(new_id, index):
            try:
                self.app.dispatch("issue-print-batch", {
                    "handover": "mix-12", "batch_no": f"PB-MIX-{index}",
                    "pairs": [new_id]})
            except ServiceError as exc:  # canonical permutation stays stable
                errors.append(("issue", new_id, exc.status, exc.code))

        def correct(old_sid, index):
            try:
                self.app.dispatch("record-proof-correction", {
                    "handover": "mix-12", "correction": f"corr-mix-{index}",
                    "old_proof": "O-01", "old_sid": old_sid})
            except ServiceError as exc:
                errors.append(("correction", old_sid, exc.status, exc.code))

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(issue_pair, new_id, i)
                       for i, new_id in enumerate(
                           ["N-01", "N-03", "N-04", "N-06", "N-07", "N-10"])]
            futures += [pool.submit(correct, sid, i)
                        for i, sid in enumerate(["s2", "s3", "s4"])]
            for future in futures:
                future.result()
        self.assertEqual(errors, [])
        batches = self.call("list-print-batches", {"handover": "mix-12"})["batches"]
        self.assertEqual(len(batches), 6)
        corrections = self.call("get-revision-handover", {"handover": "mix-12"})["corrections"]
        self.assertEqual(len(corrections), 3)
        with self.app.storage.connection() as db:
            used = db.execute(
                "SELECT COUNT(*) AS n FROM print_batch_items WHERE handover='mix-12'").fetchone()["n"]
        self.assertEqual(used, 6)


class HttpAndCliContractTests(ProofHandoverCase):
    def test_http_actions_and_get_routes(self):
        api = ApiServer(("127.0.0.1", 0), self.app)
        self.addCleanup(api.server_close)
        worker = threading.Thread(target=api.serve_forever, kwargs={"poll_interval": 0.02},
                                  daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(api.shutdown)

        def request(method, path, body=None):
            conn = HTTPConnection(*api.server_address, timeout=5)
            self.addCleanup(conn.close)
            headers = {"Content-Type": "application/json"} if body is not None else {}
            conn.request(method, path, json.dumps(body) if body is not None else None, headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())

        status, body = request("POST", "/v1/actions/open-revision-handover",
                               self.twelve_intake("http-12"))
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["summary"]["body_added"], 0)
        status, body = request("POST", "/v1/actions/issue-print-batch", {
            "handover": "http-12", "batch_no": "PB-HTTP-1", "pairs": ["N-02"]})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["result"]["item_count"], 1)
        status, body = request("GET", "/v1/print-batches/PB-HTTP-1")
        self.assertEqual(status, 200)
        self.assertEqual(body["batch_no"], "PB-HTTP-1")
        self.assertEqual(body["items"][0]["new_proof"], "N-02")
        status, body = request("GET", "/v1/revision-handovers/http-12")
        self.assertEqual(status, 200)
        self.assertEqual(body["handover"], "http-12")
        status, body = request("GET", "/v1/print-batches/NOPE")
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], "print_batch_unknown")

    def test_cli_lists_new_actions_and_runs_fixture(self):
        import subprocess
        import sys
        listed = subprocess.run([sys.executable, "-m", "service", "actions"],
                                check=True, capture_output=True, text=True, cwd="/workspace")
        actions = json.loads(listed.stdout)["actions"]
        for name in ("open-revision-handover", "issue-print-batch", "get-print-batch",
                     "record-proof-correction", "build-correction-sheet",
                     "replan-revision-handover"):
            self.assertIn(name, actions)
        db_path = self.temporary.name + "/cli.sqlite3"
        run = subprocess.run(
            [sys.executable, "-m", "service", "--db", db_path,
             "open-revision-handover", "--input", str(TWELVE_FIXTURE)],
            check=True, capture_output=True, text=True, cwd="/workspace")
        payload = json.loads(run.stdout)["result"]
        self.assertEqual(payload["handover"], "rev-20261210-twelve")
        self.assertEqual(payload["plan"]["urgent_max"], 3)

    def test_scenario_fixture_plays_end_to_end(self):
        steps = load_steps(FIXTURE_DIRECTORY / "proof_handover_scenario.json")
        result = play(self.app, steps)
        self.assertEqual(result["passed"], len(steps))
        self.assertGreaterEqual(len(steps), 6)


if __name__ == "__main__":
    unittest.main()
