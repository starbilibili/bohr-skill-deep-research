"""Return exact reading-order segments with stable anchors."""
import re
from common import (parser, run, read, fingerprint, dumps, paginate_items,
                    HARD_MAX_CHARS)
from harness_core.bounded_io import decode_cursor, encode_cursor


def select(data, search="", regex=False, sources=None, refs=False):
    matcher = re.compile(search if regex else re.escape(search), re.I)
    return [dict(row, source_id=k) for k, src in data["sources"].items()
            if sources is None or k in sources for row in src["segments"]
            if (refs or not row["in_references"]) and matcher.search(row["text"])]


def page_window(rows, a, flag):
    """Size a page with Card A paginate_items, then keep whole JSON rows."""
    offset = decode_cursor(a.cursor) if a.cursor else a.offset
    offset = offset if offset is not None else a.offset
    cap = a.max_chars if a.max_chars and a.max_chars > 0 else HARD_MAX_CHARS
    page = paginate_items(rows, offset=offset, limit=a.limit, max_chars=cap,
                          cmd_prefix=f"python3 -B inspect_corpus.py {flag}")
    kept = rows[page["offset"]:page["offset"] + page["shown"]]
    return page, kept, offset, cap


def shrink(result, kept, key, offset, cap, flag):
    while kept and len(dumps(dict(result, **{key: kept}))) > cap:
        kept = kept[:-1]
    result[key] = kept
    next_offset = offset + len(kept)
    if next_offset < result["total"]:
        result["truncated"] = True
        result["next_offset"] = next_offset
        result["next_cursor"] = encode_cursor(next_offset)
        result["next_cmd"] = (f"python3 -B inspect_corpus.py {flag} "
                              f"--offset {next_offset} --limit 60 --max-chars {cap}")
    return result


def summary(a):
    path = a.work / "corpus_summary.md"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    page, kept, offset, cap = page_window(lines, a, "--summary")
    result = dict(mode="summary", offset=offset, lines=kept, total=len(lines))
    while kept and len(dumps(result)) > cap:
        kept = kept[:-1]
        result["lines"] = kept
    next_offset = offset + len(kept)
    more = next_offset < len(lines)
    result["has_more"] = more
    if more:
        result["next_offset"] = next_offset
        result["next_cursor"] = encode_cursor(next_offset)
        result["next_cmd"] = (f"python3 -B inspect_corpus.py --summary "
                              f"--offset {next_offset} --max-chars {cap}")
    return result


def main(a, log):
    data = read(a.work / "corpus_digest.json")
    if a.summary:
        return summary(a), 0
    if a.conflicts:
        rows = data["conflicts"]
        page, kept, offset, cap = page_window(rows, a, "--conflicts")
        if not page["truncated"] and len(dumps(rows)) <= cap:
            return rows, 0
        result = dict(total=len(rows), matches=kept)
        return shrink(result, kept, "matches", offset, cap, "--conflicts"), 0
    ids = set(data["sources"])
    if a.source:
        ids &= set(a.source)
    if a.record:
        ids &= {r["source_id"] for r in data["records"] if r["record_id"] in a.record}
    if a.subquestion:
        plan = read(a.work / "plan.json")
        ids &= set(plan["hits"][a.subquestion])
    rows = select(data, a.search, a.regex, ids, a.references)
    parts = []
    for value in a.source or []:
        parts.append("--source " + value)
    for value in a.record or []:
        parts.append("--record " + value)
    if a.subquestion:
        parts.append("--subquestion " + a.subquestion)
    if a.references:
        parts.append("--references")
    if a.regex:
        parts.append("--regex")
    if a.search:
        parts.append("--search " + dumps(a.search))
    flag = " ".join(parts) or "--search ''"
    page, kept, offset, cap = page_window(rows, a, flag)
    result = dict(digest=fingerprint(data), total=len(rows), matches=kept)
    result = shrink(result, kept, "matches", offset, cap, flag)
    return result, 0


if __name__ == "__main__":
    p = parser(__doc__)
    for key in ("source", "record"):
        p.add_argument("--"+key, action="append")
    for key in ("regex", "references", "conflicts", "summary"):
        p.add_argument("--"+key, action="store_true")
    p.add_argument("--subquestion")
    p.add_argument("--search", default="")
    p.add_argument("--cursor")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--limit", type=int, default=60)
    p.add_argument("--max-chars", type=int, default=3200)
    raise SystemExit(run(main, p.parse_args()))
