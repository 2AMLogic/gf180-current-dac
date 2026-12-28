#!/usr/bin/env python3
"""Check the committed digital STA records against the DR-0008 corner list.

T1 item 5 (digital) rests on the `klt sta` records under `verification/sta/`,
and nothing tied those records to the corner list, the budget or the routed
implementation they claim to cover. This check does, from checked-in files
only (stdlib; no klt, PDK, network or tool run), and fails unless:

- `verification/sta/request.json` declares exactly the 3.3 V-family corner
  table of DR-0008, and both STA requests carry DR-0008's clock port, period
  and effective I/O delays (the reports omit the I/O delays, so the request
  is their source). The table shows requested input slew and output load.
  Requests with unverifiable driving cells cannot earn coverage. Neither run
  excludes decoder data inputs from timing;
- the five-corner standalone report holds one row per declared corner with a
  constrained, complete setup and a hold result (no `1e+39` sentinel), and
  the SPEF/SDF report holds one supplemental row at the nominal corner.
  Each corner has successful constraint checks and a distinct engine run.
  Each worst path connects timing points in the routed decoder and agrees with
  its engine check role and aggregate slack. Both runs match the routed
  design's nominal Liberty deck by name and digest, as well as its cell
  library, PDK variant, PDK version, engine and build;
- both runs use ideal clocks without uncertainty. The standalone run has
  zero wire RC, and the nominal run records complete annotation with the
  documented routed SPEF and an SDF export matching the retained copy;
- both reports analysed the committed `layout/pnr/dac_digital.def` (path and
  `provenance.input.content_hash`), and the as-built netlist the functional
  request selects is the one the STA README pairs with that DEF, by content
  hash, so a substituted netlist with the same top-level module fails.

It grades no slack: DR-0008 is `proposed`, so numerical acceptance and the
graded citation wait on spec ratification (#2). Run `python3
scripts/check_decoder_sta_coverage.py` from anywhere to print the coverage
table and exit 0, or exit 1 with `FAIL` lines naming the offending corner
or artifact. An optional positional argument re-points the check at another
tree root, for the tests.
"""

import hashlib
import json
import math
import posixpath
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DR = "spec/decision-records/0008-digital-io-timing-budget.md"
STA_README = "verification/sta/README.md"
DEF = "layout/pnr/dac_digital.def"
PNR_REQUEST = "layout/pnr/request.json"
PNR_REPORT = "layout/pnr/dac_digital.report.json"
ASBUILT_V = "layout/pnr/dac_digital.asbuilt.v"
ASBUILT_REQUEST = "verification/functional/dac_digital.asbuilt.request.json"
STANDALONE, SPEF_SDF = "standalone", "spef/sdf"
RUNS = (
    (STANDALONE, "verification/sta/request.json",
     "verification/sta/dac_digital.report.json"),
    (SPEF_SDF, "verification/sta/sdf.request.json",
     "verification/sta/dac_digital.sdf.report.json"),
)
SPEF = "verification/sta/dac_digital.spef"
NOMINAL_CORNER = "tt_025C_3v30"
SDF_FILENAME = f"{Path(DEF).stem}.{NOMINAL_CORNER}.sdf"
EXPORTED_SDF = f"verification/sta/.klt/sta/{SDF_FILENAME}"
RETAINED_SDF = f"verification/functional/{SDF_FILENAME}"
# DR-0008 defines the decoder boundary and times it relative to clk.
CLOCK_PORT = "clk"
DELAY_PORTS = {
    "input": {f"din[{i}]" for i in range(10)},
    "output": {f"{bus}[{i}]" for bus, width in (("t_q", 63), ("b_q", 4))
               for i in range(width)},
}
INPUTS = (
    DR, STA_README, DEF, PNR_REQUEST, PNR_REPORT, ASBUILT_V, ASBUILT_REQUEST,
    SPEF, RETAINED_SDF,
    *(path for _, request, report in RUNS for path in (request, report)),
)
PAIRING = ((DEF, "layout/pnr/dac_digital.def"),
           (ASBUILT_V, "dac_digital.asbuilt.v"))
FAMILY = ("3v00", "3v30", "3v60")
SENTINEL = 1e30
# klt's worst-path consistency tolerance, in ns.
PATH_SLACK_TOLERANCE = 1e-4
COLUMNS = ("run", "corner", "voltage", "setup", "hold", "clock", "io in/out",
           "interconnect")
CORNER_RE = re.compile(r"^[a-z]{2}_n?\d+C_(\d)v(\d{2})$")
SHA256_RE = re.compile(r"sha256:[0-9a-f]{64}")
# A Markdown declaration can wrap within a paragraph.
INLINE_SPACE = r"[ \t]*(?:\n[ \t]*)?"
BUDGET_ROWS = (
    ("clock_period_ns", "clock period"),
    ("input_delay_ns", "input arrival window"),
    ("output_delay_ns", "required output time"),
)


def _read(root, rel, errors):
    try:
        return (root / rel).read_text()
    except (OSError, UnicodeError) as exc:
        errors.append(f"{rel}: unreadable: {exc}")
        return None


def _load(root, rel, errors):
    text = _read(root, rel, errors)
    if text is None:
        return None
    try:
        doc = json.loads(text)
    except ValueError as exc:
        errors.append(f"{rel}: invalid JSON: {exc}")
        return None
    if not isinstance(doc, dict):
        errors.append(f"{rel}: not a JSON object")
        return None
    return doc


def _field(doc, dotted_name):
    for key in dotted_name.split("."):
        if not isinstance(doc, dict):
            return None
        doc = doc.get(key)
    return doc


def _check_routed_fields(rel, doc, route_rel, route, fields, errors):
    """Match identifiers to the P&R record that produced the DEF."""
    if route is None:
        return
    for field in fields:
        expected = _field(route, field)
        actual = _field(doc, field)
        if not isinstance(expected, str) or not expected.strip():
            errors.append(f"{route_rel}: missing or invalid `{field}` "
                          f"for comparison with {rel}")
        elif actual != expected:
            errors.append(f"{rel}: `{field}` is {actual!r}, "
                          f"but {route_rel} records {expected!r}")


def _number(value):
    return type(value) is int or isinstance(value, float) and math.isfinite(value)


def _same(a, b):
    return _number(a) and _number(b) and a == b


def _disabled(value):
    """KLT treats an omitted or null request flag as false."""
    return value is None or value is False


def _resolve(rel, value):
    """`value` as a repo-relative path, resolved against `rel`'s directory."""
    if (not isinstance(value, str) or not value or value.startswith("$")
            or posixpath.isabs(value)):
        return None
    path = posixpath.normpath(posixpath.join(posixpath.dirname(rel), value))
    return None if path.startswith("..") else path


def _check_repo_path(record, field, expected, where, errors):
    path, scope = _field(record, "path"), _field(record, "scope")
    if path != expected or scope != "repo":
        errors.append(f"{where}: `{field}.path` is {path!r} and `{field}.scope` "
                      f"is {scope!r}, expected {expected!r} with scope 'repo'")


def _supply(corner):
    m = CORNER_RE.match(corner) if isinstance(corner, str) else None
    return f"{m.group(1)}v{m.group(2)}" if m else None


def voltage(corner):
    supply = _supply(corner)
    if supply is None:
        return None
    volts, cents = supply.split("v")
    return f"{int(volts)}.{cents} V"


