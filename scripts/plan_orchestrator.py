"""Validate dependencies and execute each literal corpus query once per scope."""
from common import (parser, run, read, write, issues, unique, fingerprint, dumps,
                    has_placeholder, error_details, ErrorAccumulator)
from inspect_corpus import select


def waves(nodes, acc=None):
    def fail(message):
        if acc is None:
            raise ValueError(message)
        acc.add("PLAN_GRAPH", message, path="$.subquestions",
                fix_hint="Give every subquestion a unique ID and acyclic known depends_on, then rerun.")

    graph = {n["id"]: set(n.get("depends_on") or []) for n in nodes}
    if len(graph) != len(nodes) or not nodes:
        fail("Need unique nonempty question IDs")
        if not nodes:
            return []
    for k, deps in graph.items():
        if deps - graph.keys():
            fail(f"{k}: unknown dependencies {sorted(deps - graph.keys())}")
            graph[k] = deps & graph.keys()
    result, done = [], set()
    while graph:
        ready = sorted(k for k, deps in graph.items() if deps <= done)
        if not ready:
            fail("DAG cycle: " + ", ".join(sorted(graph)))
            break
        result.append(ready)
        done.update(ready)
        for k in ready:
            del graph[k]
    return result


def main(a, log):
    data = read(a.work / "corpus_digest.json")
    digest = fingerprint(data)
    raw = read(a.plan or a.work / "research_plan.json")
    if not isinstance(raw, dict):
        raise ValueError("research_plan.json missing or not an object")
    raw = {k: v for k, v in raw.items() if not str(k).startswith("_")}
    nodes = raw.get("subquestions") or []
    acc = ErrorAccumulator("research_plan")
    order = waves(nodes, acc)
    notes, errors = [], []
    for field in ("question", "scope", "inclusion", "exclusion"):
        if not raw.get(field):
            errors.append("Missing " + field)
        elif has_placeholder(raw[field]):
            errors.append(field + ": placeholder text, write real content")
    if acc.has_errors:
        errors.extend(acc.blocking_issues())
        result = dict(waves=order, **issues(errors, notes))
        if a.json_errors:
            result["error_details"] = acc.errors + error_details(
                [e for e in errors if e not in acc.blocking_issues()],
                "research_plan", "edit research_plan.json, rerun plan_orchestrator.py")
        write(a.work / "plan.json", dict(raw, waves=order, **issues(errors, notes),
                                         error_details=result.get("error_details", [])))
        return result, 2
    by_id = {n["id"]: n for n in nodes}
    cache, hits, requests = {}, {}, 0
    for wave, group in enumerate(order, 1):
        for q in group:
            n = by_id[q]
            n["wave"] = wave
            if not all(n.get(k) for k in ("question", "target", "stop", "queries")):
                errors.append(q + ": incomplete allocation")
            for field in ("question", "target", "stop"):
                if has_placeholder(n.get(field)):
                    errors.append(q + ": placeholder " + field)
            n["depends_on"] = n.get("depends_on") or []
            scope = sorted(set(n.get("sources") or data["sources"]))
            if "sources" in n:
                n["sources"] = scope
            if set(scope) - data["sources"].keys():
                errors.append(q + ": unknown scope")
            hits[q] = []
            for term in n.get("queries") or []:
                if has_placeholder(term):
                    errors.append(q + ": placeholder query")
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
    result = {k: plan[k] for k in ("waves", "schedule", "hits", "requested", "executed",
                                   "deduplicated", "blocking_issues", "advisory_issues")}
    if a.json_errors:
        result["error_details"] = error_details(
            errors, "research_plan", "edit research_plan.json, rerun plan_orchestrator.py")
    return result, 2 if errors else 0


if __name__ == "__main__":
    p = parser(__doc__)
    p.add_argument("--plan", type=str)
    p.add_argument("--json-errors", action="store_true")
    p.add_argument("--max-chars", type=int, default=3200)
    raise SystemExit(run(main, p.parse_args()))
