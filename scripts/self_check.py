"""Offline package self-check: compliance, documents, Card A harness integrity, full
legacy replay, single-entry runner replay and adversarial Draft 2020-12 probes.

Default mode runs everything in a disposable copy with only the standard library.
--stdlib-only repeats the suite under S2_STDLIB_ONLY=1 and asserts an identical
core_sha256. --strict-github additionally verifies the public repository URLs
anonymously (additive: the full suite still runs first).
"""
import argparse
import hashlib
import json
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import common

ALLOWED = {".md", ".py", ".json", ".yaml", ".yml", ".csv", ".bib", ".txt", ".tex"}
HOST_PATH = re.compile(r"/(?:Users|home)/" + "|" + "C:" + chr(92) * 2 + r"|\.\./\.\./")
SECRET = re.compile(
    r"sk-[a-zA-Z0-9_-]{20,}|gh[pousr]_[a-zA-Z0-9]{20,}|AKIA[A-Z0-9]{16}"
    r"|BEGIN ." + "*PRIVATE " + r"KEY"
    r"|(?<![A-Za-z0-9_])(?i:api[_-]?key|password|token)\s*[:=]\s*[\"'][^\s\"']{10,}")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f]")
URL = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
NOTICE = "Illustrative synthetic example only"
BANNED_OUTPUT = {".tsv", ".ris", ".xml", ".jsonl", ".log", ".pyc"}
CORE_HASHES = {
    "__init__.py": "90ea97620f298bf416a792dee6eaeaaf919340cdd73013fc4abb905eaa049290",
    "bootstrap_skeleton.py": "b777eaa189699fbe677c0496f7d315021f1527df064d398a6744f1993492cd9c",
    "bounded_io.py": "7af7984494955290464b05e551c456286e09875888523e54d1285b94d19c6b52",
    "common_schema.py": "cba8bc947aaa68f85d9338d211602df5c7a0352501376828ebbab35e52df0620",
    "error_accumulator.py": "09f940d2bcde278ad8289bea6074b2e3be6fb4ed36355339e175dfc1a4574ba3",
    "skill_runner.py": "ea0f8f94622b53908298d5887a247fa1d1a4cc2581146f1719b381995b98de86",
}


def make_writable(root):
    for path in [root, *root.rglob("*")]:
        os.chmod(path, 0o755 if path.is_dir() else 0o644)


def scan_package(pkg, tmp, checks):
    entries = list(pkg.rglob("*"))
    assert not any(p.is_symlink() for p in entries), "symlink in package"
    assert not any(p.name in ("__pycache__", ".DS_Store") or p.suffix == ".pyc"
                   for p in entries), "cache or junk file in package"
    files = sorted(p for p in entries if p.is_file())
    total = sum(p.stat().st_size for p in files)
    assert len(files) <= 50, "more than 50 files"
    assert total <= 2_000_000, "package over 2 MB"
    for i, path in enumerate(files):
        assert path.stat().st_size <= 500_000, f"oversize {path.name}"
        assert path.name == "LICENSE" or path.suffix in ALLOWED, f"binary {path.name}"
        assert path.suffix not in BANNED_OUTPUT, f"banned extension {path.name}"
        body = path.read_text(encoding="utf-8")
        assert not CONTROL.search(body), f"control chars in {path.name}"
        assert not HOST_PATH.search(body), f"host path in {path.name}"
        assert not SECRET.search(body), f"secret-like text in {path.name}"
        if path.suffix == ".json":
            json.loads(body)
        elif path.suffix == ".py":
            py_compile.compile(str(path), cfile=str(tmp / f"c{i}.pyc"), doraise=True)
    checks["files"] = len(files)
    checks["bytes"] = total


def scan_harness(pkg, checks):
    core = pkg / "scripts" / "harness_core"
    assert core.is_dir(), "harness_core missing"
    names = sorted(p.name for p in core.glob("*.py"))
    assert names == sorted(CORE_HASHES), "harness_core file set mismatch"
    assert not (core / "__pycache__").exists(), "harness_core bytecode"
    for name, want in CORE_HASHES.items():
        got = hashlib.sha256((core / name).read_bytes()).hexdigest()
        assert got == want, f"harness_core {name} sha256 mismatch"
    assert (pkg / "scripts" / "skill_runner.py").is_file(), "skill_runner.py missing"
    checks["harness_core"] = "6/6 sha256 match"