def _active_markdown_lines(text):
    """Keep top-level prose and tables, omitting comments and examples."""
    fence = ""
    in_comment = False
    for line in text.splitlines():
        if fence:
            if re.fullmatch(rf" {{0,3}}{fence[0]}{{{len(fence)},}}[ \t]*", line):
                fence = ""
            yield ""
            continue
        if not in_comment and (line.expandtabs().startswith("    ")
                               or line.lstrip().startswith(">")):
            yield ""
            continue
        opener = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if opener and not in_comment:
            fence = opener[1]
            yield ""
            continue
        visible = ""
        while line:
            if in_comment:
                _, end, line = line.partition("-->")
                in_comment = not end
            else:
                prefix, start, line = line.partition("<!--")
                visible += prefix
                in_comment = bool(start)
        yield visible


def _table(section, header, errors):
    """Read a unique pipe table with the given leading column names."""
    lines = []
    for line in section.splitlines():
        if "|" in line and not line.expandtabs().startswith("    "):
            cells = line.strip().removeprefix("|").removesuffix("|").split("|")
            lines.append([cell.strip() for cell in cells])
        else:
            lines.append([])
    tables = []
    for i, (cells, separator) in enumerate(zip(lines, lines[1:])):
        if (cells[:len(header)] != header or len(separator) != len(cells)
                or not all(re.fullmatch(r":?-+:?", cell) for cell in separator)):
            continue
        rows = []
        for row in lines[i + 2:]:
            if not row:
                break
            rows.append(row)
        tables.append(rows)
    label = "| " + " | ".join(header) + " | ..."
    if len(tables) > 1:
        errors.append(f"{DR}: multiple `{label}` tables in the Decision section")
    elif not tables or not tables[0]:
        errors.append(f"{DR}: no `{label}` table with data in the Decision section")
    else:
        return tables[0]
    return None


def _section(text, title, rel, errors, *, suffix="", boundary_depth=2):
    """Find one level-two heading and its text in visible Markdown."""
    # Underlined Markdown headings also start a new section.
    text = re.sub(
        r"^ {0,3}([^#\s][^\n]*)\n {0,3}(=+|-+)[ \t]*$",
        lambda m: ("# " if m[2][0] == "=" else "## ") + m[1], text, flags=re.M,
    )
    heading = re.escape(title)
    if suffix:
        heading += rf"(?:{re.escape(suffix)})?"
    sections = re.split(rf"^ {{0,3}}##[ \t]+{heading}(?:[ \t]+#+)?[ \t]*$",
                        text, flags=re.M)
    if len(sections) != 2:
        errors.append(f"{rel}: expected one `## {title}` section, found {len(sections) - 1}")
        return None
    return re.split(rf"^ {{0,3}}#{{1,{boundary_depth}}}(?:[ \t]|$)", sections[1],
                    maxsplit=1, flags=re.M)[0]


def _readme_section(root, title, errors, *, suffix=""):
    text = _read(root, STA_README, errors)
    if text is None:
        return None
    visible = "\n".join(_active_markdown_lines(text))
    return _section(visible, title, STA_README, errors, suffix=suffix, boundary_depth=6)


def _documented_digest(section, title, label, declaration, errors):
    if section is None:
        return None
    matches = list(re.finditer(declaration, section))
    where = f"{STA_README}: `{label}` in the {title} section"
    if len(matches) != 1:
        errors.append(f"{where}: expected one sha256 declaration, found {len(matches)}")
        return None
    value = re.match(INLINE_SPACE + r"`([0-9a-f]{64})`", section[matches[0].end():])
    if value is None:
        errors.append(f"{where}: missing or invalid sha256 digest")
        return None
    return value[1]


def _sha256(root, rel, errors):
    try:
        return hashlib.sha256((root / rel).read_bytes()).hexdigest()
    except OSError as exc:
        errors.append(f"{rel}: unreadable: {exc}")
        return None


def _check_dr(root, errors):
    text = _read(root, DR, errors)
    if text is None:
        return None
    text = "\n".join(_active_markdown_lines(text))
    decision = _section(text, "Decision", DR, errors)
    if decision is None:
        return None
    rows = _table(decision, ["corner"], errors)
    fields = _table(decision, ["Field", "Value"], errors)
    if rows is None or fields is None:
        return None
    corners = []
    for row in rows:
        corner = row[0].strip("`")
        if _supply(corner) not in FAMILY:
            errors.append(
                f"{DR}: corner {corner!r} is not one of the 3.3 V-family "
                f"supplies {'/'.join(FAMILY)}"
            )
        if corner in corners:
            errors.append(f"{DR}: corner {corner!r} is listed twice")
        corners.append(corner)
    budget = {}
    unreadable = []
    for key, label in BUDGET_ROWS:
        matches = [row for row in fields
                   if row[0].partition(",")[0].strip().casefold() == label]
        if len(matches) > 1:
            errors.append(f"{DR}: duplicate decision table rows for `{key}`")
            continue
        value = matches[0][1] if matches and len(matches[0]) > 1 else ""
        if key == "output_delay_ns":
            value = re.sub(r"^valid\s+", "", value)
        m = re.match(r"(\d+(?:\.\d+)?)\s*ns\b", value)
        if m:
            budget[key] = float(m.group(1))
        else:
            unreadable.append(f"`{key}`")
    if unreadable:
        errors.append(
            f"{DR}: cannot read the decision table rows for "
            + ", ".join(unreadable)
        )
    status = re.search(r"^\-\s*\*\*Status\*\*:\s*(\S+)", text, re.M)
    return {"corners": corners, "budget": budget,
            "status": status.group(1) if status else "unknown"}


def _effective_delays(constraints, side, expected, rel, errors):
    """Resolve KLT's scalar default only for ports absent from the map."""
    bounds = ("min_ns", "max_ns")
    ports = DELAY_PORTS[side]
    key = f"{side}_delays"
    field = f"constraints.{key}"
    overrides = constraints.get(key)
    if overrides is None:
        overrides = {}
    if not isinstance(overrides, dict):
        errors.append(f"{rel}: `{field}` must map port names to delay bounds")
        overrides = {}

    scalar_key = f"{side}_delay_ns"
    scalar = constraints.get(scalar_key)
    unmapped = sorted(ports - overrides.keys())
    if scalar is not None and (not _number(scalar) or scalar < 0):
        errors.append(f"{rel}: `constraints.{scalar_key}` must be a finite "
                      f"non-negative number, found {scalar!r}")
    elif unmapped:
        if scalar is None:
            errors.append(f"{rel}: missing `constraints.{scalar_key}` leaves "
                          f"{', '.join(unmapped)} unconstrained")
        elif expected is not None and not _same(scalar, expected):
            errors.append(f"{rel}: `constraints.{scalar_key}` is {scalar!r}, "
                          f"but DR-0008 sets it to {expected!r} for "
                          f"{', '.join(unmapped)}")
    effective = {port: (scalar, scalar) for port in unmapped}
    for port, delays in overrides.items():
        where = f"{field}[{port!r}]"
        if port not in ports:
            errors.append(f"{rel}: `{where}` must name a DR-0008 {side} port")
            continue
        if not isinstance(delays, dict) or delays.keys() - bounds:
            errors.append(f"{rel}: `{where}` must contain only "
                          "`min_ns` and `max_ns` bounds")
            effective[port] = (None, None)
            continue
        effective[port] = (delays.get("min_ns"), delays.get("max_ns"))
        for bound, value in zip(bounds, effective[port]):
            if expected is not None and not _same(value, expected):
                actual = f"{value!r} ns" if bound in delays else "unconstrained"
                errors.append(f"{rel}: `{where}.{bound}` is {actual}; "
                              f"DR-0008 requires {expected} ns")
    return effective


