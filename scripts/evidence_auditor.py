"""Check screening, bounded quotations, conflict structure and synthesis links."""
import re
from common import (parser, run, read, write, issues, fingerprint, quote_in_text, compact,
                    has_placeholder, error_details, ErrorAccumulator)

DECISIONS = ("include", "exclude", "duplicate", "uncertain")
KINDS = ("fact", "inference", "unknown")
STRENGTHS = ("low", "moderate", "high")
VAGUE = {"尚存争议", "存在争议", "有待研究", "更多研究", "未知", "n/a", "controversial", "tbd", "unclear"}


def substantive(value):
    if not isinstance(value, str) or len(value.strip()) < 4:
        return False
    if value.strip(" 。.").lower() in VAGUE or has_placeholder(value):
        return False
    return not re.fullmatch(r"(?i)(?:todo|tbd|placeholder|待填|待补充|占位|xxx+)", value.strip())


def citation_ok(ref, records, sources):
    sid = records.get(ref.get("record_id"))
    if sid not in sources or not (ref.get("quote") or "").strip():
        return False
    rows = sources[sid]["segments"]
    keys = [r["anchor"] for r in rows]
    start = ref.get("anchor")
    end = ref.get("end_anchor") or start
    if start not in keys or end not in keys:
        return False
    lo, hi = keys.index(start), keys.index(end)
    span = rows[lo:hi+1]
    if not span or any(x["in_references"] for x in span):
        return False
    def matches(part):
        return quote_in_text(ref["quote"], "\n".join(x["text"] for x in part))
    return matches(span) and not matches(span[1:]) and not matches(span[:-1])


def claim_line(c):
    links = ", ".join(x["anchor"] + ("–"+x["end_anchor"] if x.get("end_anchor") else "")
                      for x in c.get("citations") or [])
    return compact(f"- [{c['id']}] {c['text']} ({c['kind']}, {c['strength']}) [{links}]")


