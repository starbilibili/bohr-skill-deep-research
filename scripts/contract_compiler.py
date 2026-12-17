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
                 claims=[c["id"] for c in payload.get("claims") or [] if c["subquestion"] == q["id"]])
            for q in plan["subquestions"]]


def linked(body, c):
    visible = ANCHOR.findall(claim_line(c))
    return any(f"[{c['id']}]" in line and c["text"] in line and
               set(visible) <= set(ANCHOR.findall(line)) for line in body.splitlines())


def table(title, fields, rows, cap=None):
    def line(values):
        cells = []
        for v in values:
            text = cell(v).replace("|", "\\|").replace("\n", " ")
            if cap and len(text) > cap:
                text = text[:cap - 1] + "…"
            cells.append(text)
        return "| " + " | ".join(cells) + " |"
    return ["", "### "+title, line(fields), line(["---"]*len(fields)), *map(line, rows)]


def render(data, plan, audit, body, notes, english):
    def label(zh, en):
        return en if english else zh

    payload = audit["payload"]
    qs = trace_rows(plan, payload)
    lines = [body, "", label("## 范围与筛选", "## Scope and screening"), cell(plan["scope"]),
             label("- 纳入 ", "- Include ") + cell(plan["inclusion"]), label("- 排除 ", "- Exclude ") + cell(plan["exclusion"]),
             "", label("## 证据判断", "## Evidence judgments")]
    for c in payload.get("claims") or []:
        lines.append(f"- {c['id']} · {c['subquestion']} · {c['kind']} / {c['strength']} · "
                     f"{c['rationale']} · {c['boundary']}")
        for r in c.get("citations") or []:
            end = "–" + r["end_anchor"] if r.get("end_anchor") else ""
            lines.append(f"  - {r['record_id']} {r['anchor']}{end} “{r.get('quote') or ''}”")
    conflicts = payload.get("conflicts") or []
    lines += ["", label("## 冲突裁决", "## Conflicting evidence")]
    if not conflicts:
        lines.append(payload.get("no_conflict_reason") or label("未报告", "Unreported"))
    lines += table(label("冲突配对与裁决", "Conflict pairs and adjudication"),
                   [label("编号", "ID"), label("左证 vs 右证", "Left vs right"),
                    label("核心差异", "Difference"), label("机制解释", "Explanation"),
                    label("裁决与残余", "Adjudication / residual")],
                   [(c["id"], f"{c.get('left', '')} vs {c.get('right', '')}", c.get("difference", ""),
                     c.get("explanation", ""), f"{c.get('adjudication', '')} · {c.get('residual', '')}")
                    for c in conflicts]
                   or [(label("无", "none"), "-", "-", "-", payload.get("no_conflict_reason") or "-")],
                   cap=80)
    gaps = payload.get("gaps") or []
    lines += ["", label("## 排除与空白", "## Exclusions and gaps")]
    if not gaps:
        lines.append(payload.get("no_gap_reason") or label("未报告", "Unreported"))
    lines += ["", label("## 不确定性", "## Uncertainty"),
              *["- "+cell(x) for x in (payload.get("uncertainty") or [])+notes],
              "", label("## 前瞻检索（未执行）", "## Prospective searches (not run)")]
    protocol = plan.get("prospective_protocol") or []
    gap_rows = [(g["id"], g.get("query", ""), (g.get("exclusion") or {}).get("anchor", ""),
                 g.get("missing", "")) for g in gaps]
    gap_rows += [(s.get("database", ""), s.get("query", ""),
                  label("未执行", "not executed") + (f" · {s['window']}" if s.get("window") else ""),
                  s.get("stop", "")) for s in protocol]
    lines += table(label("排除式研究空白与前瞻协议", "Exclusion-based gaps and prospective protocol"),
                   [label("编号/库", "ID / database"), label("范围/查询", "Scope / query"),
                    label("排除锚点/状态", "Exclusion anchor / state"),
                    label("缺失或停止条件", "Missing evidence / stop rule")],
                   gap_rows or [(label("无", "none"), "-", "-", "-")], cap=80)
    lines += ["", label("## 检索依赖", "## Dependencies"), "```mermaid", "flowchart TD"]
    ids = {q["id"]: "n"+str(i) for i, q in enumerate(qs)}
    for q in qs:
        node_label = re.sub(r'["<>\n]', " ", q["id"]+" "+q["question"])
        lines.append(f'  {ids[q["id"]]}["{node_label}"]')
        lines.extend(f'  {ids[x]} --> {ids[q["id"]]}' for x in q["depends_on"])
    lines.append("```")
    decisions = Counter(x["decision"] for x in audit["matrix"])
    strengths = Counter(x["strength"] for x in payload.get("claims") or [])
    lines += table(label("波次与覆盖", "Coverage by wave"), [label("问题", "Question"), label("波次", "Wave"), label("命中源", "Sources"), label("结论数", "Claims")],
                   [(q["id"], q["wave"], len(q["hits"]), len(q["claims"])) for q in qs])
    lines += table(label("实查与复用", "Query reuse"), [label("检索词", "Query"), label("使用问题", "Questions"), label("命中行", "Lines"), label("复用次数", "Reuses")],
                   [(s["query"], s["consumers"], len(s["matches"]), len(s["consumers"])-1)
                    for s in plan["searches"]])
    lines += table(label("筛选流量", "Screening flow"), [label("决策", "Decision"), label("记录数", "Records")], [(k, decisions[k]) for k in DECISIONS])
    lines += table(label("结论强度", "Claim strength"), [label("等级", "Strength"), label("条数", "Count")], [(k, strengths[k]) for k in STRENGTHS])
    lines += table(label("元数据错标核查", "Metadata label audit"),
                   [label("记录", "Record"), label("字段", "Field"),
                    label("标签值", "Label"), label("正文候选", "Body candidates")],
                   [(c["record_id"], c["field"], c["label"], c["body_candidates"])
                    for c in data.get("conflicts") or []]
                   or [(label("无", "none"), "-", "-", "-")], cap=80)
    lines += table(label("证据纳排矩阵摘要", "Screening matrix summary"),
                   [label("记录", "Record"), label("源", "Source"), label("决策", "Decision"),
                    label("研究设计/结局", "Design / outcome"), label("锚点", "Anchor"),
                    label("关联结论", "Claims")],
                   [(r["record_id"], r.get("source_id", ""), r.get("decision", ""),
                     f"{r.get('design') or '-'} / {r.get('outcome') or '-'}",
                     r.get("anchor", ""), r.get("claims") or [])
                    for r in audit.get("matrix") or []], cap=80)
    return compact("\n".join(lines)+"\n")


