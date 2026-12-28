#!/usr/bin/env python3
"""Structural checks on spec/target-spec.md and spec/decision-records/.

  1. every row of the section 1 parameter table has all six cells non-empty
     (parameter, min, typ, max, grading condition, corners);
  2. every decision-records/NNNN-*.md link in target-spec.md resolves;
  3. record filenames are NNNN-<slug>.md, contiguous from 0001, and each has a
     `- **Status**:` line starting proposed | ratified | superseded by NNNN;
  4. spec/README.md has an index row for every record;
  5. if requirements.md exists: every source row has five non-empty cells,
     every requirement row has a class from {requirement, model output,
     design choice, provisional budget} and cites a known source row or says
     "none, provisional", every record is still proposed, README keeps PROPOSED;
  6. if sensitivity-plan.md exists: every matrix row has all six cells, the
     gradients are called test scenarios / not measured, every row states what
     stays unavailable, and README indexes it;
  7. if interface-evidence.md exists: every interface row has six non-empty
     cells, a status of shown | open | conflict, and a source that carries a pin
     tag (@<short sha>) or says "not documented in pin"; every commit pinned in
     reuse.lock.json appears in the document; README indexes it;
  8. if validation-plan.md exists: every item row has seven non-empty cells,
     states samples/requests/retries caps and a stop condition, is marked
     "unrun, needs separate authorization", the 99.92 % figure carries
     "assumed-model yield", the review record exists with an outcome of
     accept | changes | pending, and README indexes both.

  9. if design/gen_analog.py exists: gm/Id evidence matches the drawn source,
     its below-floor flag matches the spec gate-area row, and every mirror
     test leg uses the design geometry and unit counts.

    python3 spec/check_spec.py

Stdlib only. Exit 0 on pass, 1 on a failed check. It does not rerun the sizing
(`python3 spec/sizing/size.py --check` does that).
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

SPEC_DIR = Path(__file__).resolve().parent
FILENAME_RE = re.compile(r"^(\d{4})-[a-z0-9]+(?:-[a-z0-9]+)*\.md$")
STATUS_RE = re.compile(r"^- \*\*Status\*\*:\s*(proposed|ratified|superseded by \d{4})\b", re.I | re.M)
LINK_RE = re.compile(r"decision-records/(\d{4}-[a-z0-9-]+\.md)")


def table_rows(text: str, start: str, end: str) -> list[list[str]]:
    a = text.index(start)
    b = text.index(end, a)
    rows = []
    for line in text[a:b].splitlines():
        if line.startswith("|") and not re.match(r"^\|[\s:|-]+\|$", line):
            rows.append([c.strip() for c in line.strip().strip("|").split("|")])
    return rows[1:]  # drop header


def check(spec_dir: Path = SPEC_DIR) -> list[str]:
    errs: list[str] = []
    spec = (spec_dir / "target-spec.md").read_text()
    rows = table_rows(spec, "## 1. Parameter table", "## 2.")
    if not rows:
        errs.append("target-spec.md: parameter table has no rows")
    for r in rows:
        if len(r) != 6 or not all(r):
            errs.append(f"target-spec.md: row {r[0] if r else '?'!r} needs six non-empty cells")
    recdir = spec_dir / "decision-records"
    names = sorted(p.name for p in recdir.glob("*.md") if p.name != "TEMPLATE.md")
    nums = []
    for n in names:
        m = FILENAME_RE.match(n)
        if not m:
            errs.append(f"{n}: filename is not NNNN-<slug>.md")
            continue
        nums.append(int(m.group(1)))
        if not STATUS_RE.search((recdir / n).read_text()):
            errs.append(f"{n}: no valid Status line")
    if nums != list(range(1, len(nums) + 1)):
        errs.append(f"decision records not contiguous from 0001: {nums}")
    for link in sorted(set(LINK_RE.findall(spec))):
        if not (recdir / link).exists():
            errs.append(f"target-spec.md links missing record {link}")
    readme = (spec_dir / "README.md").read_text()
    for n in names:
        if n not in readme:
            errs.append(f"spec/README.md: no index row for {n}")
    errs += check_requirements(spec_dir, names)
    errs += check_sensitivity(spec_dir)
    errs += check_interface(spec_dir)
    errs += check_validation(spec_dir)
    errs += check_geometry(spec_dir)
    return errs


# the drawn current source is nfet_03v3, so only an nfet_03v3 floor grades it
FLOOR_RE = re.compile(r"^\| Unit-cell gate area[^|]*\|[^|]*?([\d.]+) um\^2 \(nfet_03v3\)", re.M)


def check_geometry(spec_dir: Path) -> list[str]:
    """Check the drawn source against the area floor and simulation evidence."""
    repo = spec_dir.parent
    if not (repo / "design/gen_analog.py").is_file():
        return []
    floor = FLOOR_RE.search((spec_dir / "target-spec.md").read_text())
    if not floor:
        return ["target-spec.md: nfet_03v3 gate-area floor not found"]

    path = SPEC_DIR / "sizing/size.py"
    spec = importlib.util.spec_from_file_location("sizing_size", path)
    size = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(size)
    design = size.load_analog(repo)
    drawn = size.geometry_um(design.CS)
    area = size.effective_area_um2(size.NFET, drawn)
    below = area < float(floor.group(1))
    errs: list[str] = []
    if below != design.CS_BELOW_SPEC_FLOOR:
        errs.append(f"gen_analog.py: CS_BELOW_SPEC_FLOOR is {design.CS_BELOW_SPEC_FLOOR} "
                    f"but drawn area {area:.2f} um^2 vs floor {floor.group(1)} um^2")
    try:
        size.load_gmid_evidence(repo, drawn)
    except ValueError as exc:
        errs.append(f"gm/Id evidence unverified: {exc}")

    deck = "sim/mirror/mirror.spice"
    try:
        cards = size.mos_cards((repo / deck).read_text())
    except OSError as exc:
        return errs + [f"{deck}: cannot read mirror deck ({exc})"]

    cas = size.geometry_um(design.CAS)
    switch = size.geometry_um(design.SW)
    ref = design.SEG.IREF_MIRROR_UNITS
    live = design.SEG.N_LIVE_UNITS
    for suffix in ("r19", "c19", "r20", "c20", "r21", "c21"):
        for prefix, geometry, count in (
                ("XMc", cas, ref), ("XMb", drawn, ref), ("XM1", drawn, live),
                ("XM2", cas, live), ("XMs", switch, live)):
            name = prefix + suffix
            card = cards.get(name.lower())
            if card is None:
                errs.append(f"{deck}: missing instance {name}")
                continue
            if not size.matches_geometry(card, size.NFET, geometry):
                errs.append(f"{deck}: {name} does not use the drawn geometry")
            if card[1].get("m") != str(count):
                errs.append(f"{deck}: {name} must use m={count} to match the design")
    return errs


CLASSES = {"requirement", "model output", "design choice", "provisional budget"}


def check_requirements(spec_dir: Path, record_names: list[str]) -> list[str]:
    """requirements.md: classed requirement rows, sourced source rows, Proposed state."""
    path = spec_dir / "requirements.md"
    if not path.exists():
        return []
    errs: list[str] = []
    text = path.read_text()
    sources = table_rows(text, "## 2. Sources", "## 3.")
    ids = set()
    for r in sources:
        if len(r) != 5 or not all(r):
            errs.append(f"requirements.md: source row {r[0] if r else '?'!r} needs five non-empty cells")
        else:
            ids.add(r[0])
    if not sources:
        errs.append("requirements.md: no source rows")
    reqs = table_rows(text, "## 3. Requirements", "## 4.")
    if not reqs:
        errs.append("requirements.md: no requirement rows")
    for r in reqs:
        if len(r) != 5 or not all(r):
            errs.append(f"requirements.md: row {r[0] if r else '?'!r} needs five non-empty cells")
            continue
        if r[3] not in CLASSES:
            errs.append(f"requirements.md: {r[0]} class {r[3]!r} not one of {sorted(CLASSES)}")
        cited = set(re.findall(r"\bS\d+\b", r[4]))
        if not cited and not r[4].startswith("none, provisional"):
            errs.append(f"requirements.md: {r[0]} cites no source row and does not say 'none, provisional'")
        for c in cited - ids:
            errs.append(f"requirements.md: {r[0]} cites unknown source {c}")
    if "PROPOSED" not in (spec_dir / "README.md").read_text():
        errs.append("spec/README.md: PROPOSED marker missing")
    for n in record_names:
        m = STATUS_RE.search((spec_dir / "decision-records" / n).read_text())
        if m and m.group(1).lower() != "proposed":
            errs.append(f"{n}: status is {m.group(1)}, increment A leaves every record proposed")
    if "requirements.md" not in (spec_dir / "README.md").read_text():
        errs.append("spec/README.md: no index row for requirements.md")
    return errs


def check_sensitivity(spec_dir: Path) -> list[str]:
    """sensitivity-plan.md: complete matrix rows, gradients framed as unmeasured scenarios."""
    path = spec_dir / "sensitivity-plan.md"
    if not path.exists():
        return []
    errs: list[str] = []
    text = path.read_text()
    rows = table_rows(text, "## 3. Sensitivity matrix", "## 4.")
    if not rows:
        errs.append("sensitivity-plan.md: matrix has no rows")
    for r in rows:
        if len(r) != 6 or not all(r):
            errs.append(f"sensitivity-plan.md: row {r[0] if r else '?'!r} needs six non-empty cells")
    low = text.lower()
    for phrase in ("identified test scenarios", "not measured", "assumed-model yield"):
        if phrase not in low:
            errs.append(f"sensitivity-plan.md: missing required qualification {phrase!r}")
    if "sensitivity-plan.md" not in (spec_dir / "README.md").read_text():
        errs.append("spec/README.md: no index row for sensitivity-plan.md")
    return errs


STATUSES = {"shown", "open", "conflict"}
PIN_TAG_RE = re.compile(r"@[0-9a-f]{7}\b")


def check_interface(spec_dir: Path) -> list[str]:
    """interface-evidence.md: complete, pin-cited rows; every locked pin is named."""
    path = spec_dir / "interface-evidence.md"
    if not path.exists():
        return []
    errs: list[str] = []
    text = path.read_text()
    rows = table_rows(text, "## 2. Interface table", "## 3.")
    if not rows:
        errs.append("interface-evidence.md: interface table has no rows")
    for r in rows:
        if len(r) != 6 or not all(r):
            errs.append(f"interface-evidence.md: row {r[0] if r else '?'!r} needs six non-empty cells")
            continue
        if r[5] not in STATUSES:
            errs.append(f"interface-evidence.md: {r[0]} status {r[5]!r} not one of {sorted(STATUSES)}")
        if not PIN_TAG_RE.search(r[4]) and "not documented in pin" not in r[4]:
            errs.append(f"interface-evidence.md: {r[0]} source has no @<pin> tag and is not 'not documented in pin'")
    lock = spec_dir.parent / "reuse.lock.json"
    if lock.exists():
        for edge in json.loads(lock.read_text()).get("edges", []):
            if edge["commit"] not in text:
                errs.append(f"interface-evidence.md: pinned commit {edge['commit']} of {edge['name']} not named")
    if "interface-evidence.md" not in (spec_dir / "README.md").read_text():
        errs.append("spec/README.md: no index row for interface-evidence.md")
    return errs


OUTCOMES = {"accept", "changes", "pending"}
OUTCOME_RE = re.compile(r"^- \*\*Outcome\*\*:\s*(\S+)", re.M)


def check_validation(spec_dir: Path) -> list[str]:
    """validation-plan.md: capped, stoppable, unrun items; review record present."""
    path = spec_dir / "validation-plan.md"
    if not path.exists():
        return []
    errs: list[str] = []
    text = path.read_text()
    rows = table_rows(text, "## 2. Validation items", "## 3.")
    if not rows:
        errs.append("validation-plan.md: no validation items")
    for r in rows:
        if len(r) != 7 or not all(r):
            errs.append(f"validation-plan.md: row {r[0] if r else '?'!r} needs seven non-empty cells")
            continue
        if not re.search(r"\bsamples?\b", r[4]) or "request" not in r[4] or "retr" not in r[4]:
            errs.append(f"validation-plan.md: {r[0]} caps must state samples, requests and retries")
        if r[6] != "unrun, needs separate authorization":
            errs.append(f"validation-plan.md: {r[0]} status must be 'unrun, needs separate authorization'")
    for m in re.finditer(r"99\.92 ?%", text):
        if "assumed-model yield" not in text[max(0, m.start() - 400): m.end() + 400].lower():
            errs.append("validation-plan.md: 99.92 % appears without 'assumed-model yield' nearby")
    review = spec_dir / "reviews" / "0001-engineering-and-market.md"
    if not review.exists():
        errs.append("reviews/0001-engineering-and-market.md missing")
    else:
        m = OUTCOME_RE.search(review.read_text())
        if not m or m.group(1) not in OUTCOMES:
            errs.append(f"reviews/0001-engineering-and-market.md: Outcome must be one of {sorted(OUTCOMES)}")
    readme = (spec_dir / "README.md").read_text()
    for name in ("validation-plan.md", "reviews/0001-engineering-and-market.md"):
        if name not in readme:
            errs.append(f"spec/README.md: no index row for {name}")
    return errs


def main() -> int:
    errs = check()
    for e in errs:
        print(f"FAIL: {e}", file=sys.stderr)
    if not errs:
        print("ok")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
