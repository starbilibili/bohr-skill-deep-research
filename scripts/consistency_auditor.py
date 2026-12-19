"""Eight gates over exported files, upstream identities, claim coverage and PASS refresh."""
import re
from common import (parser, run, read, write, validate, fingerprint, issues, sha, set_status,
                    error_details, has_placeholder, estimate_tokens,
                    BRIEF_MAX_CHARS, BRIEF_MAX_TOKENS, ErrorAccumulator,
                    refresh_complete_diagnostics, mark_state_complete, mark_state_failed)
from evidence_auditor import audit
from contract_compiler import (linked, publish, csv_text, trace_rows,
                               RESULT_MAX_BYTES, OUTPUT_MAX_FILES, INDEX_REL_PATH)

BANNED_OUTPUT = {".tsv", ".ris", ".xml", ".jsonl", ".log", ".pyc"}


def trace_ok(rows, logged, plan):
    # Read-only reviews can append to the work log between exports.
    if not isinstance(rows, list) or not rows or logged[:len(rows)] != rows:
        return False
    expected = {"corpus_digest", "plan_orchestrator", "evidence_auditor", "contract_compiler"}
    searches = set()
    for row in logged:
        if not isinstance(row, dict) or not row.get("tool") or not row.get("status"):
            return False
        if not row.get("replay_cmd") or not re.fullmatch(r"[0-9a-fA-F]{64}", str(row.get("sha256"))):
            return False
        if row["status"] == "ok":
            expected.discard(row["tool"])
            if row["tool"] == "corpus_search":
                params = row.get("params")
                if not isinstance(params, dict) or not isinstance(params.get("scope"), list):
                    return False
                searches.add((params.get("query"), tuple(params["scope"]), row.get("input_sha256")))
    return not expected and all((s["query"], tuple(s["scope"]), plan["digest"]) in searches
                                for s in plan["searches"])