def scan_documents(pkg, checks):
    skill = (pkg / "SKILL.md").read_text(encoding="utf-8")
    assert len(skill.encode("utf-8")) <= 7000, "SKILL.md byte budget"
    assert re.match(r'^---\nname: deep-research-evidence-synthesis\n'
                    r'description: "[^"\n]+"\n---\n', skill), "frontmatter shape"
    front = skill.split("---")[1]
    assert re.findall(r"^(\w+):", front, re.M) == ["name", "description"], "extra keys"
    desc = re.search(r'^description: "(.+)"$', front, re.M).group(1)
    assert ": " not in desc and len(desc) <= 1024, "description scalar"
    for trigger in ("Use when", "Do not use", "深度研究", "单篇"):
        assert trigger in desc, "missing trigger " + trigger
    assert "16384" not in skill and "set -e" not in skill, "stale budget or shell mode"
    assert "tool_trace.jsonl" not in skill and "--max-chars 3500" not in skill, "stale trace/budget"
    assert "run()" not in skill, "cross-block run() helper"
    assert not re.search(r"(?m)^\s*cd\s", skill), "cd in SOP"
    assert not re.search(r"(?m)^\s*cat\s", skill), "unbounded cat in SOP"
    assert "$S/scripts/*.py" in skill, "must forbid reading script source"
    for block in re.findall(r"```bash\n(.*?)```", skill, re.S):
        assert re.match(r"^export S=.* I=.* W=.* O=", block.splitlines()[0]), "block bootstrap"
    sub = (pkg / "SUBMISSION.md").read_text(encoding="utf-8")
    assert 55 <= len(sub.splitlines()) <= 68, "SUBMISSION.md line budget"
    assert re.findall(r"^#+ (.+)$", sub, re.M) == ["好任务", "好作品", "好效果"], "sections"
    assert "**仅为本地合成验证，不代表官方测试集得分或排名。**" in sub, "bold disclaimer"
    assert "62.3333" not in sub, "attempt score leak"
    template = (pkg / "resources/report_template.md").read_text(encoding="utf-8")
    assert "[Sxx:pY:lZ]" in template and "[S01:" not in template, "template anchors"
    url_text = (pkg / "GITHUB_URL.txt").read_text(encoding="utf-8")
    assert url_text.endswith("\n") and len(url_text.splitlines()) == 1, "URL lines"
    assert URL.fullmatch(url_text.strip()), "URL shape"
    checks["documents"] = "pass"
    checks["skill_bytes"] = len(skill.encode("utf-8"))


def _no_jsonl(*dirs):
    return [p.name for d in dirs for p in d.rglob("*") if p.suffix in BANNED_OUTPUT]