def _slew_or_load_text(constraints, side, rel, errors):
    """Show effective input slews (ns) or output loads (pF) from the request."""
    if side == "input":
        scalar_key, map_key = "input_transition_ns", "input_transitions"
        label, unit = "input slew", "ns"
    else:
        scalar_key, map_key = "output_load_pf", "output_loads"
        label, unit = "output load", "pF"

    before = len(errors)
    default = constraints.get(scalar_key)
    overrides = constraints.get(map_key)
    if overrides is None:
        overrides = {}
    if not isinstance(overrides, dict):
        errors.append(f"{rel}: `constraints.{map_key}` must map {side} port names to numbers")
        overrides = {}

    ports = DELAY_PORTS[side]
    fields = [(scalar_key, default)] if default is not None else []
    for port, value in overrides.items():
        field = f"{map_key}[{port!r}]"
        if port not in ports:
            errors.append(f"{rel}: `constraints.{field}` must name a DR-0008 {side} port")
        fields.append((field, value))
    for field, value in fields:
        try:
            valid = _number(value) and value >= 0 and math.isfinite(value)
        except OverflowError:
            valid = False
        if not valid:
            errors.append(f"{rel}: `constraints.{field}` must be a finite "
                          f"non-negative number, found {value!r}")
    if len(errors) != before:
        return f"invalid {label}s"
    if not fields:
        return None

    parts = []
    if default is not None and ports - overrides.keys():
        kind = "default " if overrides else ""
        parts.append(f"{kind}{default} {unit}")
    parts.extend(f"{port}={value} {unit}" for port, value in sorted(overrides.items()))
    return f"{label} {', '.join(parts)} (request)"


def _check_driving_cells(constraints, rel, errors):
    """Withhold coverage when the applied Liberty driver cannot be verified offline."""
    entries = []
    if constraints.get("driving_cell") is not None:
        entries.append(("driving_cell", constraints["driving_cell"]))
    overrides = constraints.get("driving_cells")
    if isinstance(overrides, dict):
        entries.extend((f"driving_cells[{port!r}]", cell) for port, cell in overrides.items())
    elif overrides is not None:
        errors.append(f"{rel}: `constraints.driving_cells` must map input ports to driving cells")

    for field, cell in entries:
        if not isinstance(cell, dict):
            errors.append(f"{rel}: `constraints.{field}` must contain a Liberty cell and pin")
            continue
        for key in ("cell", "pin"):
            if not cell.get(key):
                errors.append(f"{rel}: `constraints.{field}.{key}` is required")
                break
        else:
            errors.append(f"{rel}: `constraints.{field}` requests {cell!r}. "
                          "The retained STA records cannot verify this driving cell and pin")


def _check_false_paths(exclusions, rel, field, errors):
    # The only non-clock inputs in dac_digital are the DR-0008 data ports.
    if exclusions is not None and exclusions != []:
        errors.append(
            f"{rel}: `{field}` is {exclusions!r}; "
            "DR-0008 requires timing all decoder data inputs"
        )


def _request_clock(constraints, run, rel, budget, errors):
    port = constraints.get("clock_port")
    period = constraints.get("clock_period_ns")
    port_field, period_field = "constraints.clock_port", "constraints.clock_period_ns"
    if constraints.get("clock_groups") is not None:
        errors.append(f"{rel}: DR-0008's single clock cannot use `constraints.clock_groups`")
    clocks = constraints.get("clocks")
    if clocks is not None:
        if run == STANDALONE:
            errors.append(f"{rel}: the layout pin uses scalar clock constraints "
                          "and does not support `constraints.clocks`")
        elif port is not None or period is not None:
            errors.append(f"{rel}: `constraints.clocks` conflicts with the "
                          "clock_port/clock_period_ns shorthand")
        elif (not isinstance(clocks, list) or len(clocks) != 1
              or not isinstance(clocks[0], dict)
              or clocks[0].keys() != {"port", "period_ns"}):
            errors.append(f"{rel}: `constraints.clocks` must contain exactly "
                          "one clock with fields `port` and `period_ns`")
            return None, None
        else:
            port, period = clocks[0]["port"], clocks[0]["period_ns"]
            port_field = "constraints.clocks[0].port"
            period_field = "constraints.clocks[0].period_ns"
    if port != CLOCK_PORT:
        errors.append(f"{rel}: `{port_field}` is {port!r}, but DR-0008 "
                      f"defines the I/O budget relative to {CLOCK_PORT!r}")
    expected = budget.get("clock_period_ns")
    if not _number(period) or period <= 0:
        errors.append(f"{rel}: `{period_field}` must be a positive period in ns, "
                      f"found {period!r}")
    elif expected is not None and not _same(period, expected):
        errors.append(f"{rel}: `{period_field}` is {period!r}, "
                      f"but DR-0008 sets it to {expected!r}")
    return port, period


def _check_request(root, run, rel, budget, errors):
    doc = _load(root, rel, errors)
    if doc is None:
        return None
    pdk = doc.get("pdk")
    constraints = doc.get("constraints")
    pdk = pdk if isinstance(pdk, dict) else {}
    constraints = constraints if isinstance(constraints, dict) else {}
    if pdk.get("corner") is not None and pdk.get("corners") is not None:
        errors.append(f"{rel}: `pdk.corner` and `pdk.corners` are mutually exclusive")
    if "verilog" in doc:
        errors.append(f"{rel}: routed STA requires `def` as its only geometry input "
                      f"but also specifies `verilog` {doc['verilog']!r}")
    route = _load(root, PNR_REQUEST, errors)
    _check_routed_fields(rel, doc, PNR_REQUEST, route, ("pdk.cell_library",), errors)
    port, period = _request_clock(constraints, run, rel, budget, errors)
    geometry = doc.get("geometry_source")
    request = {
        "corners": pdk.get("corners"),
        "cell_library": pdk.get("cell_library"),
        "def": _resolve(rel, doc.get("def")),
        "spef": _resolve(rel, doc.get("spef")),
        "sdf": doc.get("sdf"),
        "toplevel": doc.get("hdl_toplevel"),
        "geometry_source": "routed" if geometry is None else geometry,
        "clock_port": port,
        "clock_period_ns": period,
    }
    _check_false_paths(constraints.get("false_path_from"), rel,
                       "constraints.false_path_from", errors)
    before = len(errors)
    request["delays"] = {
        side: _effective_delays(constraints, side, budget.get(f"{side}_delay_ns"),
                                rel, errors)
        for side in DELAY_PORTS
    }
    if len(errors) != before:
        request["io_text"] = "invalid I/O delay overrides"
    elif "input_delay_ns" in budget and "output_delay_ns" in budget:
        request["io_text"] = (f"{budget['input_delay_ns']}/"
                              f"{budget['output_delay_ns']} ns")
    else:
        request["io_text"] = "unknown I/O budget"
    for side in DELAY_PORTS:
        text = _slew_or_load_text(constraints, side, rel, errors)
        if text is not None:
            request["io_text"] += f", {text}"
    before = len(errors)
    _check_driving_cells(constraints, rel, errors)
    if len(errors) != before:
        request["io_text"] += ", unverified driving cell (request)"
    if request["def"] is None:
        errors.append(f"{rel}: `def` does not name a path inside the tree")
    if doc.get("spef") is not None and request["spef"] is None:
        errors.append(f"{rel}: `spef` does not name a single SPEF inside the tree")
    if not _disabled(constraints.get("propagated_clock")):
        errors.append(
            f"{rel}: ideal clock requires `constraints.propagated_clock` "
            "to be false, null or omitted"
        )
    uncertainty = constraints.get("clock_uncertainty_ns")
    if uncertainty is not None:
        errors.append(
            f"{rel}: `constraints.clock_uncertainty_ns` is {uncertainty!r}; "
            f"the timing basis in {STA_README} requires it omitted or null"
        )
    for key in ("wire_load_model", "wire_load_mode"):
        if constraints.get(key) is not None:
            errors.append(f"{rel}: routed DEF cannot use `constraints.{key}`")
    return request