def audit(data, plan, payload):
    errors, notes = [], []
    records = {r["record_id"]: r["source_id"] for r in data["records"]}
    questions = set(plan["hits"])
    screen, included, verified, reverse = {}, set(), [], {}
    for row in payload.get("screening") or []:
        rid, decision = row["record_id"], row["decision"]
        if rid not in records or rid in screen:
            errors.append("Unknown or repeated screening: " + rid)
        screen[rid] = row
        if decision not in DECISIONS or not substantive(row.get("reason")):
            errors.append(rid + ": decision/reason")
        if decision == "include":
            included.add(rid)
            if not all(row.get(k) for k in ("design", "population", "outcome", "finding", "bias")):
                errors.append(rid + ": incomplete comparison")
        if decision == "duplicate" and (row.get("duplicate_of") == rid or
                                         row.get("duplicate_of") not in records):
            errors.append(rid + ": duplicate target")
        if decision == "uncertain":
            notes.append(rid + ": unresolved screening")
        if decision in ("include", "exclude"):
            if not citation_ok(dict(row, record_id=rid), records, data["sources"]):
                errors.append(rid + ": screening anchor/quote")
    for rid, row in screen.items():
        if row["decision"] == "duplicate" and (
                row.get("duplicate_of") not in screen or
                screen[row["duplicate_of"]]["decision"] == "duplicate"):
            errors.append(rid + ": duplicate reference")
    if records.keys() - screen.keys():
        errors.append("Unscreened: " + str(sorted(records.keys()-screen.keys())))
    if not included:
        errors.append("Zero included records. Withhold synthesis.")
    ids, covered = {}, set()
    for claim in payload.get("claims") or []:
        prev = len(errors)
        cid, q = claim["id"], claim["subquestion"]
        if cid in ids or q not in questions or not re.fullmatch("C[0-9]+", cid):
            errors.append(cid + ": claim ID or question")
        ids[cid] = claim
        if claim["kind"] not in KINDS or claim["strength"] not in STRENGTHS:
            errors.append(cid + ": enum")
        for key in ("text", "rationale", "boundary"):
            if not substantive(claim.get(key)):
                errors.append(cid + ": missing or vague " + key)
        refs = claim.get("citations") or []
        supports = set()
        for ref in refs:
            rid = ref["record_id"]
            if rid not in included or not citation_ok(ref, records, data["sources"]):
                errors.append(cid + ": invalid included anchor/quote " + str(ref))
            else:
                supports.add(records[rid])
                reverse.setdefault(rid, []).append(cid)
        if not supports:
            errors.append(cid + ": unanchored")
        if claim["strength"] == "high" and (len(supports) < 2 or claim["kind"] == "unknown"
                                           or not substantive(claim.get("independence"))):
            errors.append(cid + ": high strength needs independent corroboration")
        if claim["kind"] == "unknown" and claim["strength"] != "low":
            errors.append(cid + ": unknown must be low")
        if prev == len(errors):
            covered.add(q)
            verified.append(cid)
    for rid in included - reverse.keys():
        errors.append(rid + ": included but no linked claim")
    for q in questions - covered:
        errors.append(q + ": no anchored conclusion")
    seen, paired = set(), set()
    for conflict in payload.get("conflicts") or []:
        fid = conflict["id"]
        left, right = conflict.get("left"), conflict.get("right")
        if not re.fullmatch("CF[0-9]+", fid) or fid in seen or left == right or not (
                left in ids and right in ids):
            errors.append(fid + ": require two distinct claims")
        else:
            paired.update([left, right])
            for cid in (left, right):
                if ids[cid]["strength"] == "high" and not substantive(conflict.get("resolution_basis")):
                    errors.append(cid + ": unresolved conflict limits strength")
            if {x["record_id"] for x in ids[left].get("citations") or []} == \
                    {x["record_id"] for x in ids[right].get("citations") or []}:
                errors.append(fid + ": identical evidence sets")
        seen.add(fid)
        for key in ("difference", "explanation", "adjudication", "residual"):
            if not substantive(conflict.get(key)):
                errors.append(fid + ": vague conflict " + key)
    for cid, c in ids.items():
        if re.search("尚存争议|存在争议|controversial", c["text"], re.I) and cid not in paired:
            errors.append(cid + ": isolated controversy")
    if not paired and not substantive(payload.get("no_conflict_reason")):
        errors.append("Explain absence of conflicts")
    for gap in payload.get("gaps") or []:
        gid, q = gap["id"], gap.get("subquestion")
        if not re.fullmatch("G[0-9]+", gid) or gid in seen or q not in questions:
            errors.append(gid + ": gap ID or question")
        seen.add(gid)
        ref = gap.get("exclusion") or {}
        if screen.get(ref.get("record_id"), {}).get("decision") != "exclude" or not citation_ok(
                ref, records, data["sources"]):
            errors.append(gid + ": missing exclusion quote")
        query = (gap.get("query") or "").strip().lower()
        if not any(q in s["consumers"] and s["query"].strip().lower() == query
                   and records.get(ref.get("record_id")) in s["scope"] for s in plan["searches"]):
            errors.append(gid + ": query not executed for this question")
        for key in ("missing", "next_test", "boundary"):
            if not substantive(gap.get(key)):
                errors.append(gid + ": gap " + key)
    if not payload.get("gaps") and not substantive(payload.get("no_gap_reason")):
        errors.append("Explain why no exclusion-based gap can be established")
    if not payload.get("uncertainty") or []:
        errors.append("State uncertainty")
    verified = [cid for cid in verified if not any(e.startswith(cid+":") for e in errors)]
    matrix = [dict({k: v for k, v in row.items() if k != "end_anchor" or v},
                   source_id=records.get(rid), claims=sorted(set(reverse.get(rid, []))))
              for rid, row in screen.items()]
    return dict(verified=verified, matrix=matrix, **issues(errors, notes),
                payload_sha256=fingerprint(payload), plan_sha256=fingerprint(plan),
                digest=fingerprint(data))


def main(a, log):
    data, plan = [read(a.work / f) for f in ("corpus_digest.json", "plan.json")]
    payload = read(a.payload or a.work / "evidence_payload.json") or {}
    report = audit(data, plan, payload)
    report["payload"] = payload
    if a.json_errors:
        acc = ErrorAccumulator("evidence_payload")
        for message in report["blocking_issues"]:
            acc.add("EVIDENCE_BLOCKED", str(message), path="$.evidence_payload",
                    fix_hint="edit evidence_payload.json, rerun evidence_auditor.py")
        report["error_details"] = acc.errors
    write(a.work / "audit.json", report)
    lines = [claim_line(c) for c in payload.get("claims") or [] if c["id"] in report["verified"]]
    write(a.work / "verified_claims_snippet.md", "\n".join(lines)+"\n")
    result = {k: report[k] for k in ("verified", "blocking_issues", "advisory_issues")}
    if a.json_errors:
        result["error_details"] = report["error_details"]
    return result, 2 if report["blocking_issues"] else 0


if __name__ == "__main__":
    p = parser(__doc__)
    p.add_argument("--payload")
    p.add_argument("--json-errors", action="store_true")
    p.add_argument("--max-chars", type=int, default=3200)
    raise SystemExit(run(main, p.parse_args()))
