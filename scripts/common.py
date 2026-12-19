"""Shared I/O, provenance, contract dialect and reading-order extraction."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unicodedata

from harness_core.bounded_io import (
    BRIEF_MAX_CHARS, BRIEF_MAX_TOKENS, HARD_MAX_CHARS,
    compile_final_reply_brief, estimate_tokens, md_bullets, md_table,
    paginate_items, truncate_text_bounded,
)
from harness_core.bootstrap_skeleton import has_placeholder_guard
from harness_core.common_schema import (
    build_schema_placeholder, deref, property_specs, prune_closed,
    schema_choices, status_of, validate_against_contract, with_status,
)
from harness_core.error_accumulator import AccumulatedValidationError, ErrorAccumulator

SKILL_ROOT = Path(__file__).resolve().parents[1]
FALLBACK_SCHEMA_PATH = SKILL_ROOT / "schemas" / "result_fallback.schema.json"


def read(path, default=None):
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False)


def write(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = obj if isinstance(obj, bytes) else (
        obj if isinstance(obj, str) else dumps(obj) + "\n").encode()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
    os.chmod(f.name, 0o644)
    os.replace(f.name, path)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(obj):
    return sha(dumps(obj).encode())


def parser(description):
    p = argparse.ArgumentParser(description=description)
    for key, default in (("input", "/input"), ("work", "/app/work"), ("output", "/app/output")):
        p.add_argument("--" + key, type=Path, default=Path(default))
    return p


def unique(values):
    return list(dict.fromkeys(values))


def issues(blocking=(), advisory=()):
    return dict(blocking_issues=unique(blocking), advisory_issues=unique(advisory))


class TraceLogger:
    def __init__(self, work):
        self.path = work / "tool_trace.json"
        self.legacy_path = work / "tool_trace.jsonl"
        work.mkdir(parents=True, exist_ok=True)

    def log(self, tool, data, status="ok", attempt=1, params=None, **extra):
        argv = [sys.executable, "-B", str(Path(sys.argv[0]).resolve()), *sys.argv[1:]]
        row = dict(tool=tool, params=sys.argv[1:] if params is None else params,
                   status=status, attempt=attempt, retries=attempt-1, timestamp=time.time(),
                   cwd=os.getcwd(), replay_cmd=shlex.join(argv),
                   sha256=sha(data), bytes=len(data), **extra)
        rows = self.rows()
        rows.append(row)
        write(self.path, rows)

    def rows(self):
        if self.path.exists():
            data = read(self.path, [])
            return data if isinstance(data, list) else []
        if self.legacy_path.exists():
            return [json.loads(line) for line in
                    self.legacy_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return []


def run(main, args):
    log = TraceLogger(args.work)
    name = Path(sys.argv[0]).stem
    result = None
    try:
        result, code = main(args, log)
        body = result if isinstance(result, str) else dumps(result)
        log.log(name, body.encode(), "ok" if code == 0 else "failed", summary=body[:300])
    except Exception as exc:
        body, code = f"{name}: {type(exc).__name__}: {exc}", 2
        log.log(name, body.encode(), "error", error=body)
        if name in ("contract_compiler", "consistency_auditor"):
            recover(args, body)
    if name in ("contract_compiler", "consistency_auditor"):
        write(args.output / "tool_trace.json", log.rows())
    limit = getattr(args, "max_chars", 0)
    if limit and isinstance(result, (dict, list)):
        print(dumps(bounded_json(result, limit)))
    else:
        print(body)
    return code


def bounded_json(obj, max_chars=HARD_MAX_CHARS):
    """Shrink a result to valid JSON within max_chars; full data stays on disk."""
    if not max_chars or max_chars <= 0 or len(dumps(obj)) <= max_chars:
        return obj
    if isinstance(obj, list):
        kept = []
        for item in obj:
            if len(dumps(kept + [item])) > max_chars - 4:
                break
            kept.append(item)
        return kept
    if not isinstance(obj, dict):
        return obj
    totals = {k: len(v) for k, v in obj.items() if isinstance(v, (list, dict, str))}
    out = dict(obj, truncated=True, total_counts=totals)
    while len(dumps(out)) > max_chars:
        keys = [k for k in out if k not in ("truncated", "total_counts")
                and isinstance(out[k], (list, dict, str)) and out[k]]
        if not keys:
            break
        key = max(keys, key=lambda k: len(dumps(out[k])))
        value = out[key]
        if isinstance(value, dict):
            out[key] = dict(list(value.items())[:len(value) // 2])
        else:
            out[key] = value[:len(value) // 2]
    if len(dumps(out)) > max_chars:
        out = {"truncated": True, "total_counts": totals}
    if len(dumps(out)) > max_chars:
        out = {"truncated": True}
    return out


PLACEHOLDER = re.compile(
    r"(?i)\b(?:todo|tbd|placeholder)\b|待填|待补充|占位符|\[Sxx:|源ID:|\[\.\.\.\]")


def has_placeholder(value):
    return isinstance(value, str) and (
        bool(PLACEHOLDER.search(value)) or bool(has_placeholder_guard(value)))


def fallback_schema():
    try:
        return read(FALLBACK_SCHEMA_PATH, {}) or {}
    except (OSError, ValueError):
        return {}


def error_details(errors, scope, fix_hint):
    details = []
    for message in errors:
        parts = str(message).split(": ", 1)
        ident = parts[0] if len(parts) == 2 and len(parts[0]) <= 40 else ""
        details.append(dict(scope=scope, id=ident, field="", message=str(message),
                            fix_hint=fix_hint))
    return details


def _resolve_ref(ref, root):
    if not isinstance(ref, str) or not ref.startswith("#/") or not isinstance(root, dict):
        return None
    node = root
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node if isinstance(node, (dict, bool)) else None


def _partial_value(spec, root=None, depth=0):
    """Type-legal placeholder for a required key; never invents a success status."""
    return build_schema_placeholder(spec, root if root is not None else spec, depth)


def schema_valid_partial(cid, schema, sources, uncertainty, change_records):
    """Build a contract-valid partial result for early or interrupted publication."""
    schema = schema if isinstance(schema, dict) else {}
    groups = schema_choices(schema, schema)
    group = groups[0] if groups else []
    for candidate in groups:
        if any("partial" in (s.get("properties", {}).get("status", {}).get("enum") or [])
               for s in candidate):
            group = candidate
            break
    props, required_keys, closed = {}, [], False
    for spec in group:
        props.update(spec.get("properties") or {})
        required_keys.extend(spec.get("required") or [])
        closed = closed or spec.get("additionalProperties") is False \
            or spec.get("unevaluatedProperties") is False
    base = dict(case_id=cid, sources=sources, uncertainty=uncertainty,
                change_records=change_records)
    obj = {k: v for k, v in base.items() if not closed or k in props}
    set_status(obj, schema, partial=True)
    required = unique(required_keys)
    for key in required:
        if key not in obj:
            specs = list(property_specs(schema, key))
            spec = {"allOf": specs} if len(specs) > 1 else (
                specs[0] if specs else props.get(key, {}))
            obj[key] = build_schema_placeholder(spec, schema)
    for key in list(obj):
        if key in props and validate(obj[key], props[key], [], key, schema):
            if key in required:
                obj[key] = _partial_value(props[key], schema)
            else:
                del obj[key]
    if closed:
        obj = prune_closed(obj, schema, schema)
    return obj


def recover(args, reason):
    """On interrupted compilation keep the most recent meaningful snapshot."""
    try:
        digest = read(args.work / "corpus_digest.json") or {}
    except (OSError, ValueError, TypeError):
        digest = {}
    schema = digest.get("schema") or {}
    cid = digest.get("case_id", "case")
    saved, brief = False, ""
    for path in [args.work / "candidate.json", args.output / "result.json"]:
        try:
            data = read(path)
            if not data:
                continue
            obj = data["result"] if path.name == "candidate.json" else data
            downgrade(obj, [reason], schema)
            if any(k not in obj for k in schema.get("required") or []):
                continue
            write(args.output / "result.json", obj)
            if isinstance(data.get("brief"), str):
                brief = data["brief"]
            saved = True
            break
        except (ValueError, KeyError, TypeError):
            continue
    if not saved:
        write(args.output / "result.json", schema_valid_partial(
            cid, schema, [], [reason], ["Compilation interrupted"]))
    write(args.work / "partial_diagnostics.json",
          dict(case_id=cid, reason=reason, restored=saved, blocking_issues=[reason]))
    write(args.work / "gate_report.json", issues([reason]))
    write(args.output / "final_reply_brief.md",
          "partial\n" + reason + "\n" + ("\n" + brief if brief else ""))


def set_status(obj, schema, partial=False):
    """Use the contract's spelling for each publication stage."""
    schema = schema if isinstance(schema, dict) else {}
    specs = list(property_specs(schema, "status"))
    if schema.get("additionalProperties") is False and not specs:
        obj.pop("status", None)
        return
    choices = []
    for spec in specs:
        for group in schema_choices(spec, schema):
            for node in group:
                if isinstance(node.get("enum"), list):
                    choices.extend(node["enum"])
    choices = choices or None
    if not partial and "status" in obj:
        supplied = obj["status"]
        if choices is not None and supplied in choices:
            return
        if choices is None and isinstance(supplied, str) and supplied.strip():
            return
    aliases = (("partial", "incomplete", "failed", "error") if partial else
               ("complete", "completed", "ok", "success", "done"))
    if choices is not None:
        spellings = {v.lower(): v for v in choices if isinstance(v, str)}
        for alias in aliases:
            if alias in spellings:
                obj["status"] = spellings[alias]
                return
        if partial:
            # Never publish a success value when no pending state is representable.
            obj.pop("status", None)
            return
    canonical = status_of(schema, not partial)
    obj["status"] = canonical if canonical is not None else aliases[0]