def _check_pairing(root, errors):
    """The committed DEF and as-built netlist are the README's documented
    pair. Returns their sha256 hex digests (None where unreadable)."""
    section = _readme_section(root, "Geometry", errors)
    hashes = {}
    for path, label in PAIRING:
        got = _sha256(root, path, errors)
        hashes[path] = got
        declaration = rf"`{re.escape(label)}`{INLINE_SPACE}\(sha256\b"
        want = _documented_digest(section, "Geometry", label, declaration, errors)
        if want is not None and got is not None and got != want:
            errors.append(
                f"{path}: committed sha256:{got} is not the `{label}` digest "
                f"documented in {STA_README} (sha256:{want})"
            )
    return hashes


def _check_netlist_selection(root, errors):
    """The as-built request selects the as-built netlist exactly once. Returns
    (the request's `hdl_toplevel`, the netlist's module name); either is None
    where unreadable. The per-run toplevel comparison is `_check_toplevel`."""
    doc = _load(root, ASBUILT_REQUEST, errors)
    if doc is None:
        return None, None
    sources = doc.get("sources")
    if not isinstance(sources, list):
        errors.append(f"{ASBUILT_REQUEST}: `sources` is not a list")
        return None, None
    selected = [p for p in (_resolve(ASBUILT_REQUEST, s) for s in sources)
                if p is not None]
    if selected.count(ASBUILT_V) != 1:
        errors.append(
            f"{ASBUILT_REQUEST}: selects {ASBUILT_V} "
            f"{selected.count(ASBUILT_V)} times; the as-built netlist must be "
            "selected exactly once"
        )
    netlist = _read(root, ASBUILT_V, errors)
    m = (re.search(r"^\s*module\s+(\w+)", netlist, re.M)
         if netlist is not None else None)
    return doc.get("hdl_toplevel"), (m.group(1) if m else None)


def _check_toplevels(tops, selection, errors):
    """Compare each available run's STA toplevel (`tops`: run -> toplevel)
    with the as-built request's and the netlist's. One finding per fault,
    naming every run it affects. Returns run -> bool."""
    request_top, module = selection
    ok = {run: True for run in tops}
    for label, actual, where in (
            ("`hdl_toplevel`", request_top, ASBUILT_REQUEST),
            ("declares module", module, ASBUILT_V)):
        bad = [run for run, top in tops.items() if top != actual]
        for run in bad:
            ok[run] = False
        if bad:
            wanted = ", ".join(f"{run} run {tops[run]!r}" for run in bad)
            errors.append(f"{where}: {label} is {actual!r}, not the STA "
                          f"toplevel of the {wanted}")
    return ok


@dataclass
class DecoderRoute:
    net_names: set[str]
    capture_paths: set[tuple[str, str]]
    output_paths: set[tuple[str, str]]


def _decoder_route(root, errors):
    """Recover data-path connectivity from the pinned, flat decoder DEF."""
    text = _read(root, DEF, errors) or ""
    net_names = set()
    cells = defaultdict(dict)
    ports = {}
    # The connection list precedes routing attributes in each DEF net entry.
    sections = re.findall(r"^(?:SPECIAL)?NETS\s+\d+\s*;(.*?)^END (?:SPECIAL)?NETS",
                          text, re.M | re.S)
    for section in sections:
        for net, connections in re.findall(r"^[ \t]*-\s+(\S+)\s+([^;+]*)", section, re.M):
            net_names.add(net)
            for instance, pin in re.findall(r"\(\s*(\S+)\s+(\S+)\s*\)", connections):
                if instance == "PIN":
                    ports[pin] = net
                elif instance != "*":
                    cells[instance][pin] = net

    # Only combinational cells propagate a data input toward a capture pin.
    # The decoder library's combinational outputs are named Z or ZN.
    fanout = defaultdict(set)
    captures = defaultdict(set)
    launches = defaultdict(set)
    for instance, pins in cells.items():
        if {"CLK", "D", "Q"} <= pins.keys():
            captures[pins["D"]].add(f"{instance}/D")
            launches[pins["Q"]].update((f"{instance}/CLK", f"{instance}/Q"))
        else:
            output = pins.get("Z") or pins.get("ZN")
            if output:
                for net in set(pins.values()) - {output}:
                    fanout[net].add(output)

    capture_paths = set()
    for port in DELAY_PORTS["input"] & ports.keys():
        pending = [ports[port]]
        seen = set()
        while pending:
            net = pending.pop()
            if net not in seen:
                seen.add(net)
                capture_paths.update((port, pin) for pin in captures[net])
                pending.extend(fanout[net] - seen)
    # The as-built decoder wires each output directly to one flop Q.
    output_paths = {(pin, port) for port in DELAY_PORTS["output"] & ports.keys()
                    for pin in launches[ports[port]]}
    return DecoderRoute(net_names, capture_paths, output_paths)


def _spef_counts(root, selected, design_nets, errors):
    """Check the selected bytes and count distinct names as the pinned KLT does."""
    try:
        data = (root / selected).read_bytes()
    except OSError as exc:
        errors.append(f"{selected}: unreadable: {exc}")
        return None
    digest = hashlib.sha256(data).hexdigest()
    title = "Post-route SDF export"
    section = _readme_section(root, title, errors,
                              suffix=" ([`sdf.request.json`](sdf.request.json))")
    filename = re.escape(posixpath.basename(SPEF))
    declaration = rf"\[`{filename}`\]\({filename}\),{INLINE_SPACE}sha256\b"
    documented = _documented_digest(section, title, SPEF, declaration, errors)
    if documented is not None and digest != documented:
        errors.append(
            f"{selected}: SHA-256 {digest} differs from the routed SPEF digest "
            f"in {STA_README} ({documented})"
        )
    spef = data.decode("utf-8", errors="replace")
    name_map = re.search(r"^[ \t]*\*NAME_MAP[ \t]*\r?\n(.*?)(?=^[ \t]*\*[A-Za-z]|\Z)",
                         spef, re.M | re.S)
    aliases = {}
    if name_map:
        aliases = dict(re.findall(r"^[ \t]*(\*\d+)[ \t]+(\S+)", name_map[1], re.M))
    divider = re.search(r"^\*DIVIDER[ \t]+(\S)", spef, re.M)
    separator = divider[1] if divider else "/"
    names = set()
    for raw in re.findall(r"^\*D_NET[ \t]+(\S+)", spef, re.M):
        name = re.sub(r"\\(.)", r"\1", aliases.get(raw, raw))
        names.add(name.replace(separator, "/"))
    matched = len(names & design_nets)
    return {"nets_total": len(names), "nets_annotated": matched,
            "design_nets_total": len(design_nets), "design_nets_annotated": matched}


