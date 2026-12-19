"""Build a full candidate, export editable artifacts and publish pending review."""
import copy
import csv
import io
import re
from collections import Counter
from pathlib import Path
from common import (ANCHOR, parser, read, write, run, validate, issues, compact, dumps,
                    fingerprint, unique, downgrade, set_status, prune_closed,
                    compile_final_reply_brief, md_bullets, md_table)

RESULT_MAX_BYTES = 72_000
RESULT_TARGET_BYTES = 68_500
OUTPUT_MAX_FILES = 200
INDEX_DIR_NAME = "_index"
INDEX_FULL_NAME = "result_full.json"
INDEX_REL_PATH = f"{INDEX_DIR_NAME}/{INDEX_FULL_NAME}"
PROTECTED_KEYS = {"case_id", "status", "question", "uncertainty", "conflicts", "gaps"}
from harness_core.bounded_io import fmt_scalar
from evidence_auditor import claim_line, DECISIONS, STRENGTHS


def cell(v):
    return fmt_scalar(v)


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
    if cap:
        rows = [[cell(v)[:cap - 1] + "…" if len(cell(v)) > cap else v for v in values]
                for values in rows]
    return ["", "### "+title, *md_table(fields, rows).splitlines()]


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
              *md_bullets(cell(x) for x in (payload.get("uncertainty") or [])+notes).splitlines(),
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
    if english:
        denominator = (f"Denominator: {len(sources)} sources/{len(matrix)} records "
                       f"(include {decisions['include']}/exclude {decisions['exclude']}/"
                       f"duplicate {decisions['duplicate']}/uncertain {decisions['uncertain']}) · "
                       f"queries {requested}→{executed}")
    else:
        denominator = (f"分母: {len(sources)}源/{len(matrix)}记录 "
                       f"(纳入{decisions['include']}/排除{decisions['exclude']}/"
                       f"重复{decisions['duplicate']}/待定{decisions['uncertain']}) · "
                       f"检索去重 {requested}→{executed}")
    findings = [denominator, label("结论: ", "Main result: ") + cell(main)]
    conflicts = p.get("conflicts") or []
    if conflicts:
        c = conflicts[0]
        findings.append(f"{c['id']}: {c.get('difference', '')} → {c.get('adjudication', '')}")
    elif p.get("no_conflict_reason"):
        findings.append(label("无冲突: ", "No conflict: ") + p["no_conflict_reason"])
    gaps = p.get("gaps") or []
    if gaps:
        g = gaps[0]
        anchor = (g.get("exclusion") or {}).get("anchor", "")
        findings.append(f"{g['id']}: {g.get('missing', '')} "
                        f"({label('排除', 'excluded')} {anchor}) → {g.get('next_test', '')}")
    elif p.get("no_gap_reason"):
        findings.append(label("无空白: ", "No gap: ") + p["no_gap_reason"])
    verified = [c for c in p.get("claims") or [] if c["id"] in (audit.get("verified") or [])]
    for c in verified[:4]:
        first = (c.get("citations") or [{}])[0].get("anchor", "")
        findings.append(f"[{c['id']}] {c['text']} [{first}]")
    warnings = [label("局限: ", "Limit: ") + cell(item)
                for item in (p.get("uncertainty") or [])[:2]]
    next_cmd = ""
    if status != "complete" and failures:
        warnings.append(label("阻塞: ", "Blocking: ") + str(failures[0]))
        next_cmd = 'python3 -B "$S/scripts/skill_runner.py" status --work "$W"'
    success = str(status).lower() in (
        "complete", "completed", "ok", "success", "succeeded", "done", "passed", "完成", "已完成")
    brief = compile_final_reply_brief(
        status="complete" if success else "partial",
        deliverables=["result.json", "report.md", "evidence_matrix.csv",
                      "subquestion_trace.csv", "tool_trace.json", "gate_report.json"],
        findings=findings, warnings_or_gaps=warnings, next_cmd=next_cmd)
    return compact(brief)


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




def _json_bytes(obj):
    return len((dumps(obj) + "\n").encode("utf-8"))


