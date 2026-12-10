#!/usr/bin/env python3
"""End-to-end walkthrough of the revision proof-tag handover feature.

Run from the repository root (or anywhere; the script locates the repo):

    python3 examples/proof_handover_demo.py
    python3 examples/proof_handover_demo.py /tmp/my-proof-demo.sqlite3 --fresh

It drives the same transactional Application/action surface used by the CLI
and HTTP API: open the twelve-proof renumber summary, issue the urgent batch,
receive a late wrong-check, print the correction sheet, query the batch
snapshot, replan the remaining proofs, and finally show the objective
trade-off on a small conflict gadget.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from service.application import Application  # noqa: E402
from service.domain import workflow  # noqa: E402


def line(title):
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


def show(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def main(argv):
    db_path = Path(argv[0]) if argv and not argv[0].startswith("--") else ROOT / "state" / "proof-handover-demo.sqlite3"
    if "--fresh" in argv and db_path.exists():
        for suffix in ("", "-wal", "-shm"):
            Path(str(db_path) + suffix).unlink(missing_ok=True)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    app = Application(db_path, workflow.configure, workflow.ACTIONS, workflow.REPLAY_ACTIONS)

    intake = json.loads((ROOT / "fixtures" / "proof_revision_intake.json").read_text(encoding="utf-8"))

    line("1) 排字员打开换版摘要接单（12 旧样 / 12 新样，正文只换编号）")
    view = app.dispatch("open-revision-handover", intake)[0]
    print("摘要上报：新增 %s / 撤下 %s（按编号比对）" % (
        view["summary"]["reported_added"], view["summary"]["reported_removed"]))
    print("正文核对：新增 %s 句 / 撤下 %s 句；整批只换号 = %s" % (
        view["summary"]["body_added"], view["summary"]["body_removed"],
        view["summary"]["renumber_only"]))
    plan = view["plan"]
    print("最优：全批重读最少 %s 句；可整张付印急件最多 %s 张；双目标同时最优 = %s" % (
        plan["reread_min"], plan["urgent_max"], plan["joint_optimum"]))
    print("交印配对（新样 <- 随签旧样）：")
    for pair in plan["chosen"]["assignment"]:
        print("  %s <- %s%s" % (pair["new_proof"], pair["old_proof"],
                                "  [急件·句句有勾]" if pair["new_proof"] in plan["chosen"]["ready_urgent"] else ""))

    line("2) 窗口按交印单先签末班车急件批次（只发句句有勾的急件）")
    urgent = app.dispatch("issue-print-batch", {
        "handover": intake["handover"], "batch_no": "PB-DEMO-URGENT",
        "actor": "window-wang", "urgent_only": True})[0]
    print("付印批号 %s，%d 张：" % (urgent["batch_no"], urgent["item_count"]))
    for item in urgent["items"]:
        print("  %s 随 %s 的校签交印（沿用 %s 句，重读 %s 句，整张可付印=%s）" % (
            item["new_proof"], item["old_proof"], item["carried"], item["reread"],
            item["whole_sheet"]))

    line("3) 校对员晚到错勾记录：指向已随急件交走的 O-02/s1")
    correction = app.dispatch("record-proof-correction", {
        "handover": intake["handover"], "correction": "DEMO-CORR-PRINTED",
        "actor": "proofreader-zhao", "note": "O-02 首句错勾",
        "old_proof": "O-02", "old_sid": "s1"})[0]
    print("补正单只列靠该错勾印出去的 %d 处：" % correction["line_count"])
    show(correction["printed_sheet"])

    line("4) 印厂凭付印批号查当时随纸交走的校签与原句")
    batch = app.dispatch("get-print-batch", {"batch_no": "PB-DEMO-URGENT"})[0]
    first = batch["items"][0]
    print("批号 %s 快照内 %d 张；首张 %s<- %s，校签勾数 %d，原句 %d 条，沿用链接 %d 条" % (
        batch["batch_no"], batch["item_count"], first["new_proof"], first["old_proof"],
        len(first["tag"]["checks"]), len(first["old_sentences"]), len(first["links"])))
    print("事后被错勾记录指向的链接：", json.dumps(batch["later_corrections"], ensure_ascii=False))

    line("5) 又一条错勾指向尚未付印的 O-01/s1：用余下有效勾重新排")
    replan_result = app.dispatch("record-wrong-check", {
        "handover": intake["handover"], "correction": "DEMO-CORR-UNPRINTED",
        "actor": "proofreader-qian",
        "checks": [{"old_proof": "O-01", "old_sid": "s1"}]})[0]
    print("已付印依赖处 %d；新方案版本 v%s；%s" % (
        replan_result["line_count"], replan_result["version"], replan_result["notice"]))
    n06 = next(p for p in replan_result["plan"]["chosen"]["pairs"] if p["new_proof"] == "N-06")
    print("N-06 仍随 O-01，但 %s 句失去有效勾，得再校：%s" % (
        n06["rechecks"][0]["new_sid"], n06["rechecks"][0]["text"]))

    line("6) 窗口签发剩余 9 张，交接单完成（已随纸交走的联不再派给别张）")
    rest = app.dispatch("issue-print-batch", {
        "handover": intake["handover"], "batch_no": "PB-DEMO-REST",
        "actor": "window-sun"})[0]
    print("批号 %s 签发 %d 张；交接状态 %s；剩余可排 %d 张" % (
        rest["batch_no"], rest["item_count"], rest["handover_status"],
        rest["plan"]["scope"]["free"]))

    line("7) 两头顾不上的小批次：服务定单与替代安排的增量")
    conflict = {
        "handover": "demo-conflict",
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
                {"sid": "n2", "text": "灯柱编号 L01 与现场标牌一致。"}]}
        ],
    }
    default_view = app.dispatch("open-revision-handover", conflict)[0]
    cp = default_view["plan"]
    print("默认服务单（重读优先）：重读 %s 句，可整张急件 %s 张" % (
        cp["chosen"]["reread"], cp["chosen"]["urgent_ready"]))
    print("帕累托前沿 (重读, 急件整张)：", [(p["reread"], p["urgent_ready"]) for p in cp["frontier"]])
    print(cp["notice"])
    urgent_doc = dict(conflict, handover="demo-conflict-urgent", policy="urgent-first")
    urgent_view = app.dispatch("open-revision-handover", urgent_doc)[0]
    up = urgent_view["plan"]["chosen"]
    print("急件优先单：重读 %s 句，可整张急件 %s 张 -> %s" % (
        up["reread"], up["urgent_ready"],
        "接班人可据此比较两种安排的增量"))

    line("演示完成；状态库：%s" % db_path)


if __name__ == "__main__":
    main(sys.argv[1:])