def _result(entry, check, where, route, errors):
    slack_key = "worst_slack_ns" if check == "setup" else "worst_hold_slack_ns"
    path_key = f"worst_{check}_path"
    path = entry.get(path_key)
    slack = entry.get(slack_key)
    if not _number(slack) or abs(slack) >= SENTINEL:
        detail = " (the unconstrained sentinel)" if _number(slack) else ""
        errors.append(
            f"{where}: no {check} result: `{slack_key}` is {slack!r}{detail}"
        )
        return False
    check_type = path.get("check_type") if isinstance(path, dict) else None
    if (check_type not in (check, f"output_{check}")
            or path.get("status") != "ok"):
        errors.append(
            f"{where}: `{path_key}` is missing or not a {check} "
            f"path: {path!r}"
        )
        return False
    unnamed = [key for key in ("startpoint", "endpoint")
               if not isinstance(path.get(key), str) or not path[key].strip()]
    if unnamed:
        for key in unnamed:
            errors.append(
                f"{where}: `{path_key}.{key}` must name a timing point, "
                f"found {path.get(key)!r}"
            )
        return False
    role = path.get("engine_check_role")
    expected_role = check_type.replace("_", " ")
    if role != expected_role:
        errors.append(
            f"{where}: `{path_key}.engine_check_role` is {role!r}, "
            f"expected {expected_role!r}"
        )
        return False
    start, end = path["startpoint"], path["endpoint"]
    output_check = check_type == f"output_{check}"
    valid_paths = route.output_paths if output_check else route.capture_paths
    if (start, end) not in valid_paths:
        expected = ("a launching flop and its decoder output" if output_check else
                    "a decoder data input and a reachable flop D pin")
        errors.append(f"{where}: `{path_key}.startpoint` {start!r} and "
                      f"`{path_key}.endpoint` {end!r} must identify {expected} "
                      f"in {DEF} for {role!r}")
        return False
    path_slack = path.get("slack_ns")
    if not _number(path_slack) or abs(path_slack) >= SENTINEL:
        errors.append(
            f"{where}: `{path_key}.slack_ns` must be finite and free of "
            f"the unconstrained sentinel, found {path_slack!r}"
        )
        return False
    consistent = path.get("consistent_with_aggregate")
    if (consistent is not True
            or abs(path_slack - slack) > PATH_SLACK_TOLERANCE):
        errors.append(
            f"{where}: `{path_key}.slack_ns` is {path_slack} ns, "
            f"`{slack_key}` is {slack} ns, and "
            f"`consistent_with_aggregate` is {consistent!r}; the flag must be "
            f"true and the values must agree within {PATH_SLACK_TOLERANCE:g} ns"
        )
        return False
    return True


def _check_engine_log(log, row, where, errors):
    log = log if isinstance(log, dict) else {}
    invocation = log.get("invocation_id")
    if isinstance(invocation, str) and re.fullmatch(r"[0-9a-f]{32}", invocation):
        row["invocation_id"] = invocation
    else:
        errors.append(f"{where}: invalid `engine_log.invocation_id` {invocation!r}")

    tag = f"{Path(DEF).stem}__{row['corner']}"
    script = f"sta_{tag}.tcl"
    if log.get("script_name") != script:
        errors.append(f"{where}: `engine_log.script_name` is "
                      f"{log.get('script_name')!r}, expected {script!r}")
    # External and unretained paths may be withheld. When recorded, the
    # filenames and log directory must identify this script and invocation.
    suffixes = {"script_path": script, "metrics_path": f"{tag}_metrics.json"}
    if "invocation_id" in row:
        directory = f"openroad-logs/{invocation}"
        suffixes.update(directory=directory, stdout_path=f"{directory}/stdout.log",
                        stderr_path=f"{directory}/stderr.log",
                        metadata_path=f"{directory}/invocation.json")
    for field, suffix in suffixes.items():
        record = log.get(field)
        path, scope = _field(record, "path"), _field(record, "scope")
        if record is None or (path is None and scope in ("external", "absent")):
            continue
        if (scope != "repo" or not isinstance(path, str) or _resolve("", path) != path
                or not (path == suffix or path.endswith("/" + suffix))):
            errors.append(f"{where}: `engine_log.{field}` records {record!r}, "
                          f"expected a repo-scoped path ending in {suffix!r}")
    outcome, returncode = log.get("outcome"), log.get("returncode")
    if outcome != "exited" or type(returncode) is not int or returncode != 0:
        errors.append(
            f"{where}: `engine_log` records outcome {outcome!r} and "
            f"returncode {returncode!r}; expected 'exited' and integer 0"
        )


def _check_corner(root, entry, row, request, source, label, run_valid,
                  routed_provenance, decoder, spef_counts, errors):
    corner = row["corner"]
    where = f"{label} corner {corner!r}"
    before = len(errors)
    if entry.get("timing_status") != "constrained":
        errors.append(
            f"{where}: `timing_status` is {entry.get('timing_status')!r}, "
            "not \"constrained\""
        )
    completeness = entry.get("constraint_completeness")
    completeness = completeness if isinstance(completeness, dict) else {}
    status = completeness.get("status")
    if status != "complete":
        errors.append(
            f"{where}: `constraint_completeness.status` is {status!r}, "
            "expected 'complete'"
        )
    for key in ("unconstrained_endpoints", "unclocked_registers"):
        block = completeness.get(key)
        block = block if isinstance(block, dict) else {}
        status, count = block.get("status"), block.get("count")
        if status != "ok" or type(count) is not int or count != 0:
            description = key.replace("_", " ")
            errors.append(
                f"{where}: `constraint_completeness.{key}` has status "
                f"{status!r} and reports {count!r} {description}; "
                "expected status 'ok' and integer count 0"
            )
        sample = block.get("sample")
        truncated, reason = block.get("truncated"), block.get("reason")
        if sample != [] or truncated is not False or reason is not None:
            errors.append(f"{where}: `constraint_completeness.{key}` has sample {sample!r}, "
                          f"truncated {truncated!r}, reason {reason!r}. A complete check "
                          "requires an empty sample, truncated false and no failure reason")
    deck = entry.get("deck")
    deck = deck if isinstance(deck, dict) else {}
    deck_name = deck.get("name")
    library = request["cell_library"]
    if deck_name != f"{library}__{corner}":
        errors.append(
            f"{where}: `deck.name` is {deck_name!r}, not `{library}__{corner}`"
        )
    deck_hash = deck.get("content_hash")
    if not isinstance(deck_hash, str) or SHA256_RE.fullmatch(deck_hash) is None:
        errors.append(
            f"{where}: `deck.content_hash` must record a SHA-256 digest, "
            f"found {deck_hash!r}"
        )
        deck_hash = None
    if corner == NOMINAL_CORNER:
        _check_routed_fields(where, entry, PNR_REPORT, routed_provenance,
                             ("deck.name", "deck.content_hash"), errors)
    elif deck_hash is not None and deck_hash == _field(routed_provenance, "deck.content_hash"):
        errors.append(f"{where}: `deck.content_hash` {deck_hash} identifies the "
                      f"{NOMINAL_CORNER!r} deck in {PNR_REPORT}")
    skew = entry.get("clock_skew_ns")
    if not _same(skew, 0):
        errors.append(
            f"{where}: `clock_skew_ns` is {skew!r}, not the 0 ns of the "
            f"ideal clock basis {STA_README} documents"
        )
        row["clock"] = "invalid clock skew"
    if entry.get("clock_propagation") is not None:
        errors.append(f"{where}: `clock_propagation` records a propagated "
                      "analysis under the ideal-clock assumption")
        row["clock"] = "propagation recorded"
    _check_engine_log(entry.get("engine_log"), row, where, errors)
    parasitics = _field(entry, "electrical_checks.parasitics_source")
    if parasitics != source:
        errors.append(
            f"{where}: `electrical_checks.parasitics_source` is "
            f"{parasitics!r}, expected {source!r} for the run's "
            "interconnect treatment"
        )
    # Both pinned KLT versions record whether this corner's session read a SPEF.
    power_parasitics = _field(entry, "power_basis.parasitics")
    expected_power_parasitics = "spef_annotated" if source == "spef" else "estimate_only"
    if power_parasitics != expected_power_parasitics:
        errors.append(
            f"{where}: `power_basis.parasitics` is {power_parasitics!r}, "
            f"expected {expected_power_parasitics!r} for the run's interconnect treatment"
        )
    annotation = _check_corner_artifacts(root, entry, source, where, spef_counts, errors)
    # KLT emits these per-row fields only for an interconnect sweep.
    sweep_fields = {key: entry[key] for key in ("interconnect_corner", "spef_path")
                    if key in entry}
    if sweep_fields:
        expected = request["spef"] or "no SPEF"
        errors.append(f"{where}: interconnect sweep fields {sweep_fields!r} conflict "
                      f"with the request, which selects {expected}")
        row["interconnect"] = "unexpected interconnect sweep"
    elif parasitics != source or power_parasitics != expected_power_parasitics:
        row["interconnect"] = "conflicting parasitics evidence"
    else:
        row["interconnect"] += annotation
    valid_corner = run_valid and len(errors) == before
    setup = _result(entry, "setup", where, decoder, errors) and valid_corner
    hold = _result(entry, "hold", where, decoder, errors) and valid_corner
    row["setup"] = "ok" if setup else "MISSING"
    row["hold"] = "ok" if hold else "MISSING"
    return deck_hash


