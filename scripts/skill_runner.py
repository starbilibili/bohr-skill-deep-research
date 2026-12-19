"""S2 single-entry stateless runner: Card A harness + deep-research domain adapter."""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import harness_core.skill_runner as hs
from harness_core.bounded_io import (
    HARD_MAX_CHARS, compile_final_reply_brief, paginate_items,
    read_json, write_json, write_json_records,
)
from harness_core.bootstrap_skeleton import has_placeholder_guard
from harness_core.skill_runner import PipelineAdapter, run_cli

from common import (SKILL_ROOT, contract, has_placeholder, read,
                    schema_valid_partial, validate_details, write)
import corpus_digest
import contract_compiler
import inspect_corpus

SCRIPTS = Path(__file__).resolve().parent
SCHEMAS = SKILL_ROOT / "schemas"


def _s2_append_trace(ctx, subcmd, status, exit_code):
    path = ctx.work_dir / "runner_trace.json"
    rows = read_json(path) if path.is_file() else []
    if not isinstance(rows, list):
        rows = []
    rows.append(dict(step=subcmd, replay_cmd=hs._redacted_replay(ctx),
                     status=status, exit_code=exit_code,
                     timestamp=hs.now_utc_iso()))
    write_json_records(path, rows)


def _s2_contract(case_obj, notes=None, fallback_schema=None):
    out_notes = list(notes) if notes is not None else []
    schema = contract((case_obj or {}).get("output_contract"), out_notes)
    return schema, out_notes


def _s2_bootstrap(work_dir, output_dir, inv, schema, *, errors=None,
                  current_step="bootstrap", next_cmd=""):
    if (work_dir / "candidate.json").exists() and (output_dir / "result.json").exists():
        return {"bootstrapped": False, "preserved_candidate": True}
    cid = inv.get("case_id")
    sources = [a.get("path") or a.get("relpath") or a.get("asset_id")
               for a in inv.get("assets") or []]
    uncertainty = list(errors or ["Analysis pending after bootstrap/inventory."])
    obj = schema_valid_partial(cid, schema, sources, uncertainty,
                               [current_step + ": initialized safe workspace"])
    write(output_dir / "result.json", obj)
    required = schema.get("required") or [] if isinstance(schema, dict) else []
    computed = {"case_id", "status", "sources", "uncertainty", "change_records"}
    write(work_dir / "partial_diagnostics.json", dict(
        case_id=cid, stage=current_step, status="partial", sources=sources,
        uncomputed_required_fields=[k for k in required if k not in computed],
        bootstrap_only=True, blocking_issues=list(errors or []), advisory_issues=[]))
    write(output_dir / "final_reply_brief.md", compile_final_reply_brief(
        status="partial", deliverables=["result.json"],
        findings=[current_step + ": safe partial result saved; evidence synthesis pending."],
        warnings_or_gaps=list(errors or [])[:3], next_cmd=next_cmd))
    return {"bootstrapped": True, "result": "result.json",
            "diagnostics": "partial_diagnostics.json", "brief": "final_reply_brief.md"}


def _s2_emit_skeletons(work_dir, inv, schema, *, plan_schema=None,
                       payload_schema=None, plan_prefill=None):
    data = read(work_dir / "corpus_digest.json", {}) or {}
    plan_skel, payload_skel = corpus_digest.skeletons(data, schema)
    hints = corpus_digest.skeleton_hints(data, schema)
    assert not has_placeholder_guard(plan_skel), "plan skeleton contains banned token"
    assert not has_placeholder_guard(payload_skel), "payload skeleton contains banned token"
    for name, obj in (("plan_skeleton.json", plan_skel),
                      ("research_plan_skeleton.json", plan_skel),
                      ("payload_skeleton.json", payload_skel),
                      ("evidence_payload_skeleton.json", payload_skel),
                      ("skeleton_hints.json", hints)):
        write_json(work_dir / name, obj)
    return {"skeleton_written": True, "plan_skeleton_path": "plan_skeleton.json",
            "payload_skeleton_path": "payload_skeleton.json",
            "hints_path": "skeleton_hints.json", "records": len(data.get("records") or [])}