def trim_lines(lines, limit):
    lines = list(lines)
    while len("\n".join(lines)) > limit:
        claim_idx = [i for i, line in enumerate(lines) if line.startswith("- [")]
        if len(claim_idx) > 1:
            del lines[claim_idx[-1]]
        elif len(lines) > 1:
            lines.pop()
        else:
            break
    text = "\n".join(lines)
    if len(text) > limit:
        text = text[:limit]
        cut = max(text.rfind("。"), text.rfind("；"), text.rfind(". "), text.rfind("; "))
        if cut < limit // 2:
            cut = text.rfind(" ")
        if cut >= limit // 2:
            text = text[:cut + 1].rstrip()
    return text


def make_brief(obj, data, plan, audit, failures, notes, english, status="partial"):
    def label(zh, en):
        return en if english else zh

    p = audit["payload"]
    matrix = audit.get("matrix") or []
    decisions = Counter(x.get("decision") for x in matrix)
    sources = data.get("sources") or {}
    main = obj.get("main_result") or obj.get("verdict") or p.get("synthesis") or ""
    requested, executed = plan.get("requested", 0), plan.get("executed", 0)
    lines = [f"# {obj.get('case_id', data.get('case_id'))} · {status}",
             label("问题: ", "Question: ") + str(plan.get("question") or "")]
    if english:
        lines.append(f"Denominator: {len(sources)} sources/{len(matrix)} records "
                     f"(include {decisions['include']}/exclude {decisions['exclude']}/"
                     f"duplicate {decisions['duplicate']}/uncertain {decisions['uncertain']}) · "
                     f"queries {requested}→{executed}")
    else:
        lines.append(f"分母: {len(sources)}源/{len(matrix)}记录 "
                     f"(纳入{decisions['include']}/排除{decisions['exclude']}/"
                     f"重复{decisions['duplicate']}/待定{decisions['uncertain']}) · "
                     f"检索去重 {requested}→{executed}")
    lines.append(label("结论: ", "Main result: ") + cell(main))
    verified = [c for c in p.get("claims") or [] if c["id"] in (audit.get("verified") or [])]
    for c in verified[:4]:
        first = (c.get("citations") or [{}])[0].get("anchor", "")
        lines.append(f"- [{c['id']}] {c['text']} [{first}]")
    conflicts = p.get("conflicts") or []
    if conflicts:
        c = conflicts[0]
        lines.append(f"{c['id']}: {c.get('difference', '')} → {c.get('adjudication', '')}")
    elif p.get("no_conflict_reason"):
        lines.append(label("无冲突: ", "No conflict: ") + p["no_conflict_reason"])
    gaps = p.get("gaps") or []
    if gaps:
        g = gaps[0]
        anchor = (g.get("exclusion") or {}).get("anchor", "")
        lines.append(f"{g['id']}: {g.get('missing', '')} "
                     f"({label('排除', 'excluded')} {anchor}) → {g.get('next_test', '')}")
    elif p.get("no_gap_reason"):
        lines.append(label("无空白: ", "No gap: ") + p["no_gap_reason"])
    for item in (p.get("uncertainty") or [])[:2]:
        lines.append(label("局限: ", "Limit: ") + cell(item))
    if status != "complete" and failures:
        lines.append(label("阻塞: ", "Blocking: ") + str(failures[0]))
    lines.append(label("产物: ", "Artifacts: ") +
                 "result.json · report.md · evidence_matrix.csv · subquestion_trace.csv · tool_trace.json")
    return trim_lines(lines, 1100)


