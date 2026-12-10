#!/usr/bin/env python3
"""Generate fixtures/proof_revision_intake.json for the 12-proof renumber job.

The street renumbers twelve announcement proofs (old ids O-01..O-12 become
new ids N-01..N-12 in a shuffled order) without changing one body character.
Each old tag carries sentence-by-sentence ticks.  Content sheet C-03 prints
the hotline sentence twice, so its tag needs two distinct checks.  Content
sheets C-02, C-05 and C-09 are the resident-window last-bus urgent items.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CN_NUM = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二"]

# New proof order -> content sheet index (1-based).  The renumber shuffle.
PERMUTATION = [7, 2, 11, 4, 9, 1, 12, 5, 3, 10, 8, 6]
URGENT_CONTENT = {2, 5, 9}


def hhmm(minutes):
    return f"{minutes // 60:02d}{minutes % 60:02d}"


def content_sentences(index):
    alley = CN_NUM[index - 1]
    base = 40 + (index - 1) * 3
    start = 12 * 60 + 10 + index * 7
    sentences = [
        {"sid": "s1", "text": f"磨坊街道公告：果园里{alley}弄照明改线，请居民留意现场通知。"},
        {"sid": "s2", "text": f"受影响灯柱为 L{base}、L{base + 1}、L{base + 2}，编号以现场校样为准。"},
        {"sid": "s3", "text": f"施工与复电时间窗 {hhmm(start)} 至 {hhmm(start + 45)}（24小时制）。"},
        {"sid": "s4", "text": "如遇灯柱不亮或线路异常，请拨打照明抢修电话 95598。"},
        {"sid": "s5", "text": "本公告张贴于居民窗口与各弄公告栏，欢迎居民核对。"},
    ]
    if index == 3:
        # The same hotline sentence is printed twice on C-03; two ticks required.
        sentences.insert(4, {"sid": "s6",
                             "text": "如遇灯柱不亮或线路异常，请拨打照明抢修电话 95598。"})
    return sentences


def old_proofs():
    proofs = []
    for index in range(1, 13):
        sentences = content_sentences(index)
        proofs.append({
            "proof": f"O-{index:02d}",
            "content_sheet": f"C-{index:02d}",
            "urgent": index in URGENT_CONTENT,
            "sentences": sentences,
            "ticks": [sentence["sid"] for sentence in sentences],
        })
    return proofs


def new_proofs():
    proofs = []
    for new_index, content_index in enumerate(PERMUTATION, start=1):
        sentences = content_sentences(content_index)
        # New sheet sentence ids are independently assigned n1..nK.
        renamed = [{"sid": f"n{pos + 1}", "text": sentence["text"]}
                   for pos, sentence in enumerate(sentences)]
        proofs.append({
            "proof": f"N-{new_index:02d}",
            "content_sheet": f"C-{content_index:02d}",
            "urgent": content_index in URGENT_CONTENT,
            "sentences": renamed,
        })
    return proofs


def main():
    document = {
        "handover": "rev-20261210-twelve",
        "title": "磨坊街道12张公告校样全部换编号换版交接",
        "actor": "typesetter-lin",
        "summary": {
            "basis": "proof-number",
            "reported_added": 12,
            "reported_removed": 12,
            "note": "换版摘要按校样编号比对：旧号全部撤下、新号全部新增。",
        },
        "old_proofs": old_proofs(),
        "new_proofs": new_proofs(),
    }
    out = ROOT / "fixtures" / "proof_revision_intake.json"
    out.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    total_old = sum(len(p["sentences"]) for p in document["old_proofs"])
    total_new = sum(len(p["sentences"]) for p in document["new_proofs"])
    print(f"wrote {out} ({out.stat().st_size} bytes); sentences old={total_old} new={total_new}")
    expected = {f"N-{j:02d}": f"O-{c:02d}" for j, c in enumerate(PERMUTATION, 1)}
    print("expected assignment:", json.dumps(expected, ensure_ascii=False))


if __name__ == "__main__":
    main()
