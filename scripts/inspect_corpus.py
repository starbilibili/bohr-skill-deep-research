"""Return exact reading-order segments with stable anchors."""
import re
from common import parser, run, read, fingerprint, dumps


def select(data, search="", regex=False, sources=None, refs=False):
    matcher = re.compile(search if regex else re.escape(search), re.I)
    return [dict(row, source_id=k) for k, src in data["sources"].items()
            if sources is None or k in sources for row in src["segments"]
            if (refs or not row["in_references"]) and matcher.search(row["text"])]


def bounded_rows(rows, offset, limit, max_chars):
    kept = []
    if not max_chars or max_chars <= 0:
        return rows[offset:offset+limit], False
    budget = max_chars - 200
    for row in rows[offset:offset+limit]:
        if len(dumps(kept + [row])) > budget:
            return kept, True
        kept.append(row)
    return kept, False


def summary(a):
    path = a.work / "corpus_summary.md"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    window = lines[a.offset:a.offset+a.limit]
    kept, used = [], 0
    budget = (a.max_chars - 300) if a.max_chars and a.max_chars > 0 else None
    for line in window:
        if budget is not None and used + len(line) + 4 > budget:
            break
        kept.append(line)
        used += len(line) + 4
    next_offset = a.offset + len(kept)
    more = next_offset < len(lines)
    result = dict(mode="summary", offset=a.offset, lines=kept, total=len(lines),
                  has_more=more)
    if more:
        result["next_offset"] = next_offset
        result["next_cmd"] = f"inspect_corpus.py --summary --offset {next_offset} --max-chars 3500"
    return result


def main(a, log):
    data = read(a.work / "corpus_digest.json")
    if a.summary:
        return summary(a), 0
    if a.conflicts:
        rows = data["conflicts"]
        if not a.max_chars or a.max_chars <= 0 or len(dumps(rows)) <= a.max_chars:
            return rows, 0
        kept, _ = bounded_rows(rows, a.offset, a.limit, a.max_chars)
        return kept, 0
    ids = set(data["sources"])
    if a.source:
        ids &= set(a.source)
    if a.record:
        ids &= {r["source_id"] for r in data["records"] if r["record_id"] in a.record}
    if a.subquestion:
        plan = read(a.work / "plan.json")
        ids &= set(plan["hits"][a.subquestion])
    rows = select(data, a.search, a.regex, ids, a.references)
    kept, truncated = bounded_rows(rows, a.offset, a.limit, a.max_chars)
    result = dict(digest=fingerprint(data), total=len(rows), matches=kept)
    if truncated:
        result["truncated"] = True
        result["next_offset"] = a.offset + len(kept)
    return result, 0


if __name__ == "__main__":
    p = parser(__doc__)
    for key in ("source", "record"):
        p.add_argument("--"+key, action="append")
    for key in ("regex", "references", "conflicts", "summary"):
        p.add_argument("--"+key, action="store_true")
    p.add_argument("--subquestion")
    p.add_argument("--search", default="")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--limit", type=int, default=60)
    p.add_argument("--max-chars", type=int, default=3500)
    raise SystemExit(run(main, p.parse_args()))
