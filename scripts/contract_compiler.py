"""Build a full candidate, export editable artifacts and publish pending review."""
import csv
import io
import json
import re
from collections import Counter
from pathlib import Path
from common import (ANCHOR, parser, read, write, run, validate, issues, compact, fingerprint,
                    unique, downgrade, set_status)
from evidence_auditor import claim_line, DECISIONS, STRENGTHS


def cell(v):
    return json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)


def csv_text(rows):
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=unique(k for r in rows for k in r))
    writer.writeheader()
    for row in rows:
        writer.writerow({k: compact(cell(v).replace("\n", " ")) for k, v in row.items()})
    return buf.getvalue()


def trace_rows(plan, payload):
    return [dict(id=q["id"], question=q["question"], wave=q["wave"],
                 depends_on=q.get("depends_on") or [], target=q["target"], queries=q["queries"],
                 hits=plan["hits"][q["id"]], stop=q["stop"],
                 claims=[c["id"] for c in payload["claims"] if c["subquestion"] == q["id"]])
            for q in plan["subquestions"]]


def linked(body, c):
    visible = ANCHOR.findall(claim_line(c))
    return any(f"[{c['id']}]" in line and c["text"] in line and
               set(visible) <= set(ANCHOR.findall(line)) for line in body.splitlines())


def table(title, fields, rows):
    def line(values):
        return "| " + " | ".join(cell(v).replace("|", "\\|").replace("\n", " ")
                                  for v in values) + " |"
    return ["", "### "+title, line(fields), line(["---"]*len(fields)), *map(line, rows)]


def render(plan, audit, body, notes, english):
    def label(zh, en):
        return en if english else zh

    payload = audit["payload"]
    qs = trace_rows(plan, payload)
    lines = [body, "", label("## 范围与筛选", "## Scope and screening"), cell(plan["scope"]),
             label("- 纳入 ", "- Include ") + cell(plan["inclusion"]), label("- 排除 ", "- Exclude ") + cell(plan["exclusion"]),
             "", label("## 证据判断", "## Evidence judgments")]
    for c in payload["claims"]:
        lines.append(f"- {c['id']} · {c['subquestion']} · {c['kind']} / {c['strength']} · "
                     f"{c['rationale']} · {c['boundary']}")
        for r in c["citations"]:
            end = "–" + r["end_anchor"] if r.get("end_anchor") else ""
            lines.append(f"  - {r['record_id']} {r['anchor']}{end} “{r.get('quote') or ''}”")
    for title, key, empty in ((label("冲突裁决", "Conflicting evidence"), "conflicts", "no_conflict_reason"),
                              (label("排除与空白", "Exclusions and gaps"), "gaps", "no_gap_reason")):
        lines.extend(["", "## "+title])
        for row in payload.get(key) or []:
            lines.append("- " + " · ".join(f"{k} {cell(v)}" for k, v in row.items()))
        if not payload.get(key):
            lines.append(payload.get(empty) or label("未报告", "Unreported"))
    lines.extend(["", label("## 不确定性", "## Uncertainty"), *["- "+cell(x) for x in payload["uncertainty"]+notes],
                  "", label("## 前瞻检索（未执行）", "## Prospective searches (not run)"), cell(plan.get("prospective_protocol") or []),
                  "", label("## 检索依赖", "## Dependencies"), "```mermaid", "flowchart TD"])
    ids = {q["id"]: "n"+str(i) for i, q in enumerate(qs)}
    for q in qs:
        node_label = re.sub(r'["<>\n]', " ", q["id"]+" "+q["question"])
        lines.append(f'  {ids[q["id"]]}["{node_label}"]')
        lines.extend(f'  {ids[x]} --> {ids[q["id"]]}' for x in q["depends_on"])
    lines.append("```")
    decisions = Counter(x["decision"] for x in audit["matrix"])
    strengths = Counter(x["strength"] for x in payload["claims"])
    lines += table(label("波次与覆盖", "Coverage by wave"), [label("问题", "Question"), label("波次", "Wave"), label("命中源", "Sources"), label("结论数", "Claims")],
                   [(q["id"], q["wave"], len(q["hits"]), len(q["claims"])) for q in qs])
    lines += table(label("实查与复用", "Query reuse"), [label("检索词", "Query"), label("使用问题", "Questions"), label("命中行", "Lines"), label("复用次数", "Reuses")],
                   [(s["query"], s["consumers"], len(s["matches"]), len(s["consumers"])-1)
                    for s in plan["searches"]])
    lines += table(label("筛选流量", "Screening flow"), [label("决策", "Decision"), label("记录数", "Records")], [(k, decisions[k]) for k in DECISIONS])
    lines += table(label("结论强度", "Claim strength"), [label("等级", "Strength"), label("条数", "Count")], [(k, strengths[k]) for k in STRENGTHS])
    return compact("\n".join(lines)+"\n")