def _check_corner_artifacts(root, entry, source, where, spef_counts, errors):
    annotation = entry.get("spef_annotation")
    sdf = entry.get("sdf")
    if source == "none":
        if annotation is not None or sdf is not None:
            errors.append(f"{where}: expected no SPEF annotation or SDF export")
        return ""

    nets = _check_spef_annotation(annotation, where, spef_counts, errors)
    _check_sdf_export(root, sdf, where, errors)
    return nets


def _check_spef_annotation(annotation, where, expected_counts, errors):
    before = len(errors)
    annotation = annotation if isinstance(annotation, dict) else {}
    annotated = annotation.get("design_nets_annotated")
    total = annotation.get("design_nets_total")
    if (annotation.get("annotation_complete") is not True
            or type(annotated) is not int or type(total) is not int
            or annotated <= 0 or annotated != total):
        errors.append(
            f"{where}: SPEF annotation is incomplete: {annotated!r} of "
            f"{total!r} design nets annotated"
        )
    for field, expected in (expected_counts or {}).items():
        actual = annotation.get(field)
        if type(actual) is not int or actual != expected:
            errors.append(f"{where}: `spef_annotation.{field}` is {actual!r}, "
                          f"expected {expected} from the *D_NET names in the selected "
                          f"SPEF and the routed nets in {DEF}")
    warnings = annotation.get("reader_warning_count")
    if type(warnings) is not int or warnings != 0:
        errors.append(f"{where}: `spef_annotation.reader_warning_count` "
                      f"must be integer zero, found {warnings!r}")
    changed = annotation.get("delay_changed")
    if changed is not True and changed is not None:
        errors.append(f"{where}: `spef_annotation.delay_changed` is {changed!r}; "
                      "the delay fingerprint must be changed or unknown")
    # KLT excludes floating drivers from its unannotated count. When it
    # cannot identify floating drivers, the raw unannotated count applies.
    raw = annotation.get("unannotated_driver_count")
    floating = annotation.get("floating_driver_count")
    for key, count in (("unannotated_driver_count", raw),
                       ("floating_driver_count", floating)):
        if count is not None and (type(count) is not int or count < 0):
            errors.append(f"{where}: `spef_annotation.{key}` must be a "
                          f"nonnegative count or null, found {count!r}")
    if (raw or 0) != (floating or 0):
        errors.append(f"{where}: `spef_annotation.unannotated_driver_count` is {raw}, "
                      f"but `floating_driver_count` is {floating!r}; "
                      "every unannotated driver must be accounted for as floating")
    if annotation.get("annotation_warning") is not None:
        errors.append(f"{where}: `spef_annotation.annotation_warning` records "
                      f"{annotation['annotation_warning']!r}")
    for field in ("design_nets_missing_sample", "reader_warning_sample",
                  "unannotated_driver_sample", "unannotated_driver_detail"):
        if annotation.get(field) not in (None, []):
            errors.append(f"{where}: `spef_annotation.{field}` contains "
                          "evidence of incomplete annotation")
    if expected_counts is None or len(errors) != before:
        return " (incomplete annotation)"
    return f" {annotated}/{total} nets"


def _check_sdf_export(root, sdf, where, errors):
    _check_repo_path(sdf, "sdf", EXPORTED_SDF, where, errors)
    digest = _field(sdf, "content_hash")
    if not isinstance(digest, str) or SHA256_RE.fullmatch(digest) is None:
        errors.append(f"{where}: SDF export must record its SHA-256, found {digest!r}")
        return
    functional = _load(root, ASBUILT_REQUEST, errors)
    if functional is None:
        return
    options = functional.get("options")
    selected = options.get("sdf") if isinstance(options, dict) else None
    filename = selected.get("file") if isinstance(selected, dict) else None
    if _resolve(ASBUILT_REQUEST, filename) != RETAINED_SDF:
        errors.append(
            f"{ASBUILT_REQUEST}: `options.sdf.file` is {filename!r}; "
            f"expected the retained SDF export at {RETAINED_SDF}"
        )
        return
    retained = _sha256(root, RETAINED_SDF, errors)
    if retained is not None and digest != f"sha256:{retained}":
        errors.append(
            f"{where}: `sdf.content_hash` is {digest}; the retained "
            f"{RETAINED_SDF} hashes to sha256:{retained}"
        )


