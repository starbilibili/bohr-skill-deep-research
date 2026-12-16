"""Return exact reading-order segments with stable anchors."""
import re
from common import parser, run, read, fingerprint


def select(data, search="", regex=False, sources=None, refs=False):
    matcher = re.compile(search if regex else re.escape(search), re.I)
    return [dict(row, source_id=k) for k, src in data["sources"].items()
            if sources is None or k in sources for row in src["segments"]
            if (refs or not row["in_references"]) and matcher.search(row["text"])]


def main(a, log):
    data = read(a.work / "corpus_digest.json")
    if a.conflicts:
        return data["conflicts"], 0
    ids = set(data["sources"])
    if a.source:
        ids &= set(a.source)
    if a.record:
        ids &= {r["source_id"] for r in data["records"] if r["record_id"] in a.record}
    if a.subquestion:
        plan = read(a.work / "plan.json")
        ids &= set(plan["hits"][a.subquestion])
    rows = select(data, a.search, a.regex, ids, a.references)
    return dict(digest=fingerprint(data), total=len(rows),
                matches=rows[a.offset:a.offset+a.limit]), 0


if __name__ == "__main__":
    p = parser(__doc__)
    for key in ("source", "record"):
        p.add_argument("--"+key, action="append")
    for key in ("regex", "references", "conflicts"):
        p.add_argument("--"+key, action="store_true")
    p.add_argument("--subquestion")
    p.add_argument("--search", default="")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--limit", type=int, default=60)
    raise SystemExit(run(main, p.parse_args()))