def _s2_scaffold_draft(work_dir, *, table_ids=None, hypothesis_ids=None, lock_version="v1"):
    data = read(work_dir / "corpus_digest.json", {}) or {}
    plan = read(work_dir / "plan.json", {}) or {}
    audit = read(work_dir / "audit.json", {}) or {"payload": {}, "verified": []}
    text = contract_compiler.scaffold(data, plan, audit)
    assert not has_placeholder_guard(text)
    write(work_dir / "draft_scaffold.md", text)
    draft = work_dir / "draft.md"
    initialized = not draft.exists() or not draft.read_text(encoding="utf-8").strip()
    if initialized:
        write(draft, text)
    return dict(scaffold_written=True, draft_initialized=initialized)


def _s2_build_parser():
    parser = _core_build_parser()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction) and "inspect" in action.choices:
            ins = action.choices["inspect"]
            ins.add_argument("--conflicts", action="store_true")
            ins.add_argument("--references", action="store_true")
            ins.add_argument("--source", action="append")
            ins.add_argument("--record", action="append")
            ins.add_argument("--subquestion")
    return parser


def _s2_inspect(ctx, args):
    core_flags = (args.state, args.contract, args.dict, args.protocol, args.faults,
                  bool(args.table), args.list)
    if any(core_flags):
        return _core_handle_inspect(ctx, args)
    data = read(ctx.work_dir / "corpus_digest.json", {}) or {}
    cmd_base = f'python3 -B "{ctx.entry_cmd}" inspect --work "$W"'
    cap = min(args.max_chars, HARD_MAX_CHARS)
    if args.summary:
        path = ctx.work_dir / "corpus_summary.md"
        lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
        page = paginate_items(lines, offset=args.offset, limit=args.limit,
                              max_chars=cap, cursor=args.cursor,
                              cmd_prefix=cmd_base + " --summary")
        return page["rendered"]
    if args.conflicts:
        items = data.get("conflicts") or []
        flag = "--conflicts"
    else:
        ids = set(data.get("sources") or {})
        parts = []
        if args.source:
            ids &= set(args.source)
            parts += ["--source " + s for s in args.source]
        if args.record:
            ids &= {r["source_id"] for r in data.get("records") or []
                    if r["record_id"] in args.record}
            parts += ["--record " + r for r in args.record]
        if args.subquestion:
            plan = read(ctx.work_dir / "plan.json", {}) or {}
            ids &= set((plan.get("hits") or {}).get(args.subquestion, []))
            parts.append("--subquestion " + args.subquestion)
        if args.references:
            parts.append("--references")
        if args.regex:
            parts.append("--regex")
        if args.search:
            parts.append("--search " + json.dumps(args.search, ensure_ascii=False))
        if parts or args.search:
            items = inspect_corpus.select(data, args.search or "", args.regex, ids,
                                          args.references)
            flag = " ".join(parts)
        else:
            items = [dict(source_id=sid, path=src["path"],
                          lines=len(src["segments"]), years=src["years"], dois=src["dois"])
                     for sid, src in (data.get("sources") or {}).items()]
            flag = ""
    page = paginate_items(items, offset=args.offset, limit=args.limit, max_chars=cap,
                          cursor=args.cursor, cmd_prefix=(cmd_base + " " + flag).strip())
    return page["rendered"]


_core_build_parser = hs.build_parser
_core_handle_inspect = hs._handle_inspect
hs._append_trace = _s2_append_trace
hs.discover_output_contract = _s2_contract
hs.bootstrap_outputs = _s2_bootstrap
hs.emit_skeletons = _s2_emit_skeletons
hs.scaffold_draft = _s2_scaffold_draft
hs.build_parser = _s2_build_parser
hs._handle_inspect = _s2_inspect


def _run_script(ctx, name, args, acc, env=None):
    cmd = [sys.executable, "-B", str(SCRIPTS / (name + ".py")), *map(str, args)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240, env=env)
    if proc.returncode != 0:
        detail = (proc.stdout or proc.stderr).strip()
        acc.add(name.upper() + "_FAILED", detail[:600] or f"{name} exited {proc.returncode}",
                path="$." + name,
                fix_hint="Read the stage diagnostics in $W, fix every reported blocker, then resume.")
    return proc


