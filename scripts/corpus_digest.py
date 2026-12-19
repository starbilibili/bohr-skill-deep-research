"""Inventory real files first. Keep source identity distinct from screening units."""
import re
from common import (parser, run, read, write, extract, segments, sha, issues,
                    fingerprint, contract, unique, dumps, schema_valid_partial,
                    compile_final_reply_brief)

SUPPORTED = ".pdf .md .txt .json .jsonl .yaml .yml .csv .tsv .html .xml .bib .ris .rst .tex".split()
AUTO_KEYS = {"case_id", "status", "sources", "subquestions", "searches",
             "prospective_protocol", "evidence_matrix", "claims", "conflicts",
             "gaps", "uncertainty", "change_records", "main_result"}


def empty_shell(spec, depth=0):
    if depth > 8 or not isinstance(spec, dict):
        return ""
    if spec.get("type") == "object" or "properties" in spec:
        return {k: empty_shell(v, depth + 1)
                for k, v in (spec.get("properties") or {}).items()}
    return ""


def skeletons(data, schema):
    plan = dict(question="", scope="", inclusion="", exclusion="",
                subquestions=[dict(id="Q1", question="", target="", depends_on=[],
                                   queries=[], stop="")],
                prospective_protocol=[dict(database="", query="", window="",
                                           stop="", executed=False)],
                _skeleton_guide=dict(
                    note="Fill every empty string with real analysis of this corpus; keep no template text.",
                    record_source_map={r["record_id"]: r["source_id"] for r in data["records"]},
                    anchor_format="source_id:p<page>:l<line>, both 1-based"))
    values = {}
    props = schema.get("properties") or {}
    for key in schema.get("required") or []:
        spec = props.get(key)
        if key not in AUTO_KEYS and isinstance(spec, dict) and (
                spec.get("type") == "object" or "properties" in spec):
            values[key] = empty_shell(spec)
    payload = dict(
        screening=[dict(record_id=r["record_id"], decision="", reason="",
                        anchor="", quote="") for r in data["records"]],
        claims=[dict(id="C01", subquestion="", text="", kind="", strength="",
                     rationale="", boundary="",
                     citations=[dict(record_id="", anchor="", quote="")])],
        conflicts=[], gaps=[], no_conflict_reason="", no_gap_reason="",
        synthesis="", uncertainty=[], change_records=[], contract_values=values,
        _skeleton_guide=dict(
            note="Only record_id values are prefilled. Write real decisions, anchors and verbatim quotes.",
            record_source_map={r["record_id"]: r["source_id"] for r in data["records"]},
            metadata_conflicts=data["conflicts"],
            enums=dict(decision=["include", "exclude", "duplicate", "uncertain"],
                       kind=["fact", "inference", "unknown"],
                       strength=["low", "moderate", "high"])))
    return plan, payload


def inventory(case, names):
    result = []
    for name, value in case.items():
        if name not in names:
            continue
        if isinstance(value, dict):
            value = [dict(v, _key=k) if isinstance(v, dict) else {"path": v, "_key": k}
                     for k, v in value.items()]
        if isinstance(value, list):
            result.extend(x if isinstance(x, dict) else {"path": str(x)} for x in value)
    return result


def skeleton_hints(data, schema):
    """Real corpus previews, record map, conflicts and contract summary for skeleton filling."""
    props = schema.get("properties") or {} if isinstance(schema, dict) else {}
    required = schema.get("required") or [] if isinstance(schema, dict) else []
    previews = {}
    for sid, src in data["sources"].items():
        body = [r for r in src["segments"] if not r["in_references"]]
        previews[sid] = [dict(anchor=r["anchor"], text=r["text"][:140]) for r in body[:2]]
    return dict(
        case_id=data["case_id"],
        sources=[dict(source_id=sid, path=src["path"], lines=len(src["segments"]),
                      years=src["years"], dois=src["dois"], preview=previews[sid])
                 for sid, src in data["sources"].items()],
        record_source_map={r["record_id"]: r["source_id"] for r in data["records"]},
        records=[dict(record_id=r["record_id"], source_id=r["source_id"])
                 for r in data["records"]],
        metadata_conflicts=data["conflicts"],
        required_contract_fields=sorted(required),
        extra_required_contract_fields=sorted(set(required) - AUTO_KEYS),
        enum_hints={k: v["enum"] for k, v in props.items()
                    if isinstance(v, dict) and isinstance(v.get("enum"), list)},
        contract_summary=dict(required=list(required),
                              additionalProperties=schema.get("additionalProperties", True)
                              if isinstance(schema, dict) else True),
        plan_item_schemas=dict(
            subquestion_item=dict(id="Q1", question="", target="", depends_on=[],
                                  queries=[], stop=""),
            protocol_item=dict(database="", query="", window="", stop="", executed=False)),
        payload_item_schemas=dict(
            screening_item=dict(record_id="R01", decision="", reason="", anchor="", quote=""),
            claim_item=dict(id="C01", subquestion="", text="", kind="", strength="",
                            rationale="", boundary="",
                            citations=[dict(record_id="", anchor="", quote="")]),
            conflict_item=dict(id="CF01", left="", right="", difference="", explanation="",
                               adjudication="", residual=""),
            gap_item=dict(id="G01", subquestion="", query="",
                          exclusion=dict(record_id="", anchor="", quote=""),
                          missing="", next_test="", boundary="")),
        enums=dict(decision=["include", "exclude", "duplicate", "uncertain"],
                   kind=["fact", "inference", "unknown"],
                   strength=["low", "moderate", "high"]),
        workflow_note=("Do NOT read $S/scripts/*.py source files. Fill $W/plan_skeleton.json "
                       "and $W/payload_skeleton.json from these hints, then run "
                       "skill_runner.py plan -> execute -> reconcile -> compile -> audit."))