def _check_run(root, name, request_rel, report_rel, declared, budget, def_hash,
               decoder, errors, rows):
    before = len(errors)
    request = _check_request(root, name, request_rel, budget, errors)
    report = _load(root, report_rel, errors)
    if request is None or report is None:
        # An unreadable input never erases the expected rows: the table still
        # lists every corner the run must cover, each MISSING.
        expected = (declared if name == STANDALONE and declared else
                    [NOMINAL_CORNER] if name == SPEF_SDF else [])
        for corner in dict.fromkeys(expected):
            rows.append({"run": name, "corner": corner, "voltage": voltage(corner),
                         "setup": "MISSING", "hold": "MISSING",
                         "clock": "MISSING", "io in/out": "MISSING",
                         "interconnect": ("zero wire RC" if name == STANDALONE
                                          else "MISSING")})
        return None
    label = f"{report_rel}: {name} run"
    _check_false_paths(report.get("false_path_from"), label,
                       "false_path_from", errors)
    if request["def"] != DEF:
        errors.append(f"{request_rel}: `def` selects {request['def']!r}, expected {DEF}")
    _check_repo_path(report.get("def_path"), "def_path", DEF, label, errors)
    if report.get("verilog_path") is not None:
        errors.append(f"{label}: a routed DEF report must have no `verilog_path`, "
                      f"found {report['verilog_path']!r}")
    role = _field(report, "provenance.input.role")
    if role != "layout":
        errors.append(f"{label}: `provenance.input.role` is {role!r}, "
                      f"expected 'layout' for {DEF}")
    digest = _field(report, "provenance.input.content_hash")
    if def_hash is not None and digest != "sha256:" + def_hash:
        errors.append(
            f"{label}: `provenance.input.content_hash` {digest!r} does not "
            f"identify the committed {DEF} (sha256:{def_hash})"
        )
    route = _load(root, PNR_REPORT, errors)
    engine_before = len(errors)
    _check_routed_fields(report_rel, report, PNR_REPORT, route,
                         ("engine", "engine_version"), errors)
    engine_matches_route = route is not None and len(errors) == engine_before
    _check_routed_fields(report_rel, report, PNR_REPORT, route,
                         ("provenance.pdk.name", "provenance.pdk.version"), errors)
    routed_provenance = _field(route, "provenance")
    for key, request_key in (("hdl_toplevel", "toplevel"),
                             ("geometry_source", "geometry_source")):
        if report.get(key) != request[request_key]:
            errors.append(
                f"{label}: `{key}` is {report.get(key)!r} in the report and "
                f"{request[request_key]!r} in the request"
            )
    if request["geometry_source"] != "routed":
        errors.append(
            f"{label}: `geometry_source` is {request['geometry_source']!r}, "
            "not \"routed\""
        )
    if report.get("status") != "ok":
        errors.append(f"{label}: report `status` is {report.get('status')!r}")

    targets = report.get("clock_targets")
    clocks = targets.get("clocks") if isinstance(targets, dict) else None
    mode = report.get("clock_mode")
    if mode != "ideal":
        errors.append(f"{label}: expected `clock_mode` 'ideal', found {mode!r}")
    clock_basis = "ideal clock" if mode == "ideal" else "invalid clock mode"
    uncertainty = report.get("clock_uncertainty")
    if (not isinstance(uncertainty, dict)
            or uncertainty.get("applied") is not False
            or uncertainty.get("setup_ns") is not None
            or uncertainty.get("hold_ns") is not None):
        errors.append(
            f"{label}: expected `clock_uncertainty.applied` false without "
            f"setup or hold uncertainty under {STA_README}; found {uncertainty!r}"
        )
        clock_basis = "invalid clock uncertainty"
    if targets is None:
        clock_text = (
            f"{request['clock_port']} {request['clock_period_ns']} ns "
            f"(request), {clock_basis}"
        )
    else:
        if isinstance(targets, dict) and targets.get("clock_groups", []) != []:
            errors.append(f"{label}: DR-0008's single clock requires empty "
                          "`clock_targets.clock_groups`")
        clock = (clocks[0] if isinstance(clocks, list) and len(clocks) == 1
                 and isinstance(clocks[0], dict) else None)
        if clock is None:
            errors.append(
                f"{label}: expected exactly one clock target, found {clocks!r}"
            )
            clock_text = "MISSING"
        else:
            port, period = clock.get("port"), clock.get("period_ns")
            if port != request["clock_port"] or not _same(
                    period, request["clock_period_ns"]):
                errors.append(
                    f"{label}: the report times {port!r} at {period!r} ns, "
                    f"the request constrains {request['clock_port']!r} at "
                    f"{request['clock_period_ns']!r} ns"
                )
            clock_text = f"{port} {period} ns, {clock_basis}"

    spef_path = report.get("spef_path")
    for key in ("wire_load_model", "wire_load_mode"):
        if report.get(key) is not None:
            errors.append(f"{label}: routed DEF cannot use `{key}`")
    spef = request["spef"]
    spef_counts = None
    if name == STANDALONE:
        if spef is not None:
            errors.append(
                f"{request_rel}: zero wire RC requires no `spef`, found {spef!r}"
            )
        if spef_path is not None:
            errors.append(f"{label}: zero wire RC requires a null `spef_path`")
        if not _disabled(request["sdf"]):
            errors.append(f"{request_rel}: standalone run must disable SDF export "
                          "by setting `sdf` to false or null, or omitting it")
        source, treatment = "none", "zero wire RC"
    else:
        if request["sdf"] is not True:
            errors.append(f"{request_rel}: SDF export requires `sdf: true`")
        if spef is None:
            errors.append(f"{request_rel}: the nominal run requires a SPEF input")
            treatment = "MISSING SPEF"
        else:
            _check_repo_path(spef_path, "spef_path", spef, label, errors)
            if not (root / spef).is_file():
                errors.append(f"{spef}: the SPEF the request names is missing")
            else:
                spef_counts = _spef_counts(root, spef, decoder.net_names, errors)
            treatment = f"SPEF {posixpath.basename(spef)}"
        source = "spef"

    run_assumptions_valid = len(errors) == before
    # A corner-list error fails the run without discrediting other standalone rows.
    before_corners = len(errors)
    requested_corners = request["corners"]
    if (not isinstance(requested_corners, list) or not requested_corners
            or not all(isinstance(c, str) and c.strip() for c in requested_corners)):
        errors.append(f"{request_rel}: `pdk.corners` is missing or not a "
                      "non-empty list of corner names")
        requested_corners = []
    elif len(set(requested_corners)) != len(requested_corners):
        errors.append(f"{request_rel}: `pdk.corners` lists a corner twice")

    required_corners = requested_corners
    if name == STANDALONE and declared is not None:
        required_corners = declared
        missing = [c for c in declared if c not in requested_corners]
        extra = [c for c in requested_corners if c not in declared]
        if missing or extra:
            errors.append(
                f"{request_rel}: `pdk.corners` differs from the {DR} "
                f"corner table: missing {missing}, undeclared {extra}"
            )
    if name == SPEF_SDF:
        required_corners = [NOMINAL_CORNER]
        if requested_corners != [NOMINAL_CORNER]:
            errors.append(
                f"{request_rel}: the {name} run requires the single-corner "
                f"nominal set [{NOMINAL_CORNER!r}], found {requested_corners!r}"
            )
        if declared is not None and NOMINAL_CORNER not in declared:
            errors.append(
                f"{request_rel}: nominal corner {NOMINAL_CORNER!r} "
                f"is missing from the {DR} corner table"
            )
        run_assumptions_valid = run_assumptions_valid and len(errors) == before_corners

    entries = report.get("corners")
    if not isinstance(entries, list):
        errors.append(f"{label}: `corners` is not a list")
        entries = []
    by_corner = {}
    for index, entry in enumerate(entries):
        corner = entry.get("corner") if isinstance(entry, dict) else None
        if not isinstance(corner, str) or not corner.strip():
            errors.append(
                f"{label}: `corners[{index}].corner` must be a nonblank string, "
                f"found {corner!r}"
            )
            continue
        by_corner.setdefault(corner, []).append(entry)
    for corner, found in by_corner.items():
        if len(found) > 1:
            errors.append(
                f"{label} corner {corner!r} appears {len(found)} times "
                "(duplicate rows)"
            )
        if corner not in requested_corners:
            errors.append(
                f"{label} corner {corner!r} is not declared by {request_rel}"
            )
        elif corner not in required_corners:
            errors.append(f"{label} corner {corner!r} is not in the {DR} corner table")
    nominal_deck_hash = None
    deck_hashes = {}
    for corner in dict.fromkeys(required_corners):
        row = {"run": name, "corner": corner, "voltage": voltage(corner),
               "clock": clock_text, "io in/out": request["io_text"],
               "interconnect": treatment}
        matches = by_corner.get(corner, [])
        if not matches:
            errors.append(
                f"{label} corner {corner!r} has no row in the report (missing)"
            )
            row.update(setup="MISSING", hold="MISSING")
        elif len(matches) > 1:
            row.update(setup="AMBIGUOUS", hold="AMBIGUOUS")
        elif corner not in requested_corners:
            row.update(setup="MISSING", hold="MISSING")
        else:
            deck_hash = _check_corner(root, matches[0], row, request, source, label,
                                      run_assumptions_valid, routed_provenance,
                                      decoder, spef_counts, errors)
            if corner == NOMINAL_CORNER:
                nominal_deck_hash = deck_hash
            if deck_hash is not None:
                deck_hashes[corner] = deck_hash
        rows.append(row)

    return {"request": request, "rel": report_rel,
            "engine_matches_route": engine_matches_route,
            "nominal_deck_hash": nominal_deck_hash,
            "deck_hashes": deck_hashes}