def downgrade(obj, failures, schema):
    set_status(obj, schema, partial=True)
    schema = schema if isinstance(schema, dict) else {}
    if schema.get("additionalProperties") is not False or any(
            property_specs(schema, "blocking_issues")):
        obj["blocking_issues"] = unique(list(obj.get("blocking_issues") or []) + failures)


def normalize(s, join=False):
    s = unicodedata.normalize("NFKC", s).replace("\u00ad", "")
    s = re.sub("[‐‑‒–—―−]", "-", s)
    s = s.translate(str.maketrans("‘’“”", "''\"\""))
    if join:
        s = re.sub(r"(?<=\w)-[ \t]*\n\s*(?=\w)", "", s)
    return re.sub(r"\s+", " ", re.sub(r"-\s*\n\s*", "-", s)).strip()


def quote_in_text(quote, text):
    if not normalize(quote):
        return False
    # A discretionary break can join a word or preserve a real hyphen in
    # the same sentence. Only allow this choice at observed line breaks.
    if normalize(quote) in normalize(text):
        return True
    marker = "\ue000"
    marked = normalize(re.sub(r"(?<=\w)[-‐‑]\s*\n\s*(?=\w)", marker, text))
    for join in (False, True):
        needle = normalize(quote, join)
        if marker not in marked:
            if needle in marked:
                return True
            continue
        pattern = (marker + "?").join("[-"+marker+"]" if c == "-" else re.escape(c)
                                     for c in needle)
        if re.search(pattern, marked):
            return True
    return False