def run_pipeline(pkg, env, tmp, checks):
    work, out = tmp / "work", tmp / "output"
    work.mkdir()
    src = pkg / "examples/minimal_case"
    replay = json.loads((pkg / "examples/minimal_case_replay.json").read_text(encoding="utf-8"))
    for key, name in (("plan", "research_plan"), ("payload", "evidence_payload")):
        (work / (name + ".json")).write_text(
            json.dumps(replay[key], ensure_ascii=False), encoding="utf-8")
    (work / "draft.md").write_text(replay["report"], encoding="utf-8")

    def step(name, *args, code=0, workdir=None):
        cmd = [sys.executable, "-B", str(pkg / "scripts" / (name + ".py")),
               "--input", str(src), "--work", str(workdir or work), "--output", str(out), *args]
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=60)
        assert proc.returncode == code, f"{name} rc={proc.returncode}: {proc.stdout}{proc.stderr}"
        return proc.stdout

    step("corpus_digest", "--emit-skeleton")
    for name in ("research_plan_skeleton.json", "evidence_payload_skeleton.json"):
        body = (work / name).read_text(encoding="utf-8")
        assert not re.search(r"(?i)todo|tbd|placeholder|待填", body), "skeleton residue"
        json.loads(body)
    early = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert early.get("status") == "partial", "step1 partial status"
    assert (work / "partial_diagnostics.json").is_file(), "partial diagnostics"
    checks["skeletons"] = "pass"
    summary = step("inspect_corpus", "--summary", "--max-chars", "3200")
    assert len(summary) <= 3201 and json.loads(summary)["mode"] == "summary", "summary bound"
    conflicts = json.loads(step("inspect_corpus", "--conflicts", "--max-chars", "3200"))
    assert isinstance(conflicts, list) and len(conflicts) == 2, "conflicts list"
    checks["bounded_outputs"] = "pass"
    step("plan_orchestrator")
    step("evidence_auditor")
    draft_before = (work / "draft.md").read_bytes()
    step("contract_compiler", "--scaffold-draft", "--append-missing-claims")
    assert (work / "draft.md").read_bytes() == draft_before, "scaffold overwrote draft"
    step("consistency_auditor")
    result = json.loads((out / "result.json").read_text(encoding="utf-8"))
    expected = json.loads((pkg / "examples/sample_outputs/expected_result_example.json")
                          .read_text(encoding="utf-8"))
    expected.pop("_example_notice", None)
    assert result == expected and result["status"] == "complete", "snapshot divergence"
    brief = (out / "final_reply_brief.md").read_text(encoding="utf-8")
    assert len(brief.rstrip("\n")) <= 2400, "brief char budget"
    assert common.estimate_tokens(brief) <= 400, "brief token budget"
    for marker in ("CF01", "G01", "8→5"):
        assert marker in brief, "brief missing " + marker
    report = (out / "report.md").read_text(encoding="utf-8")
    assert report.count("### ") == 8, "report table count"
    gate = json.loads((out / "gate_report.json").read_text(encoding="utf-8"))
    assert gate["status"] == "complete" and len(gate["gates"]) == 8, "gate report"
    assert gate == json.loads((work / "gate_report.json").read_text(encoding="utf-8")), "gate dual write"
    diag = json.loads((work / "partial_diagnostics.json").read_text(encoding="utf-8"))
    state = json.loads((work / "state.json").read_text(encoding="utf-8"))
    assert diag["status"] == "complete" and diag["uncomputed_required_fields"] == [] \
        and diag["bootstrap_only"] is False, "diagnostics refresh"
    assert state["status"] == "complete" and "audit" in state["completed_steps"], "state refresh"
    assert not _no_jsonl(work, out), "banned runtime files"
    checks["snapshot"] = "pass"
    checks["brief_tokens"] = common.estimate_tokens(brief)
    checks["report_tables"] = report.count("### ")
    digest = hashlib.sha256()
    digest.update(json.dumps(result, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode())
    digest.update((out / "evidence_matrix.csv").read_bytes())
    digest.update((out / "subquestion_trace.csv").read_bytes())
    work2 = tmp / "work2"
    work2.mkdir()
    shutil.copyfile(work / "corpus_digest.json", work2 / "corpus_digest.json")
    bad = dict(replay["plan"], question="TODO")
    (work2 / "research_plan.json").write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    out_text = step("plan_orchestrator", "--json-errors", code=2, workdir=work2)
    assert "placeholder" in out_text and "error_details" in out_text, "placeholder guard"
    checks["placeholder_guard"] = "pass"
    return digest.hexdigest()


def run_runner(pkg, env, tmp, checks):
    work, out = tmp / "rwork", tmp / "routput"
    work.mkdir()
    out.mkdir()
    src = pkg / "examples/minimal_case"
    replay = json.loads((pkg / "examples/minimal_case_replay.json").read_text(encoding="utf-8"))
    runner = str(pkg / "scripts" / "skill_runner.py")

    def step(*args, code=0):
        cmd = [sys.executable, "-B", runner, *args,
               "--input", str(src), "--work", str(work), "--output", str(out)]
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=120)
        assert proc.returncode == code, f"runner {args} rc={proc.returncode}: {proc.stdout}{proc.stderr}"
        return proc.stdout

    step("bootstrap")
    assert json.loads((out / "result.json").read_text(encoding="utf-8"))["status"] == "partial"
    step("inventory", "--bootstrap")
    assert (work / "corpus_digest.json").is_file() and (work / "data_inventory.json").is_file()
    step("plan", "--emit-skeleton")
    hints = json.loads((work / "skeleton_hints.json").read_text(encoding="utf-8"))
    assert hints["record_source_map"] and hints["contract_summary"], "skeleton hints"
    page = step("inspect", "--summary", "--limit", "5")
    assert len(page) <= 3200, "runner inspect bound"
    meta = json.loads(page.split("---PAGE_META--- ", 1)[1])
    assert meta["next_cursor"] and "python3 -B" in meta["next_cmd"], "runner pagination"
    (work / "plan.json").write_text(json.dumps(replay["plan"], ensure_ascii=False), encoding="utf-8")
    (work / "payload.json").write_text(json.dumps(replay["payload"], ensure_ascii=False), encoding="utf-8")
    (work / "draft.md").write_text(replay["report"], encoding="utf-8")
    step("run-auto")
    result = json.loads((out / "result.json").read_text(encoding="utf-8"))
    expected = json.loads((pkg / "examples/sample_outputs/expected_result_example.json")
                          .read_text(encoding="utf-8"))
    expected.pop("_example_notice", None)
    assert result == expected and result["status"] == "complete", "runner snapshot divergence"
    gate = json.loads((out / "gate_report.json").read_text(encoding="utf-8"))
    assert gate["status"] == "complete" and all(v == "pass" for v in gate["gates"].values()), "runner gates"
    state = json.loads((work / "state.json").read_text(encoding="utf-8"))
    assert state["status"] == "complete" and "audit" in state["completed_steps"], "runner state"
    diag = json.loads((work / "partial_diagnostics.json").read_text(encoding="utf-8"))
    assert diag["status"] == "complete" and diag["bootstrap_only"] is False, "runner diagnostics"
    brief = (out / "final_reply_brief.md").read_text(encoding="utf-8")
    assert common.estimate_tokens(brief) <= 400 and "partial" not in brief, "runner brief"
    step("run-auto", "--resume-from", "compile")
    assert json.loads((out / "result.json").read_text(encoding="utf-8"))["status"] == "complete"
    step("execute", "--rollback-to", "execute")
    step("run-auto", "--resume-from", "execute")
    assert json.loads((out / "result.json").read_text(encoding="utf-8"))["status"] == "complete"
    assert not _no_jsonl(work, out), "runner banned runtime files"
    checks["runner_replay"] = "pass"