def assemble(data, plan, audit, body, append):
    p = audit["payload"]
    failures = [e for stage in (data, plan, audit) for e in stage["blocking_issues"]]
    notes = unique(n for stage in (data, plan, audit) for n in stage["advisory_issues"])
    english = not re.search(r"[一-鿿]", body or plan["question"])
    if append:
        missing = [claim_line(c) for c in p["claims"] if c["id"] in audit["verified"]
                   and not linked(body, c)]
        if missing:
            body += ("\n\n## Claim links\n" if english else "\n\n## 逐句核验\n") + "\n".join(missing)
    schema = data["schema"]
    defaults = dict(case_id=data["case_id"], question=plan["question"],
                    main_result=p.get("synthesis", body), sources=[
                        {k: v for k, v in src.items() if k != "segments"}
                        for src in data["sources"].values()],
                    subquestions=plan["subquestions"], searches=plan["searches"],
                    prospective_protocol=plan.get("prospective_protocol") or [], evidence_matrix=audit["matrix"],
                    claims=p["claims"], conflicts=p.get("conflicts") or [], gaps=p.get("gaps") or [],
                    uncertainty=p["uncertainty"]+notes, change_records=p.get("change_records",
                    ["Indexed corpus", "Executed plan", "Audited quotations", "Compiled artifacts"]))
    props, required = schema.get("properties", {}), schema.get("required", [])
    closed = schema.get("additionalProperties") is False
    obj = {k: v for k, v in defaults.items() if not closed or k in props}
    values = p.get("contract_values") or {}
    obj.update(values)
    obj["case_id"] = data["case_id"]
    set_status(obj, schema)
    for key in required:
        shape = props.get(key, {})
        if key not in obj and (shape.get("nullable") or "null" in (shape.get("type") or [])):
            obj[key] = None
            notes.append(key + ": missing value explicitly nullable")
    for key in list(obj):
        if key not in required and key in props and key not in values and (
                validate(obj[key], props[key], [], key)) and key not in ("status", "case_id"):
            notes.append(key + ": omitted incompatible optional default")
            del obj[key]
    failures += validate(obj, schema, notes)
    notes = unique(notes)
    if isinstance(obj.get("uncertainty"), list) and "uncertainty" not in values:
        obj["uncertainty"] = p["uncertainty"]+notes
        failures += validate(obj, schema, notes)
    report = render(plan, audit, body, unique(notes), english)
    links = [f"[{c['id']}] " + c["citations"][0]["anchor"] for c in p["claims"]
             if c["id"] in audit["verified"]]
    brief = [cell(obj.get("main_result") or obj.get("verdict") or defaults["main_result"])[:600],
             ", ".join(links[:12]), *map(cell, p["uncertainty"])]
    return dict(result=obj, brief=brief, report=report, matrix=csv_text(audit["matrix"]),
                questions=csv_text(trace_rows(plan, p)), audit_sha256=fingerprint(audit),
                **issues(failures, notes))


def publish(a, candidate, failures, schema, pending=False):
    obj = candidate["result"].copy()
    if failures:
        downgrade(obj, failures, schema)
    elif pending:
        set_status(obj, schema, partial=True)
    write(a.output / "result.json", obj)
    status = "partial" if failures or pending else "complete"
    summary = [f"# {obj['case_id']} · {status}",
               *candidate["brief"],
               *failures, *candidate["advisory_issues"],
               "report.md · evidence_matrix.csv · subquestion_trace.csv · tool_trace.json"]
    write(a.output / "final_reply_brief.md", compact("\n\n".join(summary)+"\n"))


def main(a, log):
    data, plan, audit = [read(a.work / f) for f in ("corpus_digest.json", "plan.json", "audit.json")]
    path = a.report or a.work / "draft.md"
    body = path.read_text(encoding="utf-8") if path.exists() else ""
    candidate = assemble(data, plan, audit, body, a.append_missing_claims)
    if not body.strip():
        candidate["blocking_issues"].append("Missing report draft")
    write(a.work / "candidate.json", candidate)
    for name, key in (("report.md", "report"), ("evidence_matrix.csv", "matrix"),
                      ("subquestion_trace.csv", "questions")):
        write(a.output / name, candidate[key])
    failures = candidate["blocking_issues"]
    publish(a, candidate, failures, data["schema"], pending=True)
    return issues(failures, candidate["advisory_issues"]), 2 if failures else 0


if __name__ == "__main__":
    p = parser(__doc__)
    p.add_argument("--report", type=Path)
    p.add_argument("--append-missing-claims", action="store_true")
    raise SystemExit(run(main, p.parse_args()))