def _max_stage_bytes(cand, schema):
    cur = _json_bytes(cand)
    pending = cand.copy()
    set_status(pending, schema, partial=True)
    complete = cand.copy()
    set_status(complete, schema, partial=False)
    return max(cur, _json_bytes(pending), _json_bytes(complete))


def _schema_accepts(cand, schema, baseline_errs):
    errs = validate(cand, schema, [])
    if not baseline_errs:
        return not errs
    return len(errs) <= len(baseline_errs) and set(errs) <= set(baseline_errs)


def _try_set(cand, key, value, schema, baseline_errs):
    had = key in cand
    old = cand.get(key)
    cand[key] = value
    if _schema_accepts(cand, schema, baseline_errs):
        return True
    if had:
        cand[key] = old
    else:
        cand.pop(key, None)
    return False


def _try_del(cand, key, schema, baseline_errs):
    required = set(schema.get("required") or []) if isinstance(schema, dict) else set()
    if key not in cand or key in PROTECTED_KEYS or key in required:
        return False
    old = cand.pop(key)
    if _schema_accepts(cand, schema, baseline_errs):
        return True
    cand[key] = old
    return False


def _trim_text(text, cap):
    if not isinstance(text, str) or len(text) <= cap:
        return text
    if cap <= 1:
        return text[:max(1, cap)]
    cut = text[:cap - 1]
    for sep in ("。", "\n", ". ", "；", "; ", " "):
        pos = cut.rfind(sep)
        if pos >= cap // 2:
            cut = cut[:pos + (1 if sep in ("。", "；") else 0)]
            break
    out = cut.rstrip() + "…"
    return out if out else text[:cap]


def _slim_source(src, minimal=False):
    if not isinstance(src, dict):
        return _trim_text(src, 120) if isinstance(src, str) and minimal else src
    if minimal:
        out = {k: src[k] for k in ("source_id", "path") if k in src}
        if out:
            return out
        return {k: (_trim_text(v, 80) if isinstance(v, str) else v) for k, v in list(src.items())[:3]}
    out = {}
    for k in ("source_id", "path", "backend"):
        if k in src:
            out[k] = src[k]
    if isinstance(src.get("sha256"), str):
        out["sha256"] = src["sha256"][:16]
    if isinstance(src.get("years"), list) and src["years"]:
        out["years"] = src["years"][:3]
    if isinstance(src.get("dois"), list) and src["dois"]:
        out["dois"] = src["dois"][:2]
    return out or dict(src)


def _slim_source_preserve_keys(src):
    if not isinstance(src, dict):
        return src
    out = {}
    for k, v in src.items():
        if isinstance(v, list):
            out[k] = v[:3]
        elif isinstance(v, str) and k != "sha256" and len(v) > 120:
            out[k] = _trim_text(v, 120)
        else:
            out[k] = v
    return out


def _apply_slim_sources(cand, schema, baseline_errs, minimal=False):
    srcs = cand.get("sources")
    if not isinstance(srcs, list) or not srcs:
        return
    if _try_set(cand, "sources", [_slim_source(s, minimal=minimal) for s in srcs], schema, baseline_errs):
        return
    if not minimal:
        _try_set(cand, "sources", [_slim_source_preserve_keys(s) for s in srcs], schema, baseline_errs)


def _slim_search(item, str_cap=120, list_cap=8, keep_scope=False):
    if not isinstance(item, dict):
        return item
    out = {}
    if "query" in item:
        out["query"] = _trim_text(item["query"], str_cap)
    if "executed" in item:
        out["executed"] = item["executed"]
    if isinstance(item.get("consumers"), list):
        out["consumers"] = list(item["consumers"])[:list_cap]
    if keep_scope and isinstance(item.get("scope"), list):
        out["scope"] = list(item["scope"])[:list_cap]
    if isinstance(item.get("matches"), list):
        out["match_count"] = len(item["matches"])
        out["matches"] = list(item["matches"])[:list_cap]
    if isinstance(item.get("sources"), list):
        out["source_count"] = len(item["sources"])
        out["sources"] = list(item["sources"])[:list_cap]
    return out or dict(item)