def metadata(rows):
    body = "\n".join(x["text"] for x in rows if not x["in_references"])
    return dict(years=unique(re.findall(r"\b(?:19|20)\d{2}\b", body)),
                dois=unique(m.rstrip(".,;)") for m in re.findall(r"10\.\d{4,9}/[-._;()/:\w]+", body, re.I)))


def main(a, log):
    root = a.input.resolve()
    case = read(root / "case.json", {})
    cid = case.get("case_id", case.get("id", root.name))
    notes, errors, sources, records, conflicts = [], [], {}, [], []
    schema = contract(case.get("output_contract"), notes)

    def write_partial(stage, error_list, note_list, source_list):
        obj = schema_valid_partial(cid, schema, source_list,
                                 error_list + note_list + ["Synthesis pending"],
                                 [stage])
        write(target, obj)
        required = schema.get("required") or [] if isinstance(schema, dict) else []
        computed = {"case_id", "status", "sources", "uncertainty", "change_records"}
        write(a.work / "partial_diagnostics.json", dict(
            case_id=cid, stage=stage, status="partial", sources=source_list,
            uncomputed_required_fields=[k for k in required if k not in computed],
            bootstrap_only=True,
            **issues(error_list, note_list)))
        write(a.output / "final_reply_brief.md", compile_final_reply_brief(
            status="partial", deliverables=["result.json"],
            findings=[f"{stage}: {len(source_list)} sources indexed; evidence synthesis pending."],
            warnings_or_gaps=(error_list + note_list)[:3],
            next_cmd='python3 -B "$S/scripts/skill_runner.py" status --work "$W"'))
        return obj

    target = a.output / "result.json"
    early = None
    if not ((a.work / "candidate.json").exists() and target.exists()) and (
            a.bootstrap or not target.exists()):
        early = write_partial("Started inventory", [], ["Inventory pending"], [])
    declared = inventory(case, {"sources", "materials", "documents", "papers", "files",
                                "studies", "articles", "items", "corpus"})
    entries = inventory(case, {"records", "literature_records", "screening_records"})

    def material_path(row):
        name = next((row[k] for k in ("path", "file", "file_path", "filename", "source_path")
                     if row.get(k)), "")
        return str(name).removeprefix("/input/").removeprefix("./")

    paths = {}
    for row in declared + entries:
        name = material_path(row)
        if name:
            paths.setdefault(name, row)

    def add(sid, name, body, backend, digest):
        sid = re.sub(r"[^\w.-]", "_", str(sid))
        if sid in sources:
            original = sid
            base = f"{sid}_{digest[:8]}"
            sid = base
            suffix = 2
            while sid in sources:
                sid = f"{base}_{suffix}"
                suffix += 1
            notes.append(f"Ambiguous source ID {original} for {name}, assigned {sid}")
        rows = list(segments(sid, body))
        if not rows:
            errors.append(f"{name}: material unavailable or unreadable")
        sources[sid] = dict(source_id=sid, path=name, backend=backend, sha256=digest,
                            segments=rows, **metadata(rows))
        return sid

    for path in sorted(root.rglob("*")):
        name = str(path.relative_to(root))
        if name in ("case.json", "task.md") or path.is_dir():
            continue
        if path.is_symlink() or root not in path.resolve().parents:
            notes.append("Skipped link " + name)
            continue
        if path.suffix.lower() not in SUPPORTED or path.name.startswith("."):
            (errors if name in paths else notes).append("Skipped attachment " + name)
            continue
        row = paths.get(name, paths.get(path.name, {}))
        sid = row.get("source_id") or row.get("_key") or row.get("id") or path.stem
        try:
            body, backend = extract(path, log)
            digest = sha(path.read_bytes())
            if backend == "gb18030":
                notes.append(name + ": decoded GB18030, visually verify")
        except (OSError, ValueError) as exc:
            errors.append(f"{name}: {exc}")
            body, backend, digest = "", "failed", ""
        add(sid, name, body, backend, digest)

    paths_by_name = {src["path"]: sid for sid, src in sources.items()}

    def resolve(row):
        sid = str(row.get("source_id") or row.get("source") or row.get("_key") or row.get("id") or "")
        name = material_path(row)
        if name in paths_by_name:
            return paths_by_name[name]
        if sid in sources:
            return sid
        candidates = [k for k, src in sources.items()
                      if name and name in (src["path"], src["path"].split("/")[-1])]
        return candidates[0] if len(candidates) == 1 else sid

    embedded = {}
    for i, row in enumerate(declared + entries, 1):
        sid = resolve(row) or row.get("record_id") or f"embedded{i}"
        body = row.get("full_text") or row.get("text") or row.get("content") or row.get("abstract")
        if body and sid not in sources:
            embedded[id(row)] = add(sid, "case.json#" + str(sid), str(body), "embedded", fingerprint(row))
        elif row in declared and sid not in sources and not body:
            errors.append("Missing declared material " + str(sid))

    # In a single-list manifest each declaration is also a screening record.
    entries = entries or declared
    for i, row in enumerate(entries, 1):
        sid = embedded.get(id(row)) or resolve(row)
        rid = str(row.get("record_id") or row.get("id") or row.get("_key") or f"R{i:02d}")
        records.append(dict(record_id=rid, source_id=sid, metadata=row))
        if sid not in sources:
            errors.append(f"{rid}: unresolved source {sid}")
            continue
        source = sources[sid]
        for field in ("year", "doi"):
            values = source[field+"s"]
            label = row.get(field)
            if label and values and str(label).lower() not in [v.lower() for v in values]:
                conflicts.append(dict(record_id=rid, field=field, label=label, body_candidates=values))
    seen = {r["source_id"] for r in records}
    for sid in sources.keys():
        if sid not in seen:
            records.append(dict(record_id="R_"+sid, source_id=sid, metadata={}))
    if not sources:
        errors.append("No source material")
    if len({r["record_id"] for r in records}) != len(records):
        errors.append("Duplicate record IDs")
    notes.extend("Verify metadata against body: " + str(x) for x in conflicts)
    task = root / "task.md"
    data = dict(case_id=cid, case_sha256=fingerprint(case), schema=schema, sources=sources,
                task_sha256=sha(task.read_bytes()) if task.is_file() else None,
                records=records, conflicts=conflicts, **issues(errors, notes))
    write(a.work / "corpus_digest.json", data)
    summary = [f"# {cid} · {len(sources)} sources / {len(records)} records",
               *[f"- {k} {v['path']} ({len(v['segments'])} lines) {v['years']} {v['dois']}"
                 for k, v in sources.items()],
               *[r["record_id"]+" → "+r["source_id"] for r in records],
               "## Blocking", *errors, "## Review", *notes, "## Contract", dumps(schema)]
    write(a.work / "corpus_summary.md", "\n".join(summary)+"\n")
    plan_skeleton, payload_skeleton = skeletons(data, schema)
    write(a.work / "research_plan_skeleton.json", plan_skeleton)
    write(a.work / "evidence_payload_skeleton.json", payload_skeleton)
    write(a.work / "skeleton_hints.json", skeleton_hints(data, schema))
    if early is not None and read(target) == early:
        write_partial("Inventory complete", errors, notes, list(sources))
    return dict(sources=len(sources), records=len(records), digest=fingerprint(data),
                skeletons=["research_plan_skeleton.json", "evidence_payload_skeleton.json"],
                **issues(errors, notes)), 2 if errors else 0


if __name__ == "__main__":
    p = parser(__doc__)
    p.add_argument("--emit-skeleton", action="store_true")
    p.add_argument("--bootstrap", action="store_true")
    p.add_argument("--max-chars", type=int, default=3200)
    raise SystemExit(run(main, p.parse_args()))