def probes(checks):
    notes = []
    schema = common.contract({"type": "object", "properties": {
        "case_id": "string", "status": {"enum": ["complete", "partial"]},
        "estimate": {"type": "number", "nullable": True}, "note": {"type": "string"}},
        "required": ["case_id", "status", "estimate"], "additionalProperties": False}, notes)
    assert schema["properties"]["estimate"]["type"] == ["number", "null"], "nullable norm"
    obj = common.schema_valid_partial("probe", schema, [], ["probe pending"], ["probe"])
    assert common.validate(obj, schema, []) == [], "partial contract validity"
    assert obj["status"] == "partial" and obj["estimate"] is None, "partial values"
    optional = common.contract({"type": "object", "properties": {
        "a": {"type": "string"}, "b": {"type": "integer"}}}, [])
    assert optional["required"] == [], "omitted required must stay optional"
    big = {"matches": [{"text": "y" * 60} for _ in range(60)]}
    bounded = common.bounded_json(big, 500)
    assert len(common.dumps(bounded)) <= 500, "bounded_json budget"
    assert common.has_placeholder("TODO") and common.has_placeholder("[Sxx:pY:lZ]"), "guard"
    adv = [
        ({"type": "object", "properties": {"a": True, "b": False},
          "required": ["a"], "additionalProperties": False}, {"a": 1}, True),
        ({"type": "object", "properties": {"a": True, "b": False},
          "required": ["a"], "additionalProperties": False}, {"a": 1, "b": 2}, False),
        ({"type": "object", "properties": {"x": {"$ref": "#/nope"}}, "required": ["x"]},
         {"x": 1}, False),
        ({"$defs": {"n": {"type": "object", "properties": {
            "v": {"type": "integer"}, "k": {"type": "array", "items": {"$ref": "#/$defs/n"}}},
            "required": ["v"], "additionalProperties": False}}, "$ref": "#/$defs/n"},
         {"v": 1, "k": [{"v": 2, "k": []}]}, True),
        ({"oneOf": [{"type": "object", "properties": {"a": {"type": "integer"}},
                     "required": ["a"], "additionalProperties": False},
                    {"type": "object", "properties": {"b": {"type": "string"}},
                     "required": ["b"], "additionalProperties": False}]}, {"a": 1, "b": "x"}, False),
        ({"allOf": [{"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"]},
                    {"type": "object", "properties": {"b": {"type": "string"}}}],
          "unevaluatedProperties": False}, {"a": 1, "b": "x", "c": 3}, False),
        ({"type": "object", "properties": {"k": {"type": "string"}, "hi": {"type": "integer"}},
          "if": {"properties": {"k": {"const": "high"}}}, "then": {"required": ["hi"]}},
         {"k": "high"}, False),
    ]
    for raw, value, want_ok in adv:
        s = common.contract(raw, [])
        assert (common.validate(value, s, []) == []) == want_ok, "adversarial 2020-12 probe"
    acc = common.ErrorAccumulator("probe")
    acc.add("E1", "first", path="$.a", fix_hint="fix a")
    acc.add("E2", "second", path="$.b", fix_hint="fix b")
    assert acc.has_errors and len(acc.errors) == 2, "ErrorAccumulator aggregation"
    checks["contract_probes"] = "pass"