def main(a, log):
    data, plan, review, candidate = [read(a.work / f) for f in (
        "corpus_digest.json", "plan.json", "audit.json", "candidate.json")]
    payload, obj = review["payload"], candidate["result"]
    failures, notes = list(candidate["blocking_issues"]), list(candidate["advisory_issues"])
    gates = {}

    def check(number, condition, message):
        gates[f"gate_{number}"] = "pass" if condition else "fail"
        if not condition:
            failures.append(f"Gate {number}: {message}")

    def actual(name):
        path = a.output / name
        return path.read_bytes().decode() if path.is_file() else ""

    task = a.input / "task.md"
    changed = []
    for src in data["sources"].values():
        if src["backend"] == "embedded":
            continue
        path = a.input / src["path"]
        if not path.is_file() or path.is_symlink() or sha(path.read_bytes()) != src["sha256"]:
            changed.append(src["path"])
    check(1, not changed and fingerprint(read(a.input/"case.json", {})) == data["case_sha256"]
          and (sha(task.read_bytes()) if task.is_file() else None) == data["task_sha256"]
          and obj.get("case_id") == data["case_id"] and plan["digest"] == fingerprint(data)
          and fingerprint(review) == candidate["audit_sha256"], "stale inputs or review " + str(changed))
    errors = validate(obj, data["schema"], notes)
    check(2, not errors, "contract " + str(errors))
    repeat = audit(data, plan, payload)
    check(3, not repeat["blocking_issues"] and all(review[k] == v for k, v in repeat.items()),
          "evidence audit changed or incomplete")
    check(4, actual("evidence_matrix.csv") == candidate["matrix"] == csv_text(review["matrix"])
          and actual("subquestion_trace.csv") == candidate["questions"] == csv_text(trace_rows(plan, payload)),
          "matrix or question trace mismatch")
    body = actual("report.md")
    missing = [c["id"] for c in payload["claims"] if not linked(body, c)]
    placeholders = re.findall(r"\[Sxx:pY:lZ\]|源ID:|\bTODO\b|\bTBD\b", body)
    check(5, not missing and body == candidate["report"] and not placeholders,
          "report or claim links " + str(missing) +
          ("; placeholder text " + str(sorted(set(placeholders))) if placeholders else ""))
    try:
        rows = read(a.output / "tool_trace.json", [])
    except ValueError:
        rows = []
    logged = log.rows()
    check(6, trace_ok(rows, logged, plan), "incomplete or altered tool trace")
    published = read(a.output / "result.json", {})
    pending = obj.copy()
    set_status(pending, data["schema"], partial=True)
    check(7, all(not x["executed"] for x in (plan.get("prospective_protocol") or [])) and
          bool(payload["uncertainty"]) and bool(actual("final_reply_brief.md")) and
          published in (obj, pending),
          "protocol, uncertainty or missing deliverable")
    failed = sorted(int(k.split("_")[1]) for k, v in gates.items() if v == "fail")
    if not failed:
        publish(a, candidate, [], data["schema"],
                ctx=dict(data=data, plan=plan, audit=review))
        refresh_complete_diagnostics(a.work, data["case_id"], list(data["sources"]))
        mark_state_complete(a.work, a.input, a.output, data["case_id"])
        brief = actual("final_reply_brief.md")
        diag = read(a.work / "partial_diagnostics.json", {}) or {}
        state = read(a.work / "state.json", {}) or {}
        stray = sorted(str(p.relative_to(a.output)) for p in a.output.rglob("*")
                       if p.suffix.lower() in BANNED_OUTPUT
                       or p.name in ("__pycache__", ".DS_Store") or p.is_symlink())
        result_file = a.output / "result.json"
        result_bytes = len(result_file.read_bytes()) if result_file.is_file() else 0
        out_files = [p for p in a.output.rglob("*") if p.is_file()]
        full_ok = (candidate.get("result_full") is None
                   or (a.output / INDEX_REL_PATH).is_file())
        check(8, bool(brief.strip()) and estimate_tokens(brief) <= BRIEF_MAX_TOKENS
              and len(brief.rstrip("\n")) <= BRIEF_MAX_CHARS
              and not has_placeholder(brief)
              and "partial" not in brief and "待核验" not in brief
              and diag.get("status") == "complete"
              and diag.get("uncomputed_required_fields") == []
              and diag.get("bootstrap_only") is False
              and state.get("status") == "complete"
              and "audit" in (state.get("completed_steps") or [])
              and result_bytes <= RESULT_MAX_BYTES
              and len(out_files) <= OUTPUT_MAX_FILES
              and full_ok
              and not stray,
              f"brief/diagnostics/state/budget check failed (bytes={result_bytes}, "
              f"files={len(out_files)}, full_ok={full_ok}, stray={stray})")
        failed = sorted(int(k.split("_")[1]) for k, v in gates.items() if v == "fail")
    if failed:
        script = {1: "corpus_digest.py", 3: "evidence_auditor.py"}.get(
            failed[0], "contract_compiler.py")
        next_action = f"fix blocking_issues, rerun scripts/{script} and downstream steps"
    else:
        next_action = "all gates pass; deliver the output artifacts"
    report = dict(status="partial" if failed else "complete",
                  **issues(failures, notes), gates=gates, next_action=next_action)
    acc = ErrorAccumulator("gate_report")
    for message in report["blocking_issues"]:
        acc.add("GATE_BLOCKED", str(message), path="$.gate_report", fix_hint=next_action)
    if a.json_errors:
        report["error_details"] = acc.errors
    write(a.work / "gate_report.json", report)
    write(a.output / "gate_report.json", report)
    if failed:
        mark_state_failed(a.work, "audit", acc)
    publish(a, candidate, report["blocking_issues"], data["schema"],
            ctx=dict(data=data, plan=plan, audit=review))
    return report, 2 if failures else 0


if __name__ == "__main__":
    p = parser(__doc__)
    p.add_argument("--json-errors", action="store_true")
    p.add_argument("--max-chars", type=int, default=3200)
    raise SystemExit(run(main, p.parse_args()))