ANCHOR = re.compile(r"\b[\w.-]+:p\d+:l\d+\b")


def compact(text):
    def cap(line):
        found = list(ANCHOR.finditer(line))
        if len(found) <= 12:
            return line
        rest = ANCHOR.sub("", line[found[12].start():])
        return line[:found[12].start()] + f"…(+{len(found)-12})" + rest.strip(" ,|[]–-")
    return "\n".join(cap(line) for line in text.split("\n"))


PDF_BACKENDS = {
    "pymupdf": "import fitz; doc=fitz.open(p); doc.needs_pass and doc.authenticate(''); pages=[x.get_text('text') for x in doc]",
    "pdftotext": None,
    "pypdf": "import pypdf; r=pypdf.PdfReader(p); r.is_encrypted and r.decrypt(''); pages=[x.extract_text() or '' for x in r.pages]",
    "pdfminer": "from pdfminer.high_level import extract_text; pages=[extract_text(p)]",
    "pdfplumber": "import pdfplumber; pages=[x.extract_text() or '' for x in pdfplumber.open(p).pages]",
}


def extract(path, log):
    raw = path.read_bytes()
    if path.suffix.lower() != ".pdf":
        if b"\0" in raw:
            raise ValueError("binary or damaged text")
        for encoding in ("utf-8-sig", "gb18030"):
            try:
                return raw.decode(encoding), encoding
            except UnicodeError:
                pass
        raise ValueError("undecodable text")
    if os.environ.get("S2_STDLIB_ONLY") == "1":
        raise ValueError("PDF extraction skipped in stdlib-only mode")
    for i, (engine, script) in enumerate(PDF_BACKENDS.items(), 1):
        cmd = ["pdftotext", "-enc", "UTF-8", str(path), "-"]
        if script:
            cmd = [sys.executable, "-B", "-c",
                   "import sys;p=sys.argv[1];" + script +
                   ";sys.stdout.buffer.write('\\f'.join(pages).encode())", str(path)]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=30, check=True)
            text = proc.stdout.decode("utf-8", errors="replace")
            if not text.strip():
                raise ValueError("empty text layer")
            log.log(engine, proc.stdout, params=cmd, attempt=i, input_sha256=sha(raw))
            return text, engine
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            log.log(engine, str(exc).encode(), "failed", i, cmd, error=str(exc))
    raise ValueError("no usable PDF text layer or extractor")


