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
        self.path = work / "tool_trace.jsonl"
        work.mkdir(parents=True, exist_ok=True)

    def log(self, tool, data, status="ok", attempt=1, params=None, **extra):
        argv = [sys.executable, "-B", str(Path(sys.argv[0]).resolve()), *sys.argv[1:]]
        row = dict(tool=tool, params=sys.argv[1:] if params is None else params,
                   status=status, attempt=attempt, retries=attempt-1, timestamp=time.time(),
                   cwd=os.getcwd(), replay_cmd=shlex.join(argv),
                   sha256=sha(data), bytes=len(data), **extra)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")

    def rows(self):
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines()]


def run(main, args):
    log = TraceLogger(args.work)
    name = Path(sys.argv[0]).stem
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
    print(body)
    return code


def recover(args, reason):
    """On interrupted compilation keep the most recent meaningful snapshot."""
    try:
        schema = read(args.work / "corpus_digest.json")["schema"]
    except (OSError, ValueError, KeyError, TypeError):
        schema = {}
    for path in [args.work / "candidate.json", args.output / "result.json"]:
        try:
            data = read(path)
            if not data:
                continue
            obj = data["result"] if path.name == "candidate.json" else data
            downgrade(obj, [reason], schema)
            write(args.output / "result.json", obj)
            break
        except (ValueError, KeyError, TypeError):
            continue
    write(args.work / "gate_report.json", issues([reason]))
    write(args.output / "final_reply_brief.md", "partial\n" + reason + "\n")


def set_status(obj, schema, partial=False):
    """Use the contract's spelling for each publication stage."""
    props = schema.get("properties", {})
    if schema.get("additionalProperties") is False and "status" not in props:
        obj.pop("status", None)
        return
    choices = props.get("status", {}).get("enum")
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
    obj["status"] = aliases[0]


def downgrade(obj, failures, schema):
    set_status(obj, schema, partial=True)
    if schema.get("additionalProperties") is not False or "blocking_issues" in schema["properties"]:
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
    "pymupdf": "import fitz; doc=fitz.open(p); pages=[x.get_text('text') for x in doc]",
    "pdftotext": None,
    "pypdf": "import pypdf; pages=[x.extract_text() or '' for x in pypdf.PdfReader(p).pages]",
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
            elif refs and BODY_HEADING.fullmatch(raw.strip()):
                refs = False
            yield dict(anchor=f"{sid}:p{pg}:l{line}", text=raw, in_references=refs)


TYPES = {"array": list, "object": dict, "string": str, "integer": int,
         "number": (float, int), "boolean": bool, "null": type(None)}
ANNOTATIONS = {"type", "description", "title", "nullable", "required", "properties",
               "additionalProperties", "items", "enum", "const", "default", "examples",
               "$schema", "$id", "minItems", "minLength", "minimum", "maximum"}
WRAPS = ("output_contract", "result.json", "schema", "json_schema", "result_schema",
         "output_schema", "contract", "result", "output", "response_format", "structure",
         "result_json", "response_schema", "result_json_schema")


def contract(raw, notes):
    """Return a normalized object schema. Preserve prose for human review."""
    if not raw:
        notes.append("No contract supplied. Using fallback.")
        return {}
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
                return inner
        if "text_spec" in raw:
            return contract(str(raw["text_spec"]), notes)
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
    required = raw.get("required", [k for k, v in props.items() if v.get("required") is not False])
    if not isinstance(required, list):
        required = list(props)
    return dict(type="object", properties=props, required=required,
                additionalProperties=raw.get("additionalProperties", True))


def shape(spec, notes, key):
    if isinstance(spec, str) and spec in TYPES:
        return {"type": spec}
    if not isinstance(spec, dict):
        notes.append(f"{key}: descriptive field, check manually")
        return {}
    for k in sorted(spec.keys() - ANNOTATIONS):
        notes.append(f"{key}: unverified annotation {k}")
    out = dict(spec)
    if "properties" in spec:
        out["properties"] = {k: shape(v, notes, key+"."+k) for k, v in spec["properties"].items()}
    if "items" in spec:
        out["items"] = shape(spec["items"], notes, key+"[]")
    return out


def validate(value, spec, notes, path="$"):
    if value is None and spec.get("nullable") is True:
        return []
    types = spec.get("type", [])
    types = types if isinstance(types, list) else [types]
    known = [t for t in types if isinstance(t, str) and t in TYPES]
    if len(known) != len(types):
        notes.append(f"{path}: unknown type {types}")
    if known and not any(isinstance(value, TYPES[t]) and
                         not (type(value) is bool and t in ("number", "integer")) for t in known):
        return [f"{path}: expected {types}"]
    errors = []
    if ("enum" in spec and value not in spec["enum"]) or ("const" in spec and value != spec["const"]):
        errors.append(path + ": enum/const mismatch")
    if isinstance(value, dict):
        props = spec.get("properties", {})
        req = spec.get("required", [])
        for k in req if isinstance(req, list) else []:
            if k not in value:
                errors.append(f"{path}.{k}: missing")
        for k, v in value.items():
            if k in props:
                errors.extend(validate(v, props[k], notes, path+"."+k))
            elif spec.get("additionalProperties") is False:
                errors.append(f"{path}.{k}: unexpected")
    if isinstance(value, list):
        if len(value) < spec.get("minItems", 0):
            errors.append(path + ": minItems")
        for i, v in enumerate(value):
            errors.extend(validate(v, spec.get("items", {}), notes, f"{path}[{i}]"))
    if isinstance(value, str) and len(value) < spec.get("minLength", 0):
        errors.append(path + ": minLength")
    if type(value) in (int, float) and not spec.get("minimum", value) <= value <= spec.get("maximum", value):
        errors.append(path + ": range")
    return errors