def run_suite(mode, env):
    with tempfile.TemporaryDirectory(prefix="self-check-") as tmp:
        tmp = Path(tmp)
        pkg = tmp / "pkg"
        shutil.copytree(ROOT, pkg, copy_function=shutil.copyfile)
        make_writable(pkg)
        checks = {}
        scan_package(pkg, tmp, checks)
        scan_harness(pkg, checks)
        scan_documents(pkg, checks)
        core = run_pipeline(pkg, env, tmp, checks)
        run_runner(pkg, env, tmp, checks)
        probes(checks)
        return dict(mode=mode, checks=checks, core_sha256=core)


def strict_github():
    text = (ROOT / "GITHUB_URL.txt").read_text(encoding="utf-8")
    lines = text.splitlines()
    assert len(lines) == 1 and URL.fullmatch(lines[0]), "GITHUB_URL.txt shape"
    owner, repo = lines[0].split("/")[-2:]
    import urllib.request
    urls = [lines[0], f"https://raw.githubusercontent.com/{owner}/{repo}/main/SKILL.md"]
    for url in urls:
        request = urllib.request.Request(url, headers={"User-Agent": "skill-self-check"})
        with urllib.request.urlopen(request, timeout=30) as response:
            status, body = response.status, response.read()
        assert status == 200, f"{url} returned {status}"
        if "raw." in url:
            assert b"name: deep-research-evidence-synthesis" in body, "raw SKILL.md name"
    return dict(strict_github="pass", url=lines[0])


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--stdlib-only", action="store_true")
    ap.add_argument("--strict-github", action="store_true")
    args = ap.parse_args()
    try:
        base = dict(os.environ)
        base.pop("S2_STDLIB_ONLY", None)
        summary = run_suite("default", base)
        if args.stdlib_only:
            second = run_suite("stdlib-only", dict(base, S2_STDLIB_ONLY="1"))
            assert second["core_sha256"] == summary["core_sha256"], "core hash mismatch"
            summary["stdlib_core_sha256"] = second["core_sha256"]
            summary["stdlib_match"] = True
        if args.strict_github:
            summary.update(strict_github())
        summary["status"] = "pass"
    except AssertionError as exc:
        print(json.dumps({"status": "fail", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