BODY_HEADING = re.compile(
    r"[#\s\d.IVX-]*(?:Appendix|Supplementary|Supporting Information|Extended Data|Tables|Figures|"
    r"Introduction|Methods|Results|Discussion|Conclusions?|附录|补充材料|引言|方法|结果|讨论)"
    r"(?:\s*(?:[A-Z]\d*|\d+|Materials?|Information|Methods|Tables|Figures))?"
    r"(?:\s*[:：–—-].*)?", re.I)


def segments(sid, text):
    refs = False
    for pg, page in enumerate(text.split("\f"), 1):
        for line, raw in enumerate(page.split("\n"), 1):
            if not raw.strip():
                continue
            if re.fullmatch(r"[#\s\d.IVX-]*(?:references|bibliography|literature cited|参考文献|引用文献)\s*[:：]?", raw.strip(), re.I):
                refs = True
            elif refs and BODY_HEADING.fullmatch(raw.strip()) and not (
                    len(raw.strip()) > 80 and not raw.strip().startswith("#")
                    and re.search(r"(?:\b(?:19|20)\d{2}\b\.?|10\.\d{4,9}/\S+|https?://\S+)$", raw.strip())):
                refs = False
            yield dict(anchor=f"{sid}:p{pg}:l{line}", text=raw, in_references=refs)


TYPES = {"array": list, "object": dict, "string": str, "integer": int,
         "number": (float, int), "boolean": bool, "null": type(None)}
