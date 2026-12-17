"""Offline package self-check: compliance, documents, full replay and adversarial probes.

Default mode runs everything in a disposable copy with only the standard library.
--stdlib-only repeats the suite under S2_STDLIB_ONLY=1 and asserts an identical
core_sha256. --strict-github anonymously verifies the public repository URLs.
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
ALLOWED = ".md .py .txt .json .jsonl .tsv .csv".split()
HOST_PATH = re.compile(r"/(?:Users|home)/" + "|" + "C:" + chr(92) * 2 + r"|\.\./\.\./")
SECRET = re.compile(
    r"sk-[a-zA-Z0-9_-]{20,}|gh[pousr]_[a-zA-Z0-9]{20,}|AKIA[A-Z0-9]{16}"
    r"|BEGIN ." + "*PRIVATE " + r"KEY"
    r"|(?i:api[_-]?key|password|token)\s*[:=]\s*[\"']?[^\s]{10,}")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f]")
URL = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
NOTICE = "Illustrative synthetic example only"


def make_writable(root):
    for path in [root, *root.rglob("*")]:
        if path.is_dir():
            os.chmod(path, 0o755)
        else:
            os.chmod(path, 0o755 if path.suffix == ".py" else 0o644)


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
        body = path.read_text(encoding="utf-8")
        assert not CONTROL.search(body), f"control chars in {path.name}"
        assert not HOST_PATH.search(body), f"host path in {path.name}"
        assert not SECRET.search(body), f"secret-like text in {path.name}"
        if path.suffix == ".json":
            json.loads(body)
        elif path.suffix == ".jsonl":
            for line in body.splitlines():
                json.loads(line)
        elif path.suffix == ".py":
            py_compile.compile(str(path), cfile=str(tmp / f"c{i}.pyc"), doraise=True)
    checks["files"] = len(files)
    checks["bytes"] = total


def scan_documents(pkg, checks):
    skill = (pkg / "SKILL.md").read_text(encoding="utf-8")
    assert 155 <= len(skill.splitlines()) <= 190, "SKILL.md line budget"
    assert re.match(r'^---\nname: deep-research-evidence-synthesis\n'
                    r'description: "[^"\n]+"\n---\n', skill), "frontmatter shape"
    front = skill.split("---")[1]
    assert re.findall(r"^(\w+):", front, re.M) == ["name", "description"], "extra keys"
    desc = re.search(r'^description: "(.+)"$', front, re.M).group(1)
    assert ": " not in desc and len(desc) <= 1024, "description scalar"
    for trigger in ("Use when", "Do not use", "深度研究", "单篇"):
        assert trigger in desc, "missing trigger " + trigger
    assert "16384" not in skill and "set -e" not in skill, "stale budget or shell mode"
    assert not re.search(r"(?m)^\s*cd\s", skill), "cd in SOP"
    assert not re.search(r"(?m)^\s*cat\s", skill), "unbounded cat in SOP"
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
    payload_skeleton = json.loads((work / "evidence_payload_skeleton.json").read_text(encoding="utf-8"))
    assert [r["record_id"] for r in payload_skeleton["screening"]] == \
        [r["record_id"] for r in replay["payload"]["screening"]], "skeleton record ids"
    assert all(r["decision"] == r["anchor"] == r["quote"] == ""
               for r in payload_skeleton["screening"]), "skeleton prefilled judgments"
    early = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert early.get("status") == "partial", "step1 partial status"
    assert (work / "partial_diagnostics.json").is_file(), "partial diagnostics"
    checks["skeletons"] = "pass"
    summary = step("inspect_corpus", "--summary", "--max-chars", "3500")
    assert len(summary) <= 3501 and json.loads(summary)["mode"] == "summary", "summary bound"
    conflicts = json.loads(step("inspect_corpus", "--conflicts", "--max-chars", "3500"))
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
    assert len(brief.rstrip("\n")) <= 1100, "brief budget"
    for marker in ("CF01", "G01", "8→5"):
        assert marker in brief, "brief missing " + marker
    report = (out / "report.md").read_text(encoding="utf-8")
    assert report.count("### ") == 8, "report table count"
    checks["snapshot"] = "pass"
    checks["brief_chars"] = len(brief.rstrip("\n"))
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


def probes(checks):
    sys.path.insert(0, str(ROOT / "scripts"))
    import common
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
    checks["contract_probes"] = "pass"


def run_suite(mode, env):
    with tempfile.TemporaryDirectory(prefix="self-check-") as tmp:
        tmp = Path(tmp)
        pkg = tmp / "pkg"
        shutil.copytree(ROOT, pkg, copy_function=shutil.copyfile)
        make_writable(pkg)
        checks = {}
        scan_package(pkg, tmp, checks)
        scan_documents(pkg, checks)
        core = run_pipeline(pkg, env, tmp, checks)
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
        if args.strict_github:
            summary = strict_github()
        else:
            base = dict(os.environ)
            base.pop("S2_STDLIB_ONLY", None)
            summary = run_suite("default", base)
            if args.stdlib_only:
                second = run_suite("stdlib-only", dict(base, S2_STDLIB_ONLY="1"))
                assert second["core_sha256"] == summary["core_sha256"], "core hash mismatch"
                summary["stdlib_core_sha256"] = second["core_sha256"]
                summary["stdlib_match"] = True
        summary["status"] = "pass"
    except AssertionError as exc:
        print(json.dumps({"status": "fail", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