def _merge_stage_errors(acc, path, code):
    obj = read(path, {}) or {}
    details = obj.get("error_details")
    if isinstance(details, list) and details:
        for item in details:
            if isinstance(item, dict):
                acc.add(item.get("code", code), item.get("message", ""),
                        path=item.get("path", "$"), fix_hint=item.get("fix_hint", ""))
        return
    for message in obj.get("blocking_issues") or []:
        acc.add(code, str(message)[:300], path="$",
                fix_hint="Fix the reported blocker and resume from this step.")


def _io_args(ctx):
    return ["--input", ctx.input_dir, "--work", ctx.work_dir, "--output", ctx.output_dir]


def s2_inventory(ctx, acc):
    _run_script(ctx, "corpus_digest", _io_args(ctx), acc)
    data = read(ctx.work_dir / "corpus_digest.json", {}) or {}
    sources = data.get("sources") or {}
    inv = dict(
        case_id=data.get("case_id"),
        assets=[dict(asset_id=f"A{i:03d}", path=src["path"], relpath=src["path"],
                     role="document", sha256=src["sha256"], issues=[])
                for i, src in enumerate(sources.values(), 1)],
        tables=[], faults=list(data.get("blocking_issues") or []),
        schema_alignment_candidates=[])
    write_json(ctx.work_dir / "data_inventory.json", inv)
    asset_by_sid = {sid: f"A{i:03d}" for i, sid in enumerate(sources, 1)}
    write_json_records(ctx.work_dir / "rule_chunks.json", [
        dict(asset_id=asset_by_sid[sid], anchor=row["anchor"], text=row["text"],
             role="document", in_references=row["in_references"])
        for sid, src in sources.items() for row in src["segments"]])
    if acc.has_errors:
        _merge_stage_errors(acc, ctx.work_dir / "corpus_digest.json", "INVENTORY_BLOCKED")
    return inv


def s2_plan_schema(ctx):
    return read(SCHEMAS / "research_plan.schema.json")


def s2_payload_schema(ctx):
    return read(SCHEMAS / "evidence_payload.schema.json")


def s2_plan_prefill(ctx):
    data = read(ctx.work_dir / "corpus_digest.json", {}) or {}
    return dict(record_source_map={r["record_id"]: r["source_id"]
                                   for r in data.get("records") or []})


def s2_plan_validate(ctx, plan, acc):
    hits = has_placeholder_guard(plan)
    acc.check(not hits, "PLACEHOLDER_IN_PLAN",
              f"Plan contains banned placeholder tokens: {hits[:5]}", path="$.plan",
              fix_hint="Replace TODO/TBD/FIXME with real analysis of this corpus.")
    for field in ("question", "scope", "inclusion", "exclusion"):
        acc.check(not has_placeholder(plan.get(field)), "PLAN_PLACEHOLDER",
                  f"{field}: placeholder text, write real content", path="$." + field,
                  fix_hint="Fill $W/plan_skeleton.json from skeleton_hints.json previews.")
    acc.extend_from_schema_errors(validate_details(plan, s2_plan_schema(ctx)),
                                  prefix_code="PLAN_SCHEMA_INVALID")
    if acc.has_errors:
        return dict(plan_valid=False)
    write(ctx.work_dir / "research_plan.json", plan)
    _run_script(ctx, "plan_orchestrator", _io_args(ctx) + ["--json-errors"], acc)
    if acc.has_errors:
        _merge_stage_errors(acc, ctx.work_dir / "plan.json", "PLAN_BLOCKED")
        return dict(plan_valid=False)
    write_json(ctx.work_dir / "plan_locked.json", plan)
    return dict(plan_valid=True, locked_path="plan_locked.json")