ANNOTATIONS = {"type", "description", "title", "nullable", "required", "properties",
               "additionalProperties", "items", "enum", "const", "default", "examples",
               "$schema", "$id", "minItems", "minLength", "minimum", "maximum",
               "$defs", "definitions", "$ref", "anyOf", "oneOf", "allOf",
               "unevaluatedProperties", "unevaluatedItems", "patternProperties",
               "dependentRequired", "dependentSchemas", "propertyNames",
               "minProperties", "maxProperties", "if", "then", "else", "not",
               "contains", "minContains", "maxContains", "prefixItems",
               "uniqueItems", "maxItems", "maxLength", "pattern", "multipleOf",
               "exclusiveMinimum", "exclusiveMaximum", "format", "$comment"}
COMBINATORS = ("allOf", "anyOf", "oneOf", "not", "if", "then", "else",
               "unevaluatedProperties", "unevaluatedItems", "patternProperties",
               "dependentRequired", "dependentSchemas", "propertyNames",
               "minProperties", "maxProperties")
WRAPS = ("output_contract", "result.json", "schema", "json_schema", "result_schema",
         "output_schema", "contract", "result", "output", "response_format", "structure",
         "result_json", "response_schema", "result_json_schema")


def contract(raw, notes):
    """Return a normalized object schema. Preserve prose for human review."""
    if isinstance(raw, bool):
        return raw
    if not raw:
        notes.append("No contract supplied. Using fallback.")
        return fallback_schema()
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, (dict, list)):
                return contract(parsed, notes)
        except ValueError:
            pass
        notes.append("text_spec (manual review): " + raw)
        return {"text_spec": raw}
    if isinstance(raw, list):
        props = {x if isinstance(x, str) else x.get("name", x.get("key")):
                 {} if isinstance(x, str) else x for x in raw if isinstance(x, (str, dict))}
        props.pop(None, None)
        return contract({"properties": props}, notes)
    if not isinstance(raw, dict):
        notes.append("Unknown contract format")
        return {}
    if not any(k in raw for k in ("properties", "fields", "required_fields")):
        for key in WRAPS:
            if key in ("result", "output", "structure") and (
                    set(raw) - ANNOTATIONS - {key, "name", "format", "version"}):
                continue
            if key in raw and isinstance(raw[key], (dict, list, str)):
                inner = contract(raw[key], notes)
                for k in ("required", "additionalProperties"):
                    if k in raw:
                        inner[k] = raw[k]
                for k in ("$defs", "definitions"):
                    if k in raw and isinstance(inner, dict) and isinstance(raw[k], dict):
                        merged = dict(raw[k])
                        merged.update(inner.get(k) or {})
                        inner[k] = merged
                return inner
        if "text_spec" in raw:
            return contract(str(raw["text_spec"]), notes)
    if not any(k in raw for k in ("properties", "fields", "required_fields")) and any(
            k in raw for k in ("allOf", "anyOf", "oneOf", "$ref", "if", "not",
                               "unevaluatedProperties")):
        return dict(raw)
    props = raw.get("properties", raw.get("fields", raw.get("required_fields")))
    if isinstance(props, list):
        props = contract(props, notes).get("properties", {})
    if props is None:
        props = {k: v for k, v in raw.items() if k not in ANNOTATIONS and
                 not k.startswith(("$", "x-", "x_"))}
        if raw.get("type") == "object" and not raw.get("required"):
            props = {}
    if not isinstance(props, dict):
        return contract(str(props), notes)
    for k in sorted(raw.keys() - ANNOTATIONS - {"fields", "required_fields"} - props.keys()):
        notes.append("Unverified annotation: " + k)
    props = {k: shape(v, notes, k) for k, v in props.items()}
    shorthand = not any(k in raw for k in ("properties", "fields", "required_fields")) \
        and raw.get("type") != "object"
    if "required" in raw:
        required = raw["required"]
    elif shorthand:
        required = [k for k, v in props.items()
                    if not (isinstance(v, dict) and v.get("required") is False)]
    else:
        required = [k for k, v in props.items()
                    if isinstance(v, dict) and v.get("required") is True]
    if not isinstance(required, list):
        required = list(props)
    out = dict(type="object", properties=props, required=required,
               additionalProperties=raw.get("additionalProperties", True))
    for k in COMBINATORS:
        if k in raw:
            out[k] = raw[k]
    for k in ("$defs", "definitions"):
        if k in raw and isinstance(raw[k], dict):
            out[k] = {name: shape(v, notes, name) for name, v in raw[k].items()}
    return out