def scaffold(data, plan, audit):
    p = audit["payload"]
    english = not re.search(r"[一-鿿]", plan.get("question") or "")

    def label(zh, en):
        return en if english else zh

    lines = ["# " + str(plan.get("question") or data.get("case_id", "")),
             "", label("## 结论与适用条件", "## Conclusions and conditions")]
    if p.get("synthesis"):
        lines += [p["synthesis"], ""]
    for c in p.get("claims") or []:
        if c["id"] in (audit.get("verified") or []):
            lines.append(claim_line(c))
    lines += ["", label("## 取证路径", "## Evidence path"),
              label(f"按依赖波次检索 {len(data.get('sources') or {})} 份来源，"
                    f"执行 {plan.get('executed', 0)} 次去重检索；逐条筛选与引句核验见 evidence_matrix.csv。",
                    f"Searched {len(data.get('sources') or {})} sources in dependency waves with "
                    f"{plan.get('executed', 0)} deduplicated queries; see evidence_matrix.csv."),
              "", label("## 可比性与权衡", "## Comparability and trade-offs")]
    for cf in p.get("conflicts") or []:
        lines.append(f"- {cf['id']}: {cf.get('difference', '')} · {cf.get('adjudication', '')}")
    if not p.get("conflicts"):
        lines.append(p.get("no_conflict_reason") or label("未见冲突。", "No conflicts observed."))
    lines += ["", label("## 判断边界与下一步", "## Boundaries and next steps")]
    for g in p.get("gaps") or []:
        lines.append(f"- {g['id']}: {g.get('missing', '')} → {g.get('next_test', '')}")
    if not p.get("gaps"):
        lines.append(p.get("no_gap_reason") or
                     label("暂无可证实的排除式空白。", "No exclusion-based gap established."))
    for item in p.get("uncertainty") or []:
        lines.append("- " + label("局限: ", "Limit: ") + cell(item))
    return "\n".join(lines) + "\n"