def _print_table(rows):
    cells = [COLUMNS] + [tuple(str(row[c]) for c in COLUMNS) for row in rows]
    widths = [max(len(line[i]) for line in cells) for i in range(len(COLUMNS))]
    for line in cells:
        print("  ".join(c.ljust(w) for c, w in zip(line, widths)).rstrip())


def _check_distinct_invocations(rows, errors):
    by_invocation = {}
    for row in rows:
        if "invocation_id" in row:
            by_invocation.setdefault(row["invocation_id"], []).append(row)
    reports = {name: report for name, _, report in RUNS}
    for invocation, matches in by_invocation.items():
        if len(matches) > 1:
            locations = ", ".join(f"{reports[r['run']]} corner {r['corner']!r}"
                                  for r in matches)
            errors.append(f"`engine_log.invocation_id` {invocation} is shared by {locations}")
            for row in matches:
                row.update(setup="MISSING", hold="MISSING")


def check_sta_coverage(errors, root=None):
    """The digital STA records cover DR-0008's corners and bind to the routed
    implementation (issue #248). Appends one message per finding to
    `errors`, prints the coverage table, and returns its rows. `root` is
    injectable so tests run against scratch trees; the default is this
    checkout."""
    root = Path(root) if root is not None else ROOT
    before = len(errors)
    declared = _check_dr(root, errors)
    declaration_clean = declared is not None and len(errors) == before
    if declaration_clean:
        print(
            f"ok     {DR} (status {declared['status']}) declares "
            f"{len(declared['corners'])} corners over "
            f"{'/'.join(FAMILY)}: {', '.join(declared['corners'])}"
        )
    before = len(errors)
    hashes = _check_pairing(root, errors)
    decoder = _decoder_route(root, errors)
    pairing_clean = len(errors) == before
    runs = []
    clean = []
    rows = []
    for name, request_rel, report_rel in RUNS:
        run_rows = []
        run_before = len(errors)
        runs.append(_check_run(root, name, request_rel, report_rel,
                               declared["corners"] if declared else None,
                               declared["budget"] if declared else {},
                               hashes.get(DEF), decoder, errors, run_rows))
        clean.append(len(errors) == run_before)
        rows.extend(run_rows)
    first = runs[0]["request"] if runs[0] else None
    run_before = len(errors)
    selection = _check_netlist_selection(root, errors)
    selection_clean = len(errors) == run_before
    toplevel_ok = _check_toplevels(
        {name: run["request"]["toplevel"]
         for (name, _, _), run in zip(RUNS, runs) if run is not None},
        selection, errors)
    netlist_clean = selection_clean and bool(toplevel_ok) and all(toplevel_ok.values())
    if pairing_clean and all(clean) and netlist_clean:
        print(
            f"ok     both reports analysed {DEF} (sha256:{hashes.get(DEF)}); "
            f"{ASBUILT_V} (sha256:{hashes.get(ASBUILT_V)}) is the pairing "
            f"{STA_README} documents and the netlist {ASBUILT_REQUEST} selects"
        )

    second = runs[1]["request"] if runs[1] else None
    nominal_deck_conflict = False
    if first is not None and second is not None:
        # Each run has already checked these fields against the timing budget
        # and routed implementation. A difference is diagnostic for the pair.
        shared = [
            ("constraints.clock_port", "clock_port"),
            ("constraints.clock_period_ns", "clock_period_ns"),
            ("def", "def"),
            ("geometry_source", "geometry_source"),
            ("pdk.cell_library", "cell_library"),
        ]
        for field, key in shared:
            if first[key] != second[key]:
                errors.append(
                    f"{RUNS[1][1]}: `{field}` is {second[key]!r}; the "
                    f"standalone request has {first[key]!r}"
                )
        for side, ports in DELAY_PORTS.items():
            left, right = first["delays"][side], second["delays"][side]
            different = sorted(port for port in ports if left[port] != right[port])
            if different:
                errors.append(f"{RUNS[1][1]}: effective {side} delay bounds differ "
                              f"from the standalone request for {', '.join(different)}")
        standalone_deck = runs[0]["nominal_deck_hash"]
        supplemental_deck = runs[1]["nominal_deck_hash"]
        if (standalone_deck is not None and supplemental_deck is not None
                and standalone_deck != supplemental_deck):
            nominal_deck_conflict = True
            errors.append(
                f"{RUNS[1][2]}: nominal corner {NOMINAL_CORNER!r} "
                f"`deck.content_hash` is {supplemental_deck}, but "
                f"{RUNS[0][2]} records {standalone_deck}"
            )
    shared_clean = (declaration_clean and pairing_clean and selection_clean
                    and all(run["engine_matches_route"]
                            for run in runs if run is not None)
                    and not nominal_deck_conflict)
    for row in rows:
        # A failed shared binding withholds every row; a run whose own
        # toplevel mismatches withholds only that run's rows.
        shared_unbound = not (pairing_clean and selection_clean)
        run_unbound = toplevel_ok.get(row["run"]) is False
        if (shared_unbound or run_unbound) and (
                row["setup"] == "ok" or row["hold"] == "ok"):
            row.update(setup="UNBOUND", hold="UNBOUND")
        elif not declaration_clean:
            for check in ("setup", "hold"):
                if row[check] == "ok":
                    row[check] = "UNVERIFIED"
    owners = {}
    for (name, _, report_rel), run in zip(RUNS, runs):
        if run is None:
            continue
        for corner, deck_hash in run["deck_hashes"].items():
            owner = owners.setdefault(deck_hash, {})
            owner.setdefault(corner, (name, report_rel))
    for deck_hash, by_corner in owners.items():
        if len(by_corner) > 1:
            named = ", ".join(f"{c!r} ({report})" for c, (_, report)
                              in by_corner.items())
            errors.append(
                f"`deck.content_hash` {deck_hash} is attributed to distinct "
                f"corners {named}; each corner needs its own library deck"
            )
            for row in rows:
                if (row["corner"] in by_corner
                        and row["run"] == by_corner[row["corner"]][0]):
                    row.update(setup="CONFLICT", hold="CONFLICT")
    _check_distinct_invocations(rows, errors)

    for (name, request_rel, report_rel), run_clean in zip(RUNS, clean):
        run_rows = [r for r in rows if r["run"] == name]
        print()
        print(f"{name} run: request {request_rel}, report {report_rel}")
        _print_table(run_rows)
        covered = [r for r in run_rows
                   if r["setup"] == "ok" and r["hold"] == "ok"]
        complete = run_rows and len(covered) == len(run_rows)
        if (complete and run_clean and shared_clean
                and toplevel_ok.get(name, False)):
            treatment = run_rows[0]["interconnect"]
            note = (", supplemental nominal data" if name == SPEF_SDF else "")
            print(f"ok     {name} run: {len(covered)}/{len(run_rows)} corners "
                  f"with setup and hold coverage, {treatment}{note}")
    return rows


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) > 1:
        print("usage: scripts/check_decoder_sta_coverage.py [root]",
              file=sys.stderr)
        return 2
    errors = []
    check_sta_coverage(errors, root=argv[0] if argv else None)
    for err in errors:
        print(f"FAIL   {err}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