def shape(spec, notes, key):
    if isinstance(spec, bool):
        return spec
    if isinstance(spec, str) and spec in TYPES:
        return {"type": spec}
    if not isinstance(spec, dict):
        notes.append(f"{key}: descriptive field, check manually")
        return {}
    for k in sorted(spec.keys() - ANNOTATIONS):
        notes.append(f"{key}: unverified annotation {k}")
    out = dict(spec)
    if out.pop("nullable", None) is True:
        kind = out.get("type")
        if isinstance(kind, str):
            out["type"] = [kind, "null"]
        elif isinstance(kind, list) and "null" not in kind:
            out["type"] = kind + ["null"]
        if "enum" in out and None not in out["enum"]:
            out["enum"] = list(out["enum"]) + [None]
        if "type" not in out and "enum" not in out:
            inner = {k: v for k, v in out.items() if k not in ("description", "title")}
            wrapped = {"anyOf": [inner, {"type": "null"}]}
            for k in ("description", "title"):
                if k in out:
                    wrapped[k] = out[k]
            out = wrapped
    if "properties" in out:
        out["properties"] = {k: shape(v, notes, key+"."+k) for k, v in out["properties"].items()}
    if "items" in out:
        out["items"] = shape(out["items"], notes, key+"[]")
    for branch in ("anyOf", "oneOf", "allOf"):
        if isinstance(out.get(branch), list):
            out[branch] = [shape(v, notes, f"{key}.{branch}[{i}]")
                           for i, v in enumerate(out[branch])]
    for defs in ("$defs", "definitions"):
        if isinstance(out.get(defs), dict):
            out[defs] = {k: shape(v, notes, key+"."+k) for k, v in out[defs].items()}
    return out


def validate_details(value, spec, notes=None, root=None):
    """Structured Draft 2020-12 errors; unresolved $ref fails closed."""
    if spec is None:
        spec = {}
    try:
        return validate_against_contract(
            value, spec, notes,
            root_schema=root if root is not None else spec, return_details=True)
    except (ValueError, KeyError, TypeError, IndexError, RecursionError) as exc:
        return [dict(code="SCHEMA_REF_UNRESOLVED", path="$",
                     message=f"$: unresolved or invalid $ref ({exc}); validation fails closed",
                     fix_hint="Repair the $ref target in the contract, then re-validate.")]


def validate(value, spec, notes, path="$", root=None):
    return [d["message"] for d in validate_details(value, spec, notes, root)]


def refresh_complete_diagnostics(work, case_id, sources=()):
    write(work / "partial_diagnostics.json", dict(
        case_id=case_id, status="complete", stage="audit", sources=list(sources),
        uncomputed_required_fields=[], bootstrap_only=False,
        blocking_issues=[], advisory_issues=[]))


def mark_state_complete(work, input_dir, output_dir, case_id):
    from harness_core.skill_runner import STEPS, StateManager
    manager = StateManager(Path(work))
    state = manager.init_or_load(skill_dir=SKILL_ROOT, input_dir=Path(input_dir),
                                 output_dir=Path(output_dir), case_id=case_id)
    state["completed_steps"] = list(STEPS)
    manager.save(state)
    manager.record_step_ok("audit", status="complete", case_id=case_id,
                           artifacts={"gate_report": "gate_report.json"})


def mark_state_failed(work, step, acc):
    from harness_core.skill_runner import StateManager
    manager = StateManager(Path(work))
    if manager.exists():
        manager.record_step_fail(step, acc)