def allows_null(shape):
    if not isinstance(shape, dict):
        return False
    if shape.get("nullable") or "null" in (shape.get("type") or []):
        return True
    return any(isinstance(b, dict) and (b.get("type") == "null" or b.get("nullable") is True)
               for key in ("anyOf", "oneOf") for b in shape.get(key) or [])


def assemble(data, plan, audit, body, append):
    p = audit["payload"]
    failures = [e for stage in (data, plan, audit) for e in stage["blocking_issues"]]
    notes = unique(n for stage in (data, plan, audit) for n in stage["advisory_issues"])
    english = not re.search(r"[一-鿿]", body or plan["question"])
    if append:
        missing = [claim_line(c) for c in p.get("claims") or [] if c["id"] in audit["verified"]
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
                    claims=p.get("claims") or [], conflicts=p.get("conflicts") or [], gaps=p.get("gaps") or [],
                    uncertainty=(p.get("uncertainty") or [])+notes, change_records=p.get("change_records",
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
        if key not in obj and allows_null(shape):
            obj[key] = None
            notes.append(key + ": missing value explicitly nullable")
    for key in list(obj):
        if key not in required and key in props and key not in values and (
                validate(obj[key], props[key], [], key, schema)) and key not in ("status", "case_id"):
            notes.append(key + ": omitted incompatible optional default")
            del obj[key]
    failures += validate(obj, schema, notes)
    notes = unique(notes)
    if isinstance(obj.get("uncertainty"), list) and "uncertainty" not in values:
        obj["uncertainty"] = (p.get("uncertainty") or [])+notes
        failures += validate(obj, schema, notes)
    report = render(data, plan, audit, body, unique(notes), english)
    brief = make_brief(obj, data, plan, audit, failures, notes, english, status="partial")
    return dict(result=obj, brief=brief, english=english, report=report, matrix=csv_text(audit["matrix"]),
                questions=csv_text(trace_rows(plan, p)), audit_sha256=fingerprint(audit),
                **issues(failures, notes))


def publish(a, candidate, failures, schema, pending=False, ctx=None):
    obj = candidate["result"].copy()
    if failures:
        downgrade(obj, failures, schema)
    elif pending:
        set_status(obj, schema, partial=True)
    write(a.output / "result.json", obj)
    status = "partial" if failures or pending else "complete"
    if ctx:
        brief = make_brief(obj, ctx["data"], ctx["plan"], ctx["audit"], failures,
                           candidate.get("advisory_issues") or [],
                           candidate.get("english", False),
                           status=obj.get("status") or status)
    else:
        brief = candidate["brief"] if isinstance(candidate["brief"], str) \
            else "\n\n".join(candidate["brief"])
    write(a.output / "final_reply_brief.md", compact(brief) + "\n")


def main(a, log):
    data, plan, audit = [read(a.work / f) for f in ("corpus_digest.json", "plan.json", "audit.json")]
    path = a.report or a.work / "draft.md"
    if a.scaffold_draft and (not path.exists() or not path.read_text(encoding="utf-8").strip()):
        write(path, scaffold(data, plan, audit))
    body = path.read_text(encoding="utf-8") if path.exists() else ""
    candidate = assemble(data, plan, audit, body, a.append_missing_claims)
    if not body.strip():
        candidate["blocking_issues"].append("Missing report draft")
    write(a.work / "candidate.json", candidate)
    for name, key in (("report.md", "report"), ("evidence_matrix.csv", "matrix"),
                      ("subquestion_trace.csv", "questions")):
        write(a.output / name, candidate[key])
    failures = candidate["blocking_issues"]
    publish(a, candidate, failures, data["schema"], pending=True,
            ctx=dict(data=data, plan=plan, audit=audit))
    return issues(failures, candidate["advisory_issues"]), 2 if failures else 0


if __name__ == "__main__":
    p = parser(__doc__)
    p.add_argument("--report", type=Path)
    p.add_argument("--append-missing-claims", action="store_true")
    p.add_argument("--scaffold-draft", action="store_true")
    p.add_argument("--max-chars", type=int, default=3500)
    raise SystemExit(run(main, p.parse_args()))
