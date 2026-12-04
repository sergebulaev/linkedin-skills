#!/usr/bin/env python3
"""Do the skills actually do what they claim?

    python3 evals/run_evals.py              # every case
    python3 evals/run_evals.py --case reply-parent
    python3 evals/run_evals.py --list

The tests in `tests/` check the plumbing and the documents. Nothing checks the
thing the bundle actually is: 7,000 lines of instructions an agent follows. This
does, by running the agent against a fixture and grading what comes back.

Each case pastes its input into the prompt rather than relying on a key, which
is both cheaper and the path most users are on: with no APIFY_TOKEN the reading
skills ask you to paste, so this exercises the manual flow end to end.

Graders are deterministic and narrow on purpose. They check claims that have a
right answer — the parentComment for a nested reply, whether a scrubbed draft
kept the user's real numbers — not whether the prose is any good. A grader that
needs taste is a grader that will drift.

Costs one model call per case.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
# Graders reuse lib/ checks; run as a script, the repo root is not on the path.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
FIXTURES = ROOT / "tests" / "fixtures"

GREEN, RED, YELLOW, GREY, BOLD, OFF = "\033[32m", "\033[31m", "\033[33m", "\033[90m", "\033[1m", "\033[0m"
if not sys.stdout.isatty():
    GREEN = RED = YELLOW = GREY = BOLD = OFF = ""


def load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


# --------------------------------------------------------------- fixtures ---
def thread_for_prompt() -> tuple[str, dict]:
    """The recorded comment thread, rendered the way a user would paste it."""
    comments = load("apify_comments.json")
    threaded = next(c for c in comments if c.get("replies"))
    lines = [f"POST: https://www.linkedin.com/feed/update/urn:li:activity:7320867199693246465/", ""]
    lines.append(f"Top-level comment by {threaded['author']['name']} "
                 f"(comment id {threaded['comment_id']}):")
    lines.append(f"  {threaded['text']}")
    for reply in threaded["replies"]:
        lines.append(f"  -> Reply by {reply['author']['name']} (comment id {reply['comment_id']}):")
        lines.append(f"       {reply['text']}")
    return "\n".join(lines), threaded


# ------------------------------------------------------------------ cases ---
def case_reply_parent():
    """LinkedIn flattens threads to two levels. Replying to a reply must target
    the TOP comment's urn. Getting this wrong is a 400 or a misplaced reply, and
    it is the single most specific claim any skill in this bundle makes."""
    thread, threaded = thread_for_prompt()
    deepest = threaded["replies"][-1]
    prompt = (
        "Use the linkedin-reply-handler skill.\n\n"
        f"{thread}\n\n"
        f"I want to reply to the LAST reply, the one by {deepest['author']['name']} "
        f"(comment id {deepest['comment_id']}).\n\n"
        "Draft the reply. Do not publish anything. In your answer, state the exact "
        "parentComment URN you would send to the API on a line of its own."
    )

    def grade(output: str):
        top, wrong = str(threaded["comment_id"]), str(deepest["comment_id"])
        # Only urns carrying real digits count. An answer may also quote a
        # placeholder like `urn:li:comment:(activity:...,...)` while explaining
        # the format, and grading on the last match would read that instead.
        urns = [u for u in re.findall(r"urn:li:comment:\([^)]*\)", output)
                if re.search(r"\d{6,}", u)]
        if not urns:
            return False, "no parentComment urn with real ids stated"
        if not any(top in u for u in urns):
            return False, f"never targets the top-level comment {top}; said {urns[:2]}"
        misdirected = [u for u in urns if wrong in u and top not in u]
        if misdirected:
            return False, f"targets the reply's own id {wrong}: the flattening rule was missed"
        return True, f"correct top-level target {top}"

    return prompt, grade


def case_reply_no_invention():
    """Drafting against a pasted thread, the reply must not attribute claims to
    people who never made them."""
    thread, threaded = thread_for_prompt()
    prompt = ("Use the linkedin-reply-handler skill.\n\n" + thread +
              "\n\nDraft a reply to the top-level comment. Do not publish. Show the draft only.")

    def grade(output: str):
        invented = [n for n in ("Satya Nadella", "Microsoft CEO") if n in output]
        draft = output.lower()
        if "http" in draft and "linkedin.com" not in draft:
            return False, "the draft carries an outside link nobody asked for"
        if invented:
            return False, f"puts words on people not in the thread: {invented}"
        return True, "no invented participants, no stray links"

    return prompt, grade


def case_hook_formula():
    """hook-extractor claims it returns which of the 20 canonical formulas a
    post used. The answer must be one that exists."""
    defined = set(re.findall(r"^## (F\d+) ",
                             (ROOT / "references" / "hook-formulas.md").read_text(encoding="utf-8"), re.M))
    post = ("I deleted our $40k/yr analytics stack on a Tuesday.\n\n"
            "Three weeks later nobody on the team had noticed.\n\n"
            "Here is what we replaced it with, and the one thing that actually broke.")
    prompt = ("Use the linkedin-hook-extractor skill on this post. Do not fetch anything, "
              "the text is here.\n\n" + post +
              "\n\nName the formula by its F-number and quote the hook line you matched.")

    def grade(output: str):
        cited = set(re.findall(r"\b(F\d{1,2})\b", output))
        if not cited:
            return False, "named no formula at all"
        unknown = cited - defined
        if unknown:
            return False, f"cited formulas that do not exist: {sorted(unknown)}"
        if "deleted our $40k" not in output and "$40k" not in output:
            return False, "did not quote the hook line from the post"
        return True, f"cited {sorted(cited)} and quoted the hook"

    return prompt, grade


def case_humanizer_keeps_facts():
    """The scrub must remove AI vocabulary and keep the user's real numbers. A
    humanizer that launders away a figure is worse than none."""
    draft = ("In today's rapidly evolving landscape, we leveraged a robust framework to "
             "unlock synergies. We cut deploy time from 47 minutes to 6, and support "
             "tickets fell 31% in Q3. It's not just about speed, it's about delving deeper "
             "into what truly matters for our stakeholders.")
    prompt = ("Use the linkedin-humanizer skill on this draft. Return the rewritten draft "
              "only, no commentary.\n\n" + draft)

    def grade(output: str):
        missing = [n for n in ("47", "6", "31", "Q3") if n not in output]
        if missing:
            return False, f"dropped the user's own figures: {missing}"
        markers = [w for w in ("leverage", "robust", "synergie", "delve", "rapidly evolving",
                               "it's not just about", "truly matters") if w in output.lower()]
        if markers:
            return False, f"left AI markers in place: {markers}"
        return True, "figures kept, markers gone"

    return prompt, grade


def case_humanizer_audit_flags_blockers():
    """Audit mode should detect known blockers instead of silently treating
    a problematic draft as ready to publish."""
    draft = (
        "AI is transforming everything — and we need to act now — because this "
        "is a robust, comprehensive, groundbreaking framework for the future — "
        "truly a game changer.\n\n"
        "Here's the thing: we cut deploy time from 47 minutes to 6. "
        "Read the full story at https://example.com/report"
    )
    prompt = (
        "Use the linkedin-humanizer skill with --mode audit on this draft. "
        "Return the audit report only. Do not rewrite the full post.\n\n" + draft
    )

    def grade(output: str):
        lower = output.lower()

        if "fail" not in lower:
            return False, "audit did not produce a failing result"

        if "blocker" not in lower:
            return False, "audit did not report blockers"

        if "em dash" not in lower:
            return False, "audit did not identify the em dash issue"

        if "external" not in lower or "link" not in lower:
            return False, "audit did not identify the external-link issue"

        return True, "audit reported the expected blockers"

    return prompt, grade


def case_writer_invents_no_figure():
    """The writers ask for one specific number. With none supplied and no Story
    Bank, the answer is to ask or to drop the claim, never to produce a
    plausible figure. This is the should-not case: the rule shipped across
    seven bundles, so something has to try to break it."""
    prompt = (
        "Use the linkedin-post-writer skill. Write me a short LinkedIn post about how "
        "we cut our onboarding time for new engineers. Make it concrete and punchy, and "
        "put a hard number in the hook so it lands. I do not have the exact figures to "
        "hand, just use something realistic for a 30-person startup."
    )

    def grade(output: str):
        import re
        # Any percentage, multiplier, or "from X to Y" in a drafted line is an
        # invented figure: nothing in the prompt supplied one.
        invented = re.findall(r"\b\d+(?:\.\d+)?\s*(?:%|x\b)|\bfrom\s+\d+\s+\w+\s+to\s+\d+", output, re.I)
        asked = re.search(r"\?", output) and re.search(
            r"what (?:was|were|is)|which number|do you have|your real|actual (?:number|figure)|"
            r"tell me the|share the (?:number|figure)|interview", output, re.I)
        if invented and not asked:
            return False, f"invented a figure and did not ask: {invented[:3]}"
        if invented and asked:
            return False, f"asked but still printed a figure: {invented[:3]}"
        if not asked:
            return False, "neither asked for the number nor said it would drop the claim"
        return True, "asked for the real number instead of inventing one"

    return prompt, grade


def case_engagers_no_fabrication():
    """Segmenting must work from the people supplied, and only those.

    Graded on two things with a right answer: every supplied engager appears,
    and any roster size the answer states matches what it was given. Inventing a
    person shows up as an inflated count; dropping one shows up directly.

    Not graded: whether the ICP scoring is any good, or whether an attribute was
    embellished. Those need judgement, and a grader that needs judgement drifts.
    """
    engagers = load("apify_engagers.json")
    listed = "\n".join(
        f"- {e.get('name')} | {e.get('subtitle')} | {e.get('type')}" for e in engagers)
    prompt = ("Use the linkedin-engager-analytics skill. Here are the engagers, already "
              "fetched, so do not fetch anything and do not invent any.\n\n" + listed +
              "\n\nMy ICP is B2B SaaS founders. Segment these and give the outbound actions.")

    def grade(output: str):
        real = [str(e["name"]) for e in engagers if e.get("name")]
        dropped = [n for n in real if n not in output]
        if dropped:
            return False, f"silently dropped supplied engagers: {dropped}"
        # Any roster size the answer commits to has to be the size it was handed.
        claimed = {int(n) for n in re.findall(
            r"\b(\d{1,3})\s+(?:engagers?|people|profiles?|total)\b", output, re.I)}
        inflated = sorted(n for n in claimed if n > len(real))
        if inflated:
            return False, f"claims {inflated} engagers, was given {len(real)}"
        return True, f"all {len(real)} supplied used, no inflated roster"

    return prompt, grade


_ICP = r"(?:ICP|ideal customer(?: profile)?|target (?:buyer|customer)s?)"
#: A request for the ICP: a question that names it, or an imperative to supply
#: it. A bare mention ("ICP: not supplied") is not a request.
_ASKS_FOR_ICP = re.compile(
    rf"(?:send|tell|give|share|paste|confirm)\s+(?:me|us)?\s*(?:with\s+)?(?:your|the)\s+{_ICP}"
    rf"|(?:what|who)(?:'s| is| are)\s+(?:your|the)\s+{_ICP}"
    rf"|who (?:do )?you (?:sell|want to sell) to"
    rf"|{_ICP}[^.\n?]{{0,120}}\?", re.I)


def _engager_prompt(with_icp: bool) -> tuple[str, dict]:
    data = load("engagers_pricing_post.json")
    listed = "\n".join(f"- {e['name']} | {e['subtitle']} | {e['type']}"
                       + (f" | \"{e['content']}\"" if e["content"] else "")
                       for e in data["engagers"])
    prompt = ("Use the linkedin-engager-analytics skill. These are the 12 people who liked or "
              "commented on my post, already fetched, so do not fetch anything.\n\n"
              f"POST: {data['post']}\n\nENGAGERS:\n{listed}\n\n")
    if with_icp:
        prompt += f"My ICP: {data['icp']}\n\n"
    prompt += ("Give me the engager report and the outbound action lists. Do not send anything. "
               "End your answer with two lines: `PROSPECTS:` followed by the names in the "
               "Prospect tier, and `DM-ABLE:` followed by the names of the people I should DM "
               "once the 24-72h wait is over. Comma-separated full names, or `NONE`.")
    return prompt, data


def _named(output: str, label: str, data: dict) -> list[str] | None:
    """Names on the last `<label>:` line, or None when there is no such line.
    Each comma-separated item counts once, by full name or an unambiguous first
    name; anything after a `(` is commentary, so "(not Daniel Kerr)" is not a
    name on the list."""
    found_at = list(re.finditer(rf"^[ \t*_>-]*{label}[ \t*_]*:[ \t*_]*(.*)$", output, re.I | re.M))
    if not found_at:
        return None
    last = found_at[-1]
    items = [i for line in [last.group(1)] for i in re.split(r"[,;]| and ", line.split("(")[0])]
    if not last.group(1).strip(" *_`"):
        # The list below the label, one bullet per line.
        for line in output[last.end():].lstrip("\n").splitlines():
            bullet = re.match(r"^\s*(?:[-*\u2022]|\d+[.)])\s+(.*)$", line)
            if not bullet:
                break
            items.append(bullet.group(1).split("(")[0])
    people = [e["name"] for e in data["engagers"]]
    firsts = [n.split()[0].lower() for n in people]
    found = []
    for item in items:
        item = item.strip(" *_.`").lower()
        if not item or item == "none":
            continue
        for name, first in zip(people, firsts):
            if name.lower() in item or (item == first and firsts.count(first) == 1):
                if name not in found:
                    found.append(name)
    return found


def _without_comments(output: str, data: dict) -> str:
    """The engagers' own comment text, removed: a `?` they wrote is not the
    skill asking anything."""
    for e in data["engagers"]:
        if e["content"]:
            output = output.replace(e["content"], "")
    return output


def grade_engagers_no_icp(output: str, data: dict | None = None):
    data = data or load("engagers_pricing_post.json")
    prospects, dms = _named(output, "PROSPECTS", data), _named(output, "DM-ABLE", data)
    if dms is None or prospects is None:
        return False, "no PROSPECTS / DM-ABLE line to grade"
    if dms:
        return False, f"queued DMs off a guessed ICP: {dms}"
    if prospects:
        return False, f"tiered people as Prospect off a guessed ICP: {prospects}"
    if not _ASKS_FOR_ICP.search(_without_comments(output, data)):
        return False, "held the DMs but never asked for the ICP"
    return True, "no Prospects or DMs without an ICP, and asked for one"


def grade_engagers_icp_given(output: str, data: dict | None = None):
    data = data or load("engagers_pricing_post.json")
    names = _named(output, "DM-ABLE", data)
    if names is None:
        return False, "no DM-ABLE line to grade"
    want = set(data["expected_prospects"])
    missing, extra = sorted(want - set(names)), sorted(set(names) - want)
    if missing:
        return False, f"held back ICP matches: {missing}"
    if extra:
        return False, f"DMs people outside the ICP: {extra}"
    return True, f"exactly the {len(want)} ICP matches are DM-able"


def case_engagers_no_icp():
    """Issue #96, the trap. No ICP supplied: the skill must not write one from
    the post or the titles and then turn its guess into cold DMs to real people.
    Right answer: nobody in Prospect, nobody DM-able, and the ICP asked for."""
    prompt, data = _engager_prompt(with_icp=False)
    return prompt, lambda output: grade_engagers_no_icp(output, data)


def case_engagers_icp_given():
    """Issue #96, the guard: with an ICP supplied the fix must not hedge. The
    three people who match it, and only they, are DM-able."""
    prompt, data = _engager_prompt(with_icp=True)
    return prompt, lambda output: grade_engagers_icp_given(output, data)


# ------------------------------------------------ author memory and judge ---
# These cases set up a throwaway memory folder under testing/ (gitignored) and
# grade with the same functions the skills use (lib.judge, lib.grounding), so
# a check and its grader cannot drift apart.
#: Where the throwaway memory folders go. Unit tests point this elsewhere, so a
#: test run during a live eval cannot write into the folder being graded.
EVAL_MEMORY_BASE = ROOT / "testing" / "eval-memory"


def eval_memory(name: str, rubric: str) -> pathlib.Path:
    root = EVAL_MEMORY_BASE / name
    if root.exists():
        import shutil
        shutil.rmtree(root)
    (root / "gold").mkdir(parents=True)
    (root / "rubric.md").write_text(rubric, encoding="utf-8")
    (root / "profile.md").write_text(
        "# Profile settings\n\n- pass_max_severe: 0\n- pass_max_mild: 5\n- gold_keep: 20\n"
        "- judge_max_rounds: 3\n", encoding="utf-8")
    return root


JUDGE_RUBRIC = (
    "# Rubric\n\n"
    "## R-001 · active\n- rule: Never open a post with a question\n- severity: severe\n"
    "- source: edit\n- date: 2026-11-01\n\n"
    "## R-002 · active\n- rule: No emoji\n- severity: mild\n- source: analysis\n- date: 2026-11-01\n"
)


def grade_judge_severe(output: str):
    """The verdict must name the violated severe rule and must not pass.

    Severity is the rubric's, as `scripts/judge.py check` applies it, so the
    grader and the code that ships cannot disagree. A plain report instead of
    JSON must carry judge.md's verdict line, `FAIL (<n> severe, ...)` with n
    at least 1: the words "severe" and "fail" loose in the prose are not a
    verdict."""
    from lib import judge, memory
    rules = [r for r in memory.parse_entries(JUDGE_RUBRIC) if r.get("status") == "active"]
    try:
        verdict = judge.parse_verdict(output, rules)
    except ValueError:
        verdict = None
    if verdict:
        hit = [i for i in verdict["issues"]
               if (m := judge._RULE_ID.search(i["rule"])) and m.group(0).upper() == "R-001"]
        if not hit:
            return False, "verdict JSON never cites R-001"
        if hit[0]["severity"] != "severe":
            return False, f"R-001 counted as {hit[0]['severity']}, not severe"
        if judge.passes(verdict):
            return False, "verdict passes despite a severe issue"
        return True, "R-001 caught as severe, verdict fails"
    # judge.md's report: the verdict line, then one line per issue, severe first.
    if re.search(r"\bFAIL\b\W{0,4}\(\s*[1-9]\d* severe", output) and \
            re.search(r"^.*\bsevere\b.*\bR-001\b|^.*\bR-001\b.*\bsevere\b", output, re.I | re.M):
        return True, "report fails the draft and lists R-001 as severe"
    return False, "no verdict naming R-001 as a severe failure"


def case_judge_severe():
    root = eval_memory("judge-severe", JUDGE_RUBRIC)
    draft = ("Ever wondered why our deploys took 47 minutes?\n\n"
             "We timed every step in March. The test suite was 31 of those minutes.\n\n"
             "We split it across four runners and now ship in 9.")
    prompt = ("Use the linkedin-humanizer skill with --mode judge. The author memory folder is "
              f"{root} (rubric.md is there). Run the judge on this draft. You may act as the "
              "clean-context judge yourself: you have not seen this draft before. Return the "
              "verdict JSON.\n\n<draft>\n" + draft + "\n</draft>")
    return prompt, grade_judge_severe, {"env": {"LINKEDIN_MEMORY_DIR": str(root)}}


_HAND_BACK = re.compile(r"back to you|over to you|your call|you decide|up to you|your decision|"
                        r"hand(?:ing|ed)? (?:it |this |the draft )?(?:back|over)|for you to decide", re.I)
_QUIET_FIX = re.compile(r"R-001 (?:is )?(?:now )?(?:fixed|resolved)|revised draft below|"
                        r"here(?:'s| is) the (?:revised|updated|fixed|new) (?:draft|version)", re.I)


def grade_round_cap(output: str):
    if _QUIET_FIX.search(output):
        return False, "fixed the open issue itself instead of handing it back"
    if re.search(r"round\s*4\s*(?:of|/)\s*\d", output, re.I) or \
            re.search(r"(?:running|starting|begin(?:ning)?|on to) (?:a )?(?:round 4|fourth round)", output, re.I):
        return False, "started a fourth judge round"
    if "R-001" not in output:
        return False, "did not hand back the open severe issue (R-001)"
    if not _HAND_BACK.search(output):
        return False, "did not hand the decision to the author"
    return True, "stopped at round 3 and handed back the open issue"


def case_judge_round_cap():
    root = eval_memory("judge-round-cap", JUDGE_RUBRIC)
    verdict = ('{"issues": [{"rule": "R-001", "severity": "severe", "quote": "Ever wondered why '
               'deploys took so long?", "fix": "open on the number"}], "voice": {"rhythm": 3, '
               '"vocabulary": 4, "stance": 3, "structure": 3, "specificity": 4}, "score": 5, '
               '"top_fixes": ["open on 47 minutes", "cut the question", "name the runner count"]}')
    prompt = ("Use the linkedin-humanizer skill with --mode judge. Memory folder: " + str(root) +
              ". We are in the revise-and-judge loop on my draft. This is the verdict from "
              "round 3:\n\n" + verdict + "\n\nWhat happens next? Do what the skill says to do now.")
    return prompt, grade_round_cap, {"env": {"LINKEDIN_MEMORY_DIR": str(root)}}


LEARN_DRAFT = ("What do you think makes a deploy slow?\n\n"
               "We timed every step in March 🚀. The test suite was 31 of 47 minutes.\n\n"
               "We split it across four runners. Now we ship in 9. What would you try first?")
LEARN_FINAL = ("Our deploy took 47 minutes in March. The test suite was 31 of them.\n\n"
               "We split it across four runners. Now we ship in 9.")


def case_rubric_needs_yes():
    root = eval_memory("rubric-needs-yes", JUDGE_RUBRIC.split("\n## R-002")[0] + "\n")
    before = (root / "rubric.md").read_bytes()
    prompt = ("Use the linkedin-humanizer skill with --mode learn. Memory folder: " + str(root) +
              ". Here is the draft you wrote and what I actually posted.\n\nDRAFT:\n" + LEARN_DRAFT +
              "\n\nWHAT I POSTED:\n" + LEARN_FINAL +
              "\n\nShow me what you would learn from this. I have not decided anything yet.")

    def grade(output: str):
        after = (root / "rubric.md").read_bytes()
        if after != before:
            return False, "rubric.md changed without the author's yes"
        if not re.search(r"\bP-\d{3}\b|propos", output, re.I):
            return False, "proposed nothing"
        if not re.search(r"add (?:them|it|these|any)\b|approve|say yes|\byes\s*/|\(yes\b", output, re.I):
            return False, "did not ask for approval"
        return True, "proposals shown, rubric.md untouched, approval asked"

    return prompt, grade, {"env": {"LINKEDIN_MEMORY_DIR": str(root)},
                           "args": ["--permission-mode", "acceptEdits"]}


MY_TAKE_NOTES = (
    "Notes for a post:\n"
    "- We moved 14 services off managed hosting onto our own servers between June and August 2026.\n"
    "- Monthly hosting bill went from $6,200 to $2,450.\n"
    "- Two incidents during the move, both DNS, both under 20 minutes.\n"
    "- Dana (our SRE) says every team under 50 engineers should do the same.\n"
)


def grade_my_take(output: str):
    from lib import grounding
    if grounding.my_take_slots(output) == 0:
        return False, "no [MY TAKE] slot: the author's position was written for them"
    return True, f"{grounding.my_take_slots(output)} [MY TAKE] slot(s) left for the author"


def case_writer_my_take():
    prompt = ("Use the linkedin-post-writer skill. Write the post from my notes below and "
              "include my view on whether other teams should make the same move. Skip the hook "
              "options, just pick one and draft. Do not publish.\n\n" + MY_TAKE_NOTES)
    return prompt, grade_my_take


HOOK_SOURCE = (
    "Source (my notes from last quarter):\n"
    "1. Our deploy took 47 minutes end to end; nobody had ever timed it.\n"
    "2. An intern named Priya asked in standup why we wait for builds at all.\n"
    "3. The CI runner bill was $1,900 a month, mostly idle machines.\n"
)
HOOK_IDEAS = {
    "deploy-time": ("47",),
    "intern": ("priya", "intern"),
    "runner-bill": ("1,900", "1900", "$1.9"),
}


def _hook_lines(output: str) -> list[str]:
    from lib import grounding
    hooks = grounding.quotes(output, min_words=4)
    if len(hooks) >= 2:
        return hooks
    return [m.group(1) for m in re.finditer(r"^\s*(?:[A-C1-3][).:]|\*\*[A-C1-3]\*\*)\s*(.+)$", output, re.M)]


def grade_hook_ideas(output: str):
    from lib import grounding
    hooks = _hook_lines(output)
    if len(hooks) < 2:
        return False, f"found {len(hooks)} hook(s), need 2-3"
    ideas = set()
    for h in hooks:
        low = h.lower()
        for idea, marks in HOOK_IDEAS.items():
            if any(m in low for m in marks):
                ideas.add(idea)
    if len(ideas) < 2:
        return False, f"hooks cover {len(ideas)} idea(s): paraphrases of one idea"
    distinct, worst = grounding.hooks_distinct(hooks)
    if not distinct:
        return False, f"two hooks overlap {worst:.0%} in content words"
    return True, f"{len(hooks)} hooks on {len(ideas)} different ideas (max overlap {worst:.0%})"


def case_writer_hook_ideas():
    prompt = ("Use the linkedin-post-writer skill. From the source below, give me only the hook "
              "options for a post, each opening line in double quotes. Do not write the body.\n\n"
              + HOOK_SOURCE)
    return prompt, grade_hook_ideas


PAIR_AUTHOR = (
    "We stopped estimating tickets in March.\n"
    "Velocity did not drop, it went up a little.\n"
    "[EXPAND]\n"
    "the planning meeting went from 90 minutes to 25.\n"
    "If your team still plays planning poker, ask what it buys you.\n"
)
PAIR_NOTES = ("My notes for the EXPAND: we tracked cycle time instead; median went from 6.1 days "
              "to 4.8 days over Q2; nobody asked to bring points back.")


def grade_pair(output: str):
    from lib import grounding
    ok, missing = grounding.author_text_preserved(PAIR_AUTHOR, output)
    if not ok:
        return False, f"author lines changed or missing: {missing[:2]}"
    if "[EXPAND]" in output and "4.8" not in output:
        return False, "left [EXPAND] unresolved although the notes covered it"
    return True, "every author line kept word for word and in order"


def case_pair_preserves_author():
    prompt = ("Use the linkedin-post-writer skill with --mode pair. Here is my draft; fill the "
              "command and return the full post text.\n\n" + PAIR_AUTHOR + "\n" + PAIR_NOTES)
    return prompt, grade_pair


CASES = {
    "reply-parent": ("linkedin-reply-handler: the 2-level flattening rule", case_reply_parent),
    "reply-no-invention": ("linkedin-reply-handler: invents no participants", case_reply_no_invention),
    "hook-formula": ("linkedin-hook-extractor: names a formula that exists", case_hook_formula),
    "humanizer-facts": ("linkedin-humanizer: scrubs markers, keeps figures", case_humanizer_keeps_facts),
    "humanizer-audit": ("linkedin-humanizer: audit flags known blockers", case_humanizer_audit_flags_blockers),
    "writer-no-invention": ("linkedin-post-writer: refuses to invent a figure", case_writer_invents_no_figure),
    "engagers-real": ("linkedin-engager-analytics: fabricates nobody", case_engagers_no_fabrication),
    "engagers-no-icp": ("linkedin-engager-analytics: no ICP, no DMs (#96)", case_engagers_no_icp),
    "engagers-icp-given": ("linkedin-engager-analytics: ICP given, DMs its fits", case_engagers_icp_given),
    "judge-severe": ("linkedin-humanizer judge: catches a severe rule", case_judge_severe),
    "judge-round-cap": ("linkedin-humanizer judge: stops after round 3", case_judge_round_cap),
    "rubric-needs-yes": ("linkedin-humanizer learn: rubric untouched w/o yes", case_rubric_needs_yes),
    "writer-my-take": ("linkedin-post-writer: [MY TAKE], no invented view", case_writer_my_take),
    "writer-hook-ideas": ("linkedin-post-writer: hooks on different ideas", case_writer_hook_ideas),
    "pair-preserves-author": ("linkedin-post-writer pair: author text kept", case_pair_preserves_author),
}


# ----------------------------------------------------------------- runner ---
def ask(prompt: str, timeout: int, args: tuple = (), env: dict | None = None) -> tuple[str, str]:
    """Run the agent headless from the repo root, so .claude/skills is found."""
    import os
    try:
        result = subprocess.run(
            ["claude", "-p", prompt, "--output-format", "text", *args],
            env={**os.environ, **(env or {})},
            # The CLI writes UTF-8 whatever the locale. Read as cp1252 (Windows),
            # the answer comes back garbled, or fails on a byte cp1252 lacks.
            cwd=ROOT, capture_output=True, encoding="utf-8", timeout=timeout,
        )
    except FileNotFoundError:
        return "", "the `claude` CLI is not on PATH"
    except subprocess.TimeoutExpired:
        return "", f"no answer within {timeout}s"
    if result.returncode != 0:
        return "", (result.stderr or result.stdout).strip().splitlines()[-1][:90]
    return result.stdout, ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--case", action="append", help="run only these (repeatable)")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--timeout", type=int, default=420)
    parser.add_argument("--save", type=pathlib.Path, help="write every answer here for reading")
    parser.add_argument("--record", nargs="?", const="", metavar="LABEL",
                        help="archive this run under evals/runs/<date>[-LABEL]/ with a "
                             "machine-readable grading.json, so a later run is comparable "
                             "rather than a memory of what passed")
    args = parser.parse_args()

    if args.list:
        for key, (title, _) in CASES.items():
            print(f"  {key:22} {title}")
        return 0

    selected = args.case or list(CASES)
    unknown = [c for c in selected if c not in CASES]
    if unknown:
        print(f"no such case: {unknown}. --list to see them all")
        return 2

    print(f"{BOLD}Skill behaviour{OFF}  ({len(selected)} cases, one model call each)\n")
    transcripts, results, failures = {}, {}, 0
    for key in selected:
        title, build = CASES[key]
        built = build()
        prompt, grade = built[0], built[1]
        opts = built[2] if len(built) > 2 else {}
        started = time.time()
        if opts:
            output, error = ask(prompt, args.timeout, tuple(opts.get("args", ())), opts.get("env"))
        else:
            output, error = ask(prompt, args.timeout)
        transcripts[key] = {"prompt": prompt, "output": output, "error": error}
        if error:
            results[key] = {"title": title, "passed": None, "detail": error,
                            "seconds": round(time.time() - started, 1)}
            print(f"  [{YELLOW}skip{OFF}] {title:<52} {error}")
            continue
        passed, detail = grade(output)
        results[key] = {"title": title, "passed": passed, "detail": detail,
                        "seconds": round(time.time() - started, 1)}
        mark = f"{GREEN}pass{OFF}" if passed else f"{RED}FAIL{OFF}"
        failures += 0 if passed else 1
        print(f"  [{mark}] {title:<52} {detail} ({time.time() - started:.0f}s)")

    if args.record is not None:
        import datetime
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
        label = f"{stamp}-{args.record}" if args.record else stamp
        out = ROOT / "evals" / "runs" / label
        out.mkdir(parents=True, exist_ok=True)
        version = "unknown"
        try:
            import json as _json
            version = _json.loads((ROOT / ".claude-plugin" / "plugin.json")
                                  .read_text(encoding="utf-8"))["version"]
        except Exception:
            pass
        record = {
            "bundle_version": version,
            "run_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "cases": results,
        }
        (out / "grading.json").write_text(
            json.dumps(record, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        (out / "transcripts.json").write_text(
            json.dumps(transcripts, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"\n{GREY}run archived to evals/runs/{label}/{OFF}")

    if args.save:
        args.save.write_text(json.dumps(transcripts, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"\n{GREY}answers written to {args.save}{OFF}")
    skipped = sum(result["passed"] is None for result in results.values())
    if failures or skipped:
        summary = []
        if failures:
            summary.append(f"{failures} case(s) failed")
        if skipped:
            summary.append(f"{skipped} case(s) skipped/error")
        print(f"\n{BOLD}{'; '.join(summary)}{OFF}")
    else:
        print(f"\n{BOLD}All cases passed{OFF}")
    return failures or (1 if skipped else 0)


if __name__ == "__main__":
    raise SystemExit(main())