def s2_execute(ctx, plan, acc, resume_from=None, stdlib_only=False):
    env = dict(os.environ)
    if stdlib_only:
        env["S2_STDLIB_ONLY"] = "1"
    plan_state = read(ctx.work_dir / "plan.json", {}) or {}
    if not plan_state or plan_state.get("blocking_issues"):
        acc.add("EXECUTE_STATE_MISSING", "plan.json missing or blocked; searches not executed",
                path="$.plan", fix_hint="Run `plan --work $W --plan $W/plan.json` first.")
        return dict(executed=False)
    summary = dict(executed=True, waves=plan_state.get("waves") or [],
                   requested=plan_state.get("requested", 0),
                   searches=plan_state.get("executed", 0),
                   deduplicated=plan_state.get("deduplicated", 0))
    payload_path = ctx.work_dir / "evidence_payload.json"
    payload = read(payload_path, {}) or {}
    if any(row.get("decision") for row in payload.get("screening") or []):
        _run_script(ctx, "evidence_auditor",
                    _io_args(ctx) + ["--payload", payload_path, "--json-errors"], acc, env=env)
        review = read(ctx.work_dir / "audit.json", {}) or {}
        if acc.has_errors:
            _merge_stage_errors(acc, ctx.work_dir / "audit.json", "EXECUTE_BLOCKED")
            return dict(executed=False)
        summary["verified"] = len(review.get("verified") or [])
        summary["screening"] = len(review.get("matrix") or [])
    write_json(ctx.work_dir / "execution_results.json", summary)
    return summary


def s2_reconcile(ctx, payload, acc):
    hits = has_placeholder_guard(payload)
    acc.check(not hits, "PLACEHOLDER_IN_PAYLOAD",
              f"Payload contains banned placeholder tokens: {hits[:5]}", path="$.payload",
              fix_hint="Replace markers with verified decisions, anchors and verbatim quotes.")
    acc.check("{{" not in json.dumps(payload, ensure_ascii=False), "UNFILLED_SKELETON",
              "Payload still contains {{...}} skeleton tags", path="$.payload",
              fix_hint="Fill every {{...}} tag from skeleton_hints.json previews.")
    acc.extend_from_schema_errors(validate_details(payload, s2_payload_schema(ctx)),
                                  prefix_code="PAYLOAD_SCHEMA_INVALID")
    if acc.has_errors:
        return dict(reconciled=False)
    write(ctx.work_dir / "evidence_payload.json", payload)
    _run_script(ctx, "evidence_auditor",
                _io_args(ctx) + ["--payload", ctx.work_dir / "evidence_payload.json",
                                 "--json-errors"], acc)
    review = read(ctx.work_dir / "audit.json", {}) or {}
    if acc.has_errors:
        _merge_stage_errors(acc, ctx.work_dir / "audit.json", "RECONCILE_BLOCKED")
        return dict(reconciled=False)
    write_json(ctx.work_dir / "reconciled_metrics.json", dict(
        verified=review.get("verified") or [],
        matrix_rows=len(review.get("matrix") or []), blocking_issues=[]))
    return dict(reconciled=True, verified=len(review.get("verified") or []),
                claims=len(payload.get("claims") or []))


def s2_compile(ctx, acc):
    _run_script(ctx, "contract_compiler",
                _io_args(ctx) + ["--append-missing-claims", "--scaffold-draft"], acc)
    if acc.has_errors:
        _merge_stage_errors(acc, ctx.work_dir / "candidate.json", "COMPILE_BLOCKED")
    return dict(result="result.json", report="report.md", brief="final_reply_brief.md")


def s2_audit(ctx, acc):
    _run_script(ctx, "consistency_auditor", _io_args(ctx) + ["--json-errors"], acc)
    gate = read(ctx.work_dir / "gate_report.json", {}) or {}
    if acc.has_errors:
        _merge_stage_errors(acc, ctx.work_dir / "gate_report.json", "AUDIT_BLOCKED")
    return dict(gate_status=gate.get("status", "partial"),
                gates_passed=sum(v == "pass" for v in (gate.get("gates") or {}).values()))


def build_adapter():
    return PipelineAdapter(
        name="deep-research-evidence-synthesis",
        skill_dir=SKILL_ROOT,
        entry_script="scripts/skill_runner.py",
        inventory_fn=s2_inventory,
        plan_schema_fn=s2_plan_schema,
        payload_schema_fn=s2_payload_schema,
        plan_prefill_fn=s2_plan_prefill,
        plan_validate_fn=s2_plan_validate,
        execute_fn=s2_execute,
        reconcile_fn=s2_reconcile,
        compile_fn=s2_compile,
        audit_fn=s2_audit)


def main(argv=None):
    return run_cli(build_adapter(), argv)


if __name__ == "__main__":
    raise SystemExit(main())
