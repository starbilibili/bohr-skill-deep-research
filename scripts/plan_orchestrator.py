"""Validate dependencies and execute each literal corpus query once per scope."""
from common import parser, run, read, write, issues, unique, fingerprint, dumps
from inspect_corpus import select


def waves(nodes):
    graph = {n["id"]: set(n.get("depends_on") or []) for n in nodes}
    if len(graph) != len(nodes) or not nodes:
        raise ValueError("Need unique nonempty question IDs")
    for k, deps in graph.items():
        if deps - graph.keys():
            raise ValueError(f"{k}: unknown dependencies {sorted(deps - graph.keys())}")
    result, done = [], set()
    while graph:
        ready = sorted(k for k, deps in graph.items() if deps <= done)
        if not ready:
            raise ValueError("DAG cycle: " + ", ".join(graph))
        result.append(ready)
        done.update(ready)
        for k in ready:
            del graph[k]
    return result


def main(a, log):
    data = read(a.work / "corpus_digest.json")
    digest = fingerprint(data)
    raw = read(a.plan or a.work / "research_plan.json")
    nodes = raw["subquestions"]
    order = waves(nodes)
    notes, errors = [], []
    for field in ("question", "scope", "inclusion", "exclusion"):
        if not raw.get(field):
            errors.append("Missing " + field)
    by_id = {n["id"]: n for n in nodes}
    cache, hits, requests = {}, {}, 0
    for wave, group in enumerate(order, 1):
        for q in group:
            n = by_id[q]
            n["wave"] = wave
            if not all(n.get(k) for k in ("question", "target", "stop", "queries")):
                errors.append(q + ": incomplete allocation")
            n["depends_on"] = n.get("depends_on") or []
            scope = sorted(set(n.get("sources") or data["sources"]))
            if "sources" in n:
                n["sources"] = scope
            if set(scope) - data["sources"].keys():
                errors.append(q + ": unknown scope")
            hits[q] = []
            for term in n["queries"]:
                term = term.strip()
                if not term:
                    errors.append(q + ": empty query")
                    continue
                requests += 1
                key = (term.lower(), tuple(scope))
                if key not in cache:
                    rows = select(data, term, sources=scope)
                    item = dict(query=term, scope=scope, executed=True, consumers=[],
                                matches=[r["anchor"] for r in rows],
                                sources=unique(r["source_id"] for r in rows))
                    cache[key] = item
                    log.log("corpus_search", dumps(item["matches"]).encode(),
                            params=dict(query=term, scope=scope, wave=wave), count=len(rows),
                            input_sha256=digest)
                cache[key]["consumers"].append(q)
                hits[q] = unique(hits[q]+cache[key]["sources"])
            if not hits[q]:
                notes.append(q + ": zero hits, review synonyms and scope")
    protocol = raw.get("prospective_protocol") or []
    if isinstance(protocol, dict):
        protocol = [protocol]
    for item in protocol:
        if item.get("executed"):
            notes.append("Reset prospective executed flag")
        item["executed"] = False
    schedule = [dict(label=f"wave {i}" + (" parallel" if len(group) > 1 else ""),
                     questions=group) for i, group in enumerate(order, 1)]
    plan = dict(raw, schedule=schedule, prospective_protocol=protocol, hits=hits, waves=order,
                searches=list(cache.values()), requested=requests, executed=len(cache),
                deduplicated=requests-len(cache), digest=digest, **issues(errors, notes))
    write(a.work / "plan.json", plan)
    return {k: plan[k] for k in ("waves", "schedule", "hits", "requested", "executed", "deduplicated",
                                 "blocking_issues", "advisory_issues")}, 2 if errors else 0


if __name__ == "__main__":
    p = parser(__doc__)
    p.add_argument("--plan", type=str)
    raise SystemExit(run(main, p.parse_args()))
