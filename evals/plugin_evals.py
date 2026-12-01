#!/usr/bin/env python3
"""Run the skills the way an installed plugin runs them, and grade the trace.

    python3 evals/plugin_evals.py              # every case in plugin_cases.json
    python3 evals/plugin_evals.py --case rules-load
    python3 evals/plugin_evals.py --list
    python3 evals/plugin_evals.py --record     # archive under evals/runs/<date>-plugin/

Claude Code loads `skills/<name>/SKILL.md` and nothing else from a plugin, so a
rule that lives only in the root SKILL.md never reaches the model. This runner
copies the working tree into a temporary plugin **without** the root SKILL.md,
CLAUDE.md, AGENTS.md and README.md, starts `claude -p` in an empty folder with
only that plugin (`--setting-sources project --plugin-dir`), and grades what
happened: which skill was invoked, which reference files were read, what the
answer contains. Every grader is deterministic: a skill name, a path, a regex.

One model call per case. Needs the `claude` CLI on PATH and a signed-in account.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "evals" / "plugin_cases.json"
#: Left out of the plugin copy: what Claude Code would not load, plus the
#: repo's own tooling. If a skill still needs any of these, a case fails.
EXCLUDE_FILES = {"SKILL.md", "CLAUDE.md", "AGENTS.md", "README.md"}
EXCLUDE_DIRS = (".codex-marketplace/", "evals/", "tests/", ".claude/", ".github/", "testing/", "marketing/")
PERSONAL = {"references/voice-profile.md", "references/story-bank.md"}
TOOLS = ["Skill", "Read", "Glob", "Grep", "Bash(python3:*)"]


def platform() -> str:
    m = re.search(r'^PLATFORM = "([a-z]+)"', (ROOT / "lib" / "memory.py").read_text(encoding="utf-8"), re.M)
    return m.group(1)


def build_plugin(dest: Path) -> Path:
    """The working tree as git sees it (tracked plus new, not ignored)."""
    listed = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT,
                            capture_output=True, encoding="utf-8", check=True).stdout.splitlines()
    for rel in listed:
        if rel in EXCLUDE_FILES or rel.startswith(EXCLUDE_DIRS):
            continue
        src = ROOT / rel
        if not src.is_file():
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if rel in PERSONAL:
            # A developer's filled profile would answer the memory cases for
            # the skill. Ship what git holds, as the release does.
            blob = subprocess.run(["git", "show", f":{rel}"], cwd=ROOT, capture_output=True, encoding="utf-8")
            if blob.returncode == 0:
                target.write_text(blob.stdout, encoding="utf-8")
                continue
        shutil.copy2(src, target)
    return dest


def ask(prompt: str, plugin: Path, work: Path, timeout: int) -> tuple[list[dict], str, str]:
    """Returns (tool calls, final answer, error)."""
    cmd = ["claude", "-p", prompt, "--setting-sources", "project", "--plugin-dir", str(plugin),
           "--no-session-persistence", "--output-format", "stream-json", "--verbose",
           "--allowedTools", *TOOLS]
    try:
        run = subprocess.run(cmd, cwd=work, capture_output=True, encoding="utf-8", timeout=timeout)
    except FileNotFoundError:
        return [], "", "the `claude` CLI is not on PATH"
    except subprocess.TimeoutExpired:
        return [], "", f"no answer within {timeout}s"
    calls, answer = [], ""
    for line in run.stdout.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "assistant":
            for part in ev.get("message", {}).get("content", []) or []:
                if part.get("type") == "tool_use":
                    calls.append({"name": part.get("name"), "input": part.get("input") or {}})
        elif ev.get("type") == "result":
            answer = ev.get("result") or ""
    if not answer and run.returncode != 0:
        return calls, "", (run.stderr or run.stdout).strip().splitlines()[-1][:120] if (run.stderr or run.stdout) else "failed"
    return calls, answer, ""


def _paths_touched(calls: list[dict]) -> list[str]:
    out = []
    for c in calls:
        inp = c["input"]
        if c["name"] == "Read":
            out.append(str(inp.get("file_path", "")))
        elif c["name"] == "Bash":
            out.append(str(inp.get("command", "")))
    return out


def grade(case: dict, calls: list[dict], answer: str) -> tuple[bool, str]:
    skills = [str(c["input"].get("skill", "")) for c in calls if c["name"] == "Skill"]
    if case.get("skill"):
        want = case["skill"]
        if not any(s == want or s.endswith(":" + want) for s in skills):
            return False, f"expected skill {want}, invoked {skills or 'none'}"
    touched = _paths_touched(calls)
    for ref in case.get("reads", []):
        if not any(t.replace("\\", "/").endswith(ref) or ref in t for t in touched):
            return False, f"never read {ref}"
    for pat in case.get("absent", []):
        m = re.search(pat, answer, re.I)
        if m:
            return False, f"answer contains {m.group(0)!r}"
    for pat in case.get("present", []):
        if not re.search(pat, answer, re.I):
            return False, f"answer lacks /{pat}/"
    cap = case.get("max_em_dash_per_100_words")
    if cap is not None:
        words = max(1, len(answer.split()))
        dashes = answer.count("—")
        if dashes > max(1, round(cap * words / 100)):
            return False, f"{dashes} em dashes in {words} words"
    return True, "ok" + (f" (skill {skills[0]})" if skills else "")


def run_case(key: str, case: dict, plugin: Path, timeout: int) -> dict:
    work = Path(tempfile.mkdtemp(prefix=f"eval-{key}-"))
    plat = platform()
    for rel, text in (case.get("memory") or {}).items():
        target = work / f"{plat}-memory" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    calls, answer, err = ask(case["prompt"], plugin, work, timeout)
    if err:
        ok, why = False, err
    else:
        ok, why = grade(case, calls, answer)
    shutil.rmtree(work, ignore_errors=True)
    return {"case": key, "title": case.get("title", key), "passed": ok, "detail": why,
            "skills": [c["input"].get("skill") for c in calls if c["name"] == "Skill"],
            "reads": [t for t in _paths_touched(calls) if "references/" in t or "memory" in t][:12],
            "answer": answer}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--case", action="append")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--record", nargs="?", const="plugin", metavar="LABEL")
    ap.add_argument("--answers", help="write every answer and trace to this JSON file")
    args = ap.parse_args()

    cases = json.loads(CASES.read_text(encoding="utf-8"))
    if args.list:
        for key, c in cases.items():
            print(f"{key:24} {c.get('title', '')}")
        return 0
    selected = args.case or list(cases)
    unknown = [c for c in selected if c not in cases]
    if unknown:
        print(f"unknown case(s): {unknown}")
        return 2

    with tempfile.TemporaryDirectory(prefix="plugin-") as tmp:
        plugin = build_plugin(Path(tmp) / "plugin")
        with cf.ThreadPoolExecutor(max_workers=args.jobs) as pool:
            results = list(pool.map(lambda k: run_case(k, cases[k], plugin, args.timeout), selected))

    for r in results:
        print(f"  [{'pass' if r['passed'] else 'FAIL'}] {r['title'][:52]:52} {r['detail']}")
    failed = [r for r in results if not r["passed"]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")

    if args.answers:
        Path(args.answers).write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8")
    if args.record is not None:
        version = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
        out = ROOT / "evals" / "runs" / f"{dt.date.today().isoformat()}-{args.record}"
        out.mkdir(parents=True, exist_ok=True)
        slim = [{k: v for k, v in r.items() if k != "answer"} for r in results]
        (out / "grading.json").write_text(json.dumps({"version": version, "results": slim}, indent=1),
                                          encoding="utf-8")
        print(f"run archived to {out.relative_to(ROOT)}/")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