def _slim_subquestion(item, q_cap=200, text_cap=140, query_cap=6, keep_sources=False):
    if not isinstance(item, dict):
        return item
    out = {}
    for k in ("id", "wave", "depends_on"):
        if k in item:
            out[k] = item[k]
    if "question" in item:
        out["question"] = _trim_text(item["question"], q_cap)
    for k in ("target", "stop"):
        if k in item:
            out[k] = _trim_text(item[k], text_cap)
    if isinstance(item.get("queries"), list):
        out["queries"] = [_trim_text(q, 80) for q in item["queries"][:query_cap]]
    if keep_sources and isinstance(item.get("sources"), list):
        out["sources"] = list(item["sources"])[:8]
    return out or dict(item)


def _slim_matrix_row(row, quote_cap=220, text_cap=200):
    if not isinstance(row, dict):
        return row
    out = dict(row)
    if isinstance(out.get("quote"), str):
        out["quote"] = _trim_text(out["quote"], quote_cap)
    for k in ("reason", "finding", "design", "population", "outcome", "bias"):
        if isinstance(out.get(k), str):
            out[k] = _trim_text(out[k], text_cap)
    if isinstance(out.get("claims"), list) and len(out["claims"]) > 8:
        out["claims"] = list(out["claims"])[:8]
    return out


def _slim_claim(c, text_cap=260, detail_cap=200, quote_cap=160, cite_cap=2):
    if not isinstance(c, dict):
        return c
    out = dict(c)
    if isinstance(out.get("text"), str):
        out["text"] = _trim_text(out["text"], text_cap)
    for k in ("rationale", "boundary", "independence"):
        if isinstance(out.get(k), str):
            out[k] = _trim_text(out[k], detail_cap)
    if isinstance(out.get("citations"), list) and out["citations"]:
        cites = []
        for ref in out["citations"][:cite_cap]:
            if isinstance(ref, dict):
                r = dict(ref)
                if isinstance(r.get("quote"), str):
                    r["quote"] = _trim_text(r["quote"], quote_cap)
                cites.append(r)
            else:
                cites.append(ref)
        out["citations"] = cites
    return out


def _apply_item_slimmer(cand, key, items, fn, schema, baseline_errs):
    if not isinstance(items, list) or not items:
        return
    if _try_set(cand, key, [fn(x) for x in items], schema, baseline_errs):
        return
    cur = copy.deepcopy(items)
    if all(isinstance(x, dict) for x in cur):
        sample_keys = unique(k for x in cur for k in x)
        for fld in sample_keys:
            trial = copy.deepcopy(cur)
            for orig, row in zip(items, trial):
                slimmed = fn(orig)
                if isinstance(slimmed, dict) and fld in slimmed:
                    row[fld] = slimmed[fld]
            if _try_set(cand, key, trial, schema, baseline_errs):
                cur = trial


def _slim_main_result(cand, schema, baseline_errs, cap=2400):
    text = cand.get("main_result")
    if not isinstance(text, str) or len(text) <= cap:
        return
    suffix = f"\n[Full result archived at {INDEX_REL_PATH}]"
    budget = max(80, cap - len(suffix))
    trimmed = _trim_text(text, budget) + (suffix if cap >= 240 else "")
    if not _try_set(cand, "main_result", trimmed, schema, baseline_errs):
        _try_set(cand, "main_result", _trim_text(text, cap), schema, baseline_errs)


def _score_matrix(row, idx):
    if not isinstance(row, dict):
        return (0, 0, -idx)
    dec = {"include": 4, "uncertain": 3, "exclude": 2, "duplicate": 1}.get(row.get("decision"), 0)
    has_claims = 1 if row.get("claims") else 0
    return (dec, has_claims, -idx)


def _score_claim(c, idx):
    if not isinstance(c, dict):
        return (0, 0, 0, -idx)
    st = {"high": 3, "moderate": 2, "low": 1}.get(c.get("strength"), 0)
    kd = {"fact": 3, "inference": 2, "unknown": 1}.get(c.get("kind"), 0)
    cites = len(c.get("citations") or [])
    return (st, kd, cites, -idx)


def _score_search(s, idx):
    if not isinstance(s, dict):
        return (0, 0, -idx)
    mc = s.get("match_count", len(s.get("matches") or []))
    cc = len(s.get("consumers") or [])
    return (mc, cc, -idx)


