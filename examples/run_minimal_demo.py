"""Local synthetic smoke run. No downloads, writes only to a fresh temp directory."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "scripts"
NOTICE = "Illustrative synthetic example only"


def compare(root, replay):
    """Ablation on identical extracted lines, query requests and author draft."""
    def load(name):
        return json.loads((root/name).read_text(encoding="utf-8"))
    data = load("work/corpus_digest.json")
    plan = load("work/plan.json")
    trace = load("output/tool_trace.json")
    lines = {row["anchor"]: row for src in data["sources"].values() for row in src["segments"]}
    terms = [term for q in replay["plan"]["subquestions"] for term in q["queries"]]
    naive = [[k for k, r in lines.items() if term.lower() in r["text"].lower()] for term in terms]
    actual = [s["matches"] for s in plan["searches"]]
    if len(actual) != sum(r["tool"] == "corpus_search" for r in trace):
        raise ValueError("Trace search count mismatch")

    def metrics(queries, hits, report):
        anchors = {k for group in hits for k in group}
        refs = [k for k in anchors if lines[k]["in_references"]]
        linked = sum(any("["+c["id"]+"]" in line and c["text"] in line and
                         all(r["anchor"] in line for r in c["citations"])
                         for line in report.splitlines()) for c in replay["payload"]["claims"])
        return dict(scans=len(hits), repeated=len(queries)-len(set(queries)),
                    reference_lines=len(refs), body_lines=len(anchors)-len(refs),
                    covered_sources=len({k.split(":")[0] for k in anchors if k not in refs}),
                    linked_claims=linked)
    return {"baseline": metrics(terms, naive, replay["report"]),
            "skill": metrics([s["query"] for s in plan["searches"]], actual,
                             (root/"output/report.md").read_text(encoding="utf-8"))}


def main():
    root = Path(tempfile.mkdtemp(prefix="synthesis-", dir="/tmp"))
    print("Demo directory", root, flush=True)
    work, out = root/"work", root/"output"
    work.mkdir()
    replay = json.loads((HERE/"minimal_case_replay.json").read_text(encoding="utf-8"))
    for key, name in (("plan", "research_plan"), ("payload", "evidence_payload")):
        (work/(name+".json")).write_text(json.dumps(replay[key], ensure_ascii=False), encoding="utf-8")
    (work/"draft.md").write_text(replay["report"], encoding="utf-8")

    def step(name, *args):
        cmd = [sys.executable, "-B", str(SCRIPTS/(name+".py")), "--input", str(HERE/"minimal_case"),
               "--work", str(work), "--output", str(out), *args]
        subprocess.run(cmd, check=True)

    step("corpus_digest")
    step("plan_orchestrator")
    step("inspect_corpus", "--subquestion", "Q4", "--search", "室内")
    step("tool_runner", "--", sys.executable, "-B", "-c",
         "import json,sys,collections; print(collections.Counter(r['decision'] for r in json.load(open(sys.argv[1],encoding='utf8'))['screening']))",
         str(work/"evidence_payload.json"))
    step("evidence_auditor")
    step("contract_compiler", "--append-missing-claims")
    step("consistency_auditor")
    result = json.loads((out/"result.json").read_text(encoding="utf-8"))
    expected = HERE/"sample_outputs/expected_result_example.json"
    if result["status"] != "complete" or dict(result, _example_notice=NOTICE) != json.loads(
            expected.read_text(encoding="utf-8")):
        raise SystemExit("Demo result diverged from synthetic snapshot")
    print(json.dumps(compare(root, replay)))
    print("PASS", NOTICE, out)


if __name__ == "__main__":
    main()