def _score_subquestion(q, idx):
    if not isinstance(q, dict):
        return (-99, 0, -idx)
    wave = q.get("wave") if isinstance(q.get("wave"), int) else 99
    return (-wave, len(q.get("queries") or []), -idx)


def _topk_preserving_order(items, k, score_fn):
    if k >= len(items):
        return list(items)
    if k <= 0:
        return []
    ranked = sorted(range(len(items)), key=lambda i: score_fn(items[i], i), reverse=True)
    return [items[i] for i in sorted(ranked[:k])]


def _min_schema_k(cand, key, items, score_fn, schema, baseline_errs):
    if not isinstance(items, list) or not items:
        return 0
    had = key in cand
    old = cand.get(key)
    lo, hi, best = 0, len(items), len(items)
    while lo <= hi:
        mid = (lo + hi) // 2
        cand[key] = _topk_preserving_order(items, mid, score_fn)
        if _schema_accepts(cand, schema, baseline_errs):
            best = mid
            hi = mid - 1
        else:
            lo = mid + 1
    if had:
        cand[key] = old
    else:
        cand.pop(key, None)
    return best


def _pack_topk_arrays(cand, pools, floors, score_fns, schema, baseline_errs, target_bytes):
    trial = cand.copy()
    for key, items in pools.items():
        trial[key] = _topk_preserving_order(items, floors[key], score_fns[key])
    if not _schema_accepts(trial, schema, baseline_errs) or _max_stage_bytes(trial, schema) > target_bytes:
        return False
    lo, hi, best_trial = 0, 1000, trial
    while lo <= hi:
        mid = (lo + hi) // 2
        t = cand.copy()
        for key, items in pools.items():
            k = max(floors[key], min(len(items), (len(items) * mid + 999) // 1000))
            t[key] = _topk_preserving_order(items, k, score_fns[key])
        if _schema_accepts(t, schema, baseline_errs) and _max_stage_bytes(t, schema) <= target_bytes:
            best_trial = t
            lo = mid + 1
        else:
            hi = mid - 1
    cand.update(best_trial)
    return True


def _shrink_generic_value(val, cap=120, list_cap=5):
    if isinstance(val, str):
        return _trim_text(val, cap)
    if isinstance(val, list):
        return [_shrink_generic_value(x, cap=max(40, cap // 2), list_cap=max(2, list_cap // 2))
                for x in val[:list_cap]]
    if isinstance(val, dict):
        return {k: (v if k == "id" else _shrink_generic_value(v, cap=max(40, cap // 2), list_cap=max(2, list_cap // 2)))
                for k, v in list(val.items())[:12]}
    return val


def _attach_index_pointer(cand, orig_counts, full_bytes, schema, baseline_errs):
    kept_counts = {k: len(cand[k]) for k in orig_counts if isinstance(cand.get(k), list)}
    summary_parts = [f"{k} {kept_counts[k]}/{orig_counts[k]}"
                     for k in ("sources", "evidence_matrix", "claims", "searches", "subquestions")
                     if k in kept_counts]
    summary_str = ", ".join(summary_parts)
    note_msg = (f"Compacted result from {full_bytes} B to <={RESULT_MAX_BYTES} B; "
                f"full uncompacted output saved at {INDEX_REL_PATH} ({summary_str}).")
    if isinstance(cand.get("uncertainty"), list):
        existing = [x for x in cand["uncertainty"] if INDEX_REL_PATH not in str(x)]
        new_unc = existing + [note_msg]
        if _try_set(cand, "uncertainty", new_unc, schema, baseline_errs):
            if _max_stage_bytes(cand, schema) > RESULT_MAX_BYTES:
                cand["uncertainty"] = existing
    meta = {
        "full_result_path": INDEX_REL_PATH,
        "original_bytes": full_bytes,
        "budget_bytes": RESULT_MAX_BYTES,
        "summary": {k: {"kept": kept_counts[k], "total": orig_counts[k]} for k in kept_counts},
    }
    if _try_set(cand, "_result_index", meta, schema, baseline_errs):
        if _max_stage_bytes(cand, schema) > RESULT_MAX_BYTES:
            compact_meta = {"full_result_path": INDEX_REL_PATH, "original_bytes": full_bytes}
            if not _try_set(cand, "_result_index", compact_meta, schema, baseline_errs) or (
                    _max_stage_bytes(cand, schema) > RESULT_MAX_BYTES):
                cand.pop("_result_index", None)


def _enforce_result_budget(obj, schema, existing_failures=()):
    if _max_stage_bytes(obj, schema) <= RESULT_MAX_BYTES:
        return obj, False, None
    full_obj = copy.deepcopy(obj)
    full_bytes = _json_bytes(full_obj)
    cand = copy.deepcopy(obj)
    baseline_errs = validate(obj, schema, [])
    orig_counts = {
        k: len(full_obj[k])
        for k in ("sources", "evidence_matrix", "claims", "searches", "subquestions", "conflicts", "gaps")
        if isinstance(full_obj.get(k), list)
    }

    # Tier 1: Lightweight source index metadata (keep all source entries first)
    _apply_slim_sources(cand, schema, baseline_errs, minimal=False)

    # Tier 2: Slim searches (drop bloated scope list) & subquestions
    if _max_stage_bytes(cand, schema) > RESULT_TARGET_BYTES:
        if isinstance(cand.get("searches"), list):
            if not _try_set(cand, "searches", [_slim_search(s) for s in cand["searches"]],
                            schema, baseline_errs):
                _try_set(cand, "searches", [_slim_search(s, keep_scope=True) for s in cand["searches"]],
                         schema, baseline_errs)
        if isinstance(cand.get("subquestions"), list):
            if not _try_set(cand, "subquestions", [_slim_subquestion(q) for q in cand["subquestions"]],
                            schema, baseline_errs):
                _try_set(cand, "subquestions",
                         [_slim_subquestion(q, keep_sources=True) for q in cand["subquestions"]],
                         schema, baseline_errs)

    # Tier 3: Keep core conclusion excerpt of main_result
    if _max_stage_bytes(cand, schema) > RESULT_TARGET_BYTES:
        _slim_main_result(cand, schema, baseline_errs, cap=2400)

    # Tier 4: Gently bound verbose strings inside evidence_matrix & claims
    if _max_stage_bytes(cand, schema) > RESULT_TARGET_BYTES:
        if isinstance(cand.get("evidence_matrix"), list):
            _apply_item_slimmer(cand, "evidence_matrix", cand["evidence_matrix"],
                                lambda r: _slim_matrix_row(r, quote_cap=220, text_cap=200),
                                schema, baseline_errs)
        if isinstance(cand.get("claims"), list):
            _apply_item_slimmer(cand, "claims", cand["claims"],
                                lambda c: _slim_claim(c, text_cap=260, detail_cap=200, quote_cap=160, cite_cap=2),
                                schema, baseline_errs)

    # Tier 5: High-priority Top-K packing via binary search (keeping max items under target)
    pack_target = RESULT_TARGET_BYTES - 900
    score_fns = {
        "searches": _score_search,
        "subquestions": _score_subquestion,
        "evidence_matrix": _score_matrix,
        "claims": _score_claim,
    }
    if _max_stage_bytes(cand, schema) > pack_target:
        pools = {k: list(cand[k]) for k in score_fns if isinstance(cand.get(k), list) and cand[k]}
        if pools:
            min_k = {k: _min_schema_k(cand, k, pools[k], score_fns[k], schema, baseline_errs) for k in pools}
            pref_k = {
                k: max(min_k[k], min(len(pools[k]), 5 if k in ("evidence_matrix", "claims") else 3))
                for k in pools
            }
            if not _pack_topk_arrays(cand, pools, pref_k, score_fns, schema, baseline_errs, pack_target):
                _pack_topk_arrays(cand, pools, min_k, score_fns, schema, baseline_errs, pack_target)

    # Tier 6: Deep tightening for extreme payloads or strict minItems contracts
    for (m_cap, q_cap, t_cap) in ((1200, 120, 120), (600, 72, 72), (240, 36, 40)):
        if _max_stage_bytes(cand, schema) <= pack_target:
            break
        _slim_main_result(cand, schema, baseline_errs, cap=m_cap)
        if isinstance(cand.get("evidence_matrix"), list):
            _apply_item_slimmer(cand, "evidence_matrix", cand["evidence_matrix"],
                                lambda r, qc=q_cap, tc=t_cap: _slim_matrix_row(r, quote_cap=qc, text_cap=tc),
                                schema, baseline_errs)
        if isinstance(cand.get("claims"), list):
            _apply_item_slimmer(cand, "claims", cand["claims"],
                                lambda c, qc=q_cap, tc=t_cap: _slim_claim(
                                    c, text_cap=max(80, tc + 20), detail_cap=tc, quote_cap=qc, cite_cap=1),
                                schema, baseline_errs)
        pools = {k: list(cand[k]) for k in score_fns if isinstance(cand.get(k), list) and cand[k]}
        if pools and _max_stage_bytes(cand, schema) > pack_target:
            min_k = {k: _min_schema_k(cand, k, pools[k], score_fns[k], schema, baseline_errs) for k in pools}
            if not _pack_topk_arrays(cand, pools, min_k, score_fns, schema, baseline_errs, pack_target) and (
                    (m_cap, q_cap, t_cap) == (240, 36, 40)):
                for k in pools:
                    _try_set(cand, k, _topk_preserving_order(pools[k], min_k[k], score_fns[k]),
                             schema, baseline_errs)

    if _max_stage_bytes(cand, schema) > pack_target:
        _apply_slim_sources(cand, schema, baseline_errs, minimal=True)
        if isinstance(cand.get("sources"), list) and len(cand["sources"]) > 1 and _max_stage_bytes(cand, schema) > pack_target:
            kept_rids = {r.get("record_id") for r in cand.get("evidence_matrix") or [] if isinstance(r, dict)}
            kept_sids = {r.get("source_id") for r in cand.get("evidence_matrix") or [] if isinstance(r, dict) and r.get("source_id")}
            for c in cand.get("claims") or []:
                if isinstance(c, dict):
                    for ref in c.get("citations") or []:
                        if isinstance(ref, dict) and ref.get("record_id"):
                            kept_rids.add(ref["record_id"])
            src_score = lambda s, i: (
                1 if isinstance(s, dict) and s.get("source_id") and (
                    s.get("source_id") in kept_sids or any(str(s["source_id"]) in str(r) for r in kept_rids)
                ) else 0,
                -i,
            )
            min_sk = _min_schema_k(cand, "sources", cand["sources"], src_score, schema, baseline_errs)
            _pack_topk_arrays(cand, {"sources": list(cand["sources"])}, {"sources": min_sk},
                              {"sources": src_score}, schema, baseline_errs, pack_target)

    if _max_stage_bytes(cand, schema) > pack_target:
        for key in list(cand):
            if key in PROTECTED_KEYS or key in ("sources", "evidence_matrix", "claims", "searches", "subquestions", "main_result"):
                continue
            if _max_stage_bytes(cand, schema) <= pack_target:
                break
            _try_set(cand, key, _shrink_generic_value(cand[key], cap=100, list_cap=5), schema, baseline_errs)
            if _max_stage_bytes(cand, schema) > pack_target:
                _try_del(cand, key, schema, baseline_errs)

    _attach_index_pointer(cand, orig_counts, full_bytes, schema, baseline_errs)

    for key, s_fn in (("evidence_matrix", _score_matrix), ("claims", _score_claim),
                      ("searches", _score_search), ("subquestions", _score_subquestion),
                      ("sources", lambda s, i: (-i,)),
                      ("conflicts", lambda c, i: (-i,)), ("gaps", lambda g, i: (-i,))):
        if not isinstance(cand.get(key), list) or not cand[key]:
            continue
        if _max_stage_bytes(cand, schema) <= RESULT_MAX_BYTES:
            break
        if key in ("conflicts", "gaps"):
            shrunk = [_shrink_generic_value(x, cap=80, list_cap=3) for x in cand[key]]
            if shrunk != cand[key] and _try_set(cand, key, shrunk, schema, baseline_errs):
                if _max_stage_bytes(cand, schema) <= RESULT_MAX_BYTES:
                    break
        mk = _min_schema_k(cand, key, cand[key], s_fn, schema, baseline_errs)
        while len(cand[key]) > mk and _max_stage_bytes(cand, schema) > RESULT_MAX_BYTES:
            cur_len = len(cand[key])
            nxt_len = max(mk, min(cur_len - 1, int(cur_len * 0.85)))
            nxt = _topk_preserving_order(cand[key], nxt_len, s_fn)
            if not _try_set(cand, key, nxt, schema, baseline_errs):
                break

    if isinstance(cand.get("uncertainty"), list) and len(cand["uncertainty"]) > 1 and _max_stage_bytes(cand, schema) > RESULT_MAX_BYTES:
        head_ptr = [x for x in cand["uncertainty"] if INDEX_REL_PATH in str(x)][:1]
        tail_items = [_trim_text(str(x), 140) for x in cand["uncertainty"] if INDEX_REL_PATH not in str(x)]
        for keep in range(len(tail_items), -1, -1):
            trial_u = tail_items[:keep] + head_ptr
            if trial_u and _try_set(cand, "uncertainty", trial_u, schema, baseline_errs):
                if _max_stage_bytes(cand, schema) <= RESULT_MAX_BYTES:
                    break

    return cand, True, dict(original_bytes=full_bytes, compacted_bytes=_json_bytes(cand), full_obj=full_obj)


def _write_output_index_full(output_dir, full_obj):
    index_dir = output_dir / INDEX_DIR_NAME
    full_path = index_dir / INDEX_FULL_NAME
    existing_files = [p for p in output_dir.rglob("*") if p.is_file()]
    if not full_path.is_file() and len(existing_files) >= OUTPUT_MAX_FILES:
        return False
    index_dir.mkdir(parents=True, exist_ok=True)
    write(full_path, full_obj)
    return True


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
    obj = prune_closed(obj, schema, schema)
    failures += validate(obj, schema, notes)
    notes = unique(notes)
    if isinstance(obj.get("uncertainty"), list) and "uncertainty" not in values:
        obj["uncertainty"] = (p.get("uncertainty") or [])+notes
        failures += validate(obj, schema, notes)
    obj, compacted, budget_meta = _enforce_result_budget(obj, schema, failures)
    if compacted:
        orig_b = budget_meta["original_bytes"]
        comp_b = budget_meta["compacted_bytes"]
        notes = unique(notes + [
            f"Compacted result.json from {orig_b} B to {comp_b} B; "
            f"full output saved at {INDEX_REL_PATH}."
        ])
    report = render(data, plan, audit, body, unique(notes), english)
    brief = make_brief(obj, data, plan, audit, failures, notes, english, status="partial")
    out = dict(result=obj, brief=brief, english=english, report=report, matrix=csv_text(audit["matrix"]),
               questions=csv_text(trace_rows(plan, p)), audit_sha256=fingerprint(audit),
               **issues(failures, notes))
    if compacted:
        out["result_full"] = budget_meta["full_obj"]
    return out


def publish(a, candidate, failures, schema, pending=False, ctx=None):
    obj = copy.deepcopy(candidate["result"])
    if failures:
        downgrade(obj, failures, schema)
    elif pending:
        set_status(obj, schema, partial=True)
    full_obj = candidate.get("result_full")
    if _json_bytes(obj) > RESULT_MAX_BYTES:
        if full_obj is None:
            full_obj = copy.deepcopy(obj)
        obj, _, _ = _enforce_result_budget(obj, schema, failures)
    if full_obj is not None:
        _write_output_index_full(a.output, full_obj)
    else:
        stale = a.output / INDEX_DIR_NAME / INDEX_FULL_NAME
        if stale.is_file():
            stale.unlink()
            try:
                stale.parent.rmdir()
            except OSError:
                pass
    write(a.output / "result.json", obj)
    status = "partial" if failures or pending else "complete"
    if ctx:
        brief = make_brief(obj, ctx["data"], ctx["plan"], ctx["audit"], failures,
                           candidate.get("advisory_issues") or [],
                           candidate.get("english", False),
                           status=status)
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
    p.add_argument("--max-chars", type=int, default=3200)
    raise SystemExit(run(main, p.parse_args()))
