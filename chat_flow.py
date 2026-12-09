"""Guided-call chat engine — DB-driven question tree.

The tree lives in the chat_node table (editable at /chat-tree) and is seeded
from SEED_NODES on first run. This module holds:
  - unit-aware answer parsers (PARSERS registry)
  - the runtime engine (load_tree / node_payload / handle_answer)
  - finalize math (bore suggestion, torque→displacement, build_outputs)

Node semantics:
  input_type 'choice'  → quick-reply buttons; each choice may carry
                         "keywords" (free-text matching), "set" (ctx updates)
                         and its own "next".
  parse_type 'choice'  → strict: only a listed choice is accepted
  parse_type 'classify'→ choice/keyword match required, else re-ask
  parse_type 'text'    → unmatched free text accepted as-is
  other parse types    → unit-aware number parsers (see PARSERS)
  next_node            → target for non-choice answers and Skip;
                         'FINALIZE' ends the call.
"""

import math
import re

START_NODE = "application"
FINALIZE = "FINALIZE"
DEFAULT_DESIGN_PRESSURE_BAR = 140.0

STD_BORES_CM = [2.5, 3.2, 4.0, 5.0, 6.3, 8.0, 10.0, 12.5, 15.0, 20.0]
STD_RODS_CM = [1.4, 1.6, 2.0, 2.2, 2.8, 3.5, 4.5, 5.6, 6.3, 7.0, 9.0, 11.0]


class ParseError(ValueError):
    """Bad/unparseable answer — message is the re-ask hint shown to the SE."""


# ────────────────────────────────────────────────────────────────────────────
# Unit-aware parsers
# ────────────────────────────────────────────────────────────────────────────

_NUM_RE = re.compile(r"(-?\d+(?:\.\d+)?)")


def _first_num(text):
    m = _NUM_RE.search((text or "").replace(",", ""))
    return float(m.group(1)) if m else None


def parse_weight_kg(text, ctx=None):
    t = (text or "").lower()
    n = _first_num(t)
    if n is None:
        raise ParseError('Please give a number — e.g. "1500 kg", "1.5 ton" or "15 kN".')
    if "ton" in t:
        n *= 1000
    elif "kn" in t:
        n *= 101.97
    elif "lb" in t:
        n *= 0.4536
    if n <= 0:
        raise ParseError("The load must be greater than zero — please re-check.")
    return round(n, 2)


def parse_length_cm(text, ctx=None):
    t = (text or "").lower()
    n = _first_num(t)
    if n is None:
        raise ParseError('Please give a number — e.g. "500 mm", "50 cm" or "0.5 m".')
    if "mm" in t:
        n /= 10
    elif "cm" in t:
        pass
    elif "inch" in t or '"' in t or re.search(r"\d\s*in\b", t):
        n *= 2.54
    elif "feet" in t or "ft" in t or "'" in t:
        n *= 30.48
    elif "meter" in t or "mtr" in t or re.search(r"\bm\b", t):
        n *= 100
    if n <= 0:
        raise ParseError("The value must be greater than zero — please re-check.")
    return round(n, 2)


def parse_time_sec(text, ctx=None):
    t = (text or "").lower()
    n = _first_num(t)
    if n is None:
        raise ParseError('Please give a number of seconds — e.g. "8" or "0.5 min".')
    if "min" in t:
        n *= 60
    if n <= 0:
        raise ParseError("Time must be greater than zero — please re-check.")
    return round(n, 2)


def parse_time_rev(text, ctx=None):
    t = (text or "").lower().strip()
    if "same" in t or "equal" in t:
        prev = (ctx or {}).get("time_fwd")
        if prev:
            return prev
        raise ParseError("I don't have the forward time yet — please give a number.")
    return parse_time_sec(text, ctx)


def parse_pressure_bar(text, ctx=None):
    t = (text or "").lower()
    n = _first_num(t)
    if n is None:
        raise ParseError('Please give a number — e.g. "150 bar", "140 kg/cm2" or "2000 psi".')
    if "kg/cm" in t or "kgf" in t:
        n *= 0.9807
    elif "psi" in t:
        n *= 0.0689
    elif "mpa" in t:
        n *= 10
    if n <= 0 or n > 700:
        raise ParseError("Pressure looks out of range (1–700 bar) — please re-check.")
    return round(n, 1)


def parse_rpm(text, ctx=None):
    n = _first_num((text or "").lower())
    if n is None or n <= 0:
        raise ParseError('Please give the speed in rpm — e.g. "100 rpm".')
    return round(n, 1)


def parse_flow_lpm(text, ctx=None):
    t = (text or "").lower()
    n = _first_num(t)
    if n is None:
        raise ParseError('Please give a number — e.g. "15 LPM".')
    if "gpm" in t:
        n *= 3.785
    if n <= 0:
        raise ParseError("Flow must be greater than zero — please re-check.")
    return round(n, 2)


def parse_torque_nm(text, ctx=None):
    t = (text or "").lower()
    n = _first_num(t)
    if n is None:
        raise ParseError('Please give a number — e.g. "50 Nm" or "5 kgm".')
    if "kgm" in t or "kg-m" in t:
        n *= 9.81
    if n <= 0:
        raise ParseError("Torque must be greater than zero — please re-check.")
    return round(n, 2)


def parse_qty(text, ctx=None):
    n = _first_num(text)
    if n is None or n < 1:
        raise ParseError('Please give a whole number — e.g. "1" or "2".')
    return int(n)


def parse_angle_deg(text, ctx=None):
    n = _first_num(text)
    if n is None or not (0 < n <= 90):
        raise ParseError("Please give an angle between 1 and 90 degrees from horizontal.")
    return round(n, 1)


def parse_positive_number(text, ctx=None):
    n = _first_num(text)
    if n is None or n <= 0:
        raise ParseError("Please give a number greater than zero.")
    return round(n, 2)


# Registry: parse_type value → parser. 'choice'/'classify'/'text' are handled
# by the engine itself (choice matching), not by a numeric parser.
PARSERS = {
    "weight":   parse_weight_kg,
    "length":   parse_length_cm,
    "time":     parse_time_sec,
    "time_rev": parse_time_rev,
    "pressure": parse_pressure_bar,
    "rpm":      parse_rpm,
    "flow":     parse_flow_lpm,
    "torque":   parse_torque_nm,
    "qty":      parse_qty,
    "angle":    parse_angle_deg,
    "number":   parse_positive_number,
}

# For the editor dropdown
PARSER_LABELS = [
    ("choice",   "Choice — buttons only (strict)"),
    ("classify", "Choice + keywords — free text must match a choice"),
    ("text",     "Free text — anything accepted"),
    ("weight",   "Weight → kg (accepts kg / ton / kN / lb)"),
    ("length",   "Length → cm (accepts mm / cm / m / inch / ft)"),
    ("time",     "Time → seconds (accepts sec / min)"),
    ("time_rev", "Return time → seconds (also accepts \"same\")"),
    ("pressure", "Pressure → bar (accepts bar / kg-cm² / psi / MPa)"),
    ("rpm",      "Speed → rpm"),
    ("flow",     "Flow → LPM (accepts LPM / GPM)"),
    ("torque",   "Torque → Nm (accepts Nm / kgm)"),
    ("qty",      "Quantity → whole number"),
    ("angle",    "Angle → degrees (1–90)"),
    ("number",   "Plain positive number"),
]

# Field keys the finalize step understands — shown as hints in the editor
KNOWN_FIELD_KEYS = [
    "application", "branch", "angle_deg", "load_kg", "stroke_cm",
    "time_fwd", "time_rev", "qty", "design_pressure_bar", "supply",
    "speed_rpm", "disp_cc", "torque_nm", "flow_lpm",
]


# ────────────────────────────────────────────────────────────────────────────
# Bore / displacement suggestion math
# ────────────────────────────────────────────────────────────────────────────

def suggest_bore_rod(load_kg, design_pressure_bar, angle_deg):
    """Work backward from load / design pressure to a standard bore + rod (cm)."""
    p_kgcm2 = design_pressure_bar * 1.0197
    sin_val = math.sin(math.radians(angle_deg))
    req_area = load_kg / (p_kgcm2 * sin_val)          # cm²
    bore_needed = math.sqrt(4 * req_area / math.pi)   # cm
    bore = next((b for b in STD_BORES_CM if b >= bore_needed), STD_BORES_CM[-1])
    rod = next((r for r in STD_RODS_CM if r >= bore / 2), STD_RODS_CM[-1])
    return bore, rod


def torque_to_displacement_cc(torque_nm, pressure_bar):
    """T(Nm) = disp(cc) × Δp(bar) / 62.83  →  disp = T × 62.83 / Δp"""
    return round(torque_nm * 62.83 / pressure_bar, 2)


# ────────────────────────────────────────────────────────────────────────────
# Captured-fields panel
# ────────────────────────────────────────────────────────────────────────────

_FIELD_LABELS = [
    ("application",         "Application",       None),
    ("angle_deg",           "Cylinder angle",    "°"),
    ("load_kg",             "Load",              "kg"),
    ("stroke_cm",           "Stroke",            "cm"),
    ("time_fwd",            "Forward time",      "s"),
    ("time_rev",            "Return time",       "s"),
    ("qty",                 "Cylinders",         "nos"),
    ("speed_rpm",           "Motor speed",       "rpm"),
    ("disp_cc",             "Displacement",      "cc/rev"),
    ("torque_nm",           "Torque",            "Nm"),
    ("flow_lpm",            "Required flow",     "LPM"),
    ("design_pressure_bar", "Working pressure",  "bar"),
    ("supply",              "Electrical supply", None),
]


def captured_fields(ctx):
    known = {k for k, _, _ in _FIELD_LABELS}
    out = []
    for key, label, unit in _FIELD_LABELS:
        v = ctx.get(key)
        if v is None or v == "":
            continue
        text = f"{v} {unit}" if unit else str(v)
        out.append({"label": label, "value": text})
    # custom keys added via the tree editor
    for key, v in ctx.items():
        if key in known or key == "branch" or v is None or v == "":
            continue
        out.append({"label": key.replace("_", " ").title(), "value": str(v)})
    return out


def _confirm_question(ctx):
    parts = [f"{f['label']}: {f['value']}" for f in captured_fields(ctx)]
    dp = ctx.get("design_pressure_bar")
    note = "" if dp else (f"\n(No pressure given — I'll design at "
                          f"{DEFAULT_DESIGN_PRESSURE_BAR:.0f} bar.)")
    return ("Here's what I captured — please read it back to the customer:\n• "
            + "\n• ".join(parts) + note
            + "\nShall I calculate and continue?")


# ────────────────────────────────────────────────────────────────────────────
# Runtime engine (reads ChatNode rows)
# ────────────────────────────────────────────────────────────────────────────

def load_tree():
    """Return {node_key: ChatNode row}."""
    from models import ChatNode
    rows = ChatNode.query.order_by(ChatNode.sort_order, ChatNode.id).all()
    return {r.node_key: r for r in rows}


def node_payload(tree, node_key, ctx):
    node = tree[node_key]
    question = node.question or ""
    if node_key == "confirm":
        question = _confirm_question(ctx)
    return {"node": node_key,
            "question": question,
            "input": node.input_type,
            "choices": [{"id": c["id"], "label": c["label"]}
                        for c in (node.choices or [])] or None,
            "allow_text": bool(node.allow_text),
            "skippable": bool(node.skippable),
            "placeholder": node.placeholder or ""}


def _match_choice(node, raw):
    t = (raw or "").lower().strip()
    for c in node.choices or []:
        if t == str(c.get("id", "")).lower() or t == str(c.get("label", "")).lower():
            return c
    for c in node.choices or []:
        if any(kw and kw.lower() in t for kw in c.get("keywords") or []):
            return c
    return None


def handle_answer(tree, node_key, raw, ctx, skipped=False):
    """Returns (ctx_updates, next_node_key). Raises ParseError on bad input."""
    node = tree[node_key]

    if skipped:
        if not node.skippable:
            raise ParseError("This question can't be skipped — please answer it.")
        updates = {node.save_key: None} if node.save_key else {}
        nxt = node.next_node
        if not nxt:
            raise ParseError("This question has no Skip target — answer it, or fix "
                             "the tree at /chat-tree.")
        return updates, nxt

    effects, nxt = {}, None
    if node.choices:
        choice = _match_choice(node, raw)
        if choice:
            value = choice.get("label", choice.get("id"))
            effects = dict(choice.get("set") or {})
            nxt = choice.get("next") or node.next_node
        elif node.parse_type == "text" and node.allow_text:
            value = (raw or "").strip()
            nxt = node.next_node
        else:
            opts = ", ".join(c.get("label", "") for c in node.choices)
            raise ParseError(f"I couldn't match that answer. Please pick one of: {opts} "
                             "— or describe it differently.")
    else:
        parser = PARSERS.get(node.parse_type)
        value = parser(raw, ctx) if parser else (raw or "").strip()
        nxt = node.next_node

    if not nxt:
        raise ParseError(f'Question "{node_key}" has no next step configured — '
                         "fix it at /chat-tree.")

    updates = {}
    if node.save_key:
        updates[node.save_key] = value
    updates.update(effects)
    return updates, nxt


def build_outputs(ctx):
    """Turn a completed context into the structures the finalizer persists."""
    branch = ctx.get("branch")
    dp = ctx.get("design_pressure_bar") or DEFAULT_DESIGN_PRESSURE_BAR
    out = {"branch": branch, "design_pressure_bar": dp}

    if branch == "cylinder":
        angle = ctx.get("angle_deg", 90)
        bore, rod = suggest_bore_rod(ctx["load_kg"], dp, angle)
        out["cylinder"] = {
            "name": "CYL A",
            "bore_dia": bore,
            "rod_dia": rod,
            "stroke": ctx["stroke_cm"],
            "qty": ctx.get("qty") or 1,
            "time_fwd": ctx["time_fwd"],
            "time_rev": ctx["time_rev"],
            "load_kg": ctx["load_kg"],
            "angle_deg": angle,
        }
    elif branch == "rotary":
        disp = ctx.get("disp_cc") or torque_to_displacement_cc(ctx["torque_nm"], dp)
        out["motor"] = {"name": "HM-1", "displacement": disp,
                        "speed": ctx["speed_rpm"]}
    elif branch == "direct":
        out["required_flow_lpm"] = ctx["flow_lpm"]
    return out


# ────────────────────────────────────────────────────────────────────────────
# Seed tree — inserted into chat_node on first run (and by "Restore Defaults")
# ────────────────────────────────────────────────────────────────────────────

SEED_NODES = [
    dict(node_key="application", is_system=True,
         question="What is the application? (Ask the customer what the power "
                  "pack will be used for.)",
         input_type="choice", parse_type="classify", allow_text=True,
         placeholder='pick a button, or type e.g. "goods lift"',
         save_key="application",
         choices=[
             {"id": "lift", "label": "Goods Lift / Lifting",
              "keywords": ["lift", "elevator", "hoist", "goods", "scissor",
                           "stacker", "raise", "dock"],
              "set": {"branch": "cylinder"}, "next": "cyl_orientation"},
             {"id": "press", "label": "Press / Clamping",
              "keywords": ["press", "punch", "stamp", "mould", "mold", "clamp",
                           "crimp", "baler", "baling", "shear"],
              "set": {"branch": "cylinder", "angle_deg": 90}, "next": "cyl_load"},
             {"id": "fwdrev", "label": "Forward & Reverse",
              "keywords": ["forward", "reverse", "push", "pull", "feed",
                           "traverse", "slide", "actuat", "eject"],
              "set": {"branch": "cylinder", "angle_deg": 90}, "next": "cyl_load"},
             {"id": "rotary", "label": "Rotary / Conveyor",
              "keywords": ["rotary", "rotat", "conveyor", "winch", "auger",
                           "mixer", "drill", "spin", "slew"],
              "set": {"branch": "rotary"}, "next": "rot_speed"},
             {"id": "direct", "label": "Knows Flow & Pressure",
              "keywords": ["flow", "lpm", "direct", "know"],
              "set": {"branch": "direct"}, "next": "direct_flow"},
             {"id": "other", "label": "Other / Not sure",
              "keywords": [], "set": {}, "next": "clarify_motion"},
         ]),
    dict(node_key="clarify_motion",
         question="Does the machine part move in a straight line, or does it rotate?",
         input_type="choice", parse_type="choice", allow_text=False,
         choices=[
             {"id": "straight", "label": "Straight line (cylinder)",
              "keywords": [], "set": {"branch": "cylinder"}, "next": "cyl_orientation"},
             {"id": "rotates", "label": "Rotates (hydraulic motor)",
              "keywords": [], "set": {"branch": "rotary"}, "next": "rot_speed"},
         ]),
    dict(node_key="cyl_orientation",
         question="Is the cylinder mounted vertical, or inclined at an angle?",
         input_type="choice", parse_type="choice", allow_text=False,
         choices=[
             {"id": "vertical", "label": "Vertical (90°)",
              "keywords": [], "set": {"angle_deg": 90}, "next": "cyl_load"},
             {"id": "inclined", "label": "Inclined — I'll give the angle",
              "keywords": [], "set": {}, "next": "cyl_angle"},
         ]),
    dict(node_key="cyl_angle",
         question="What is the inclination angle from horizontal, in degrees?",
         input_type="number", parse_type="angle", placeholder="e.g. 15",
         save_key="angle_deg", next_node="cyl_load"),
    dict(node_key="cyl_load",
         question="What load / force does it need to handle?",
         input_type="number", parse_type="weight",
         placeholder='e.g. "1500 kg" or "1.5 ton"',
         save_key="load_kg", next_node="cyl_stroke"),
    dict(node_key="cyl_stroke",
         question="What stroke / travel length is required?",
         input_type="number", parse_type="length",
         placeholder='e.g. "500 mm" or "0.5 m"',
         save_key="stroke_cm", next_node="cyl_time_fwd"),
    dict(node_key="cyl_time_fwd",
         question="How fast should it move — time for the forward stroke, in seconds?",
         input_type="number", parse_type="time", placeholder="e.g. 8",
         save_key="time_fwd", next_node="cyl_time_rev"),
    dict(node_key="cyl_time_rev",
         question='And the return stroke time, in seconds? (type "same" if equal)',
         input_type="number", parse_type="time_rev",
         placeholder='e.g. 8, or "same"',
         save_key="time_rev", next_node="cyl_qty"),
    dict(node_key="cyl_qty",
         question="How many cylinders? (Skip = 1)",
         input_type="number", parse_type="qty", placeholder="e.g. 1",
         skippable=True, save_key="qty", next_node="design_pressure"),
    dict(node_key="rot_speed",
         question="What speed does the hydraulic motor need to run at, in rpm?",
         input_type="number", parse_type="rpm", placeholder="e.g. 100 rpm",
         save_key="speed_rpm", next_node="rot_disp_known"),
    dict(node_key="rot_disp_known",
         question="Does the customer know the hydraulic motor displacement (cc/rev)?",
         input_type="choice", parse_type="choice", allow_text=False,
         choices=[
             {"id": "yes", "label": "Yes — I have the cc/rev",
              "keywords": [], "set": {}, "next": "rot_disp"},
             {"id": "no", "label": "No — but I know the torque needed",
              "keywords": [], "set": {}, "next": "rot_torque"},
         ]),
    dict(node_key="rot_disp",
         question="What is the motor displacement, in cc/rev?",
         input_type="number", parse_type="number", placeholder="e.g. 50",
         save_key="disp_cc", next_node="design_pressure"),
    dict(node_key="rot_torque",
         question="What torque is required?",
         input_type="number", parse_type="torque",
         placeholder='e.g. "50 Nm" or "5 kgm"',
         save_key="torque_nm", next_node="design_pressure"),
    dict(node_key="direct_flow",
         question="What flow rate does the customer need?",
         input_type="number", parse_type="flow", placeholder="e.g. 15 LPM",
         save_key="flow_lpm", next_node="direct_pressure"),
    dict(node_key="direct_pressure",
         question="And the working pressure?",
         input_type="number", parse_type="pressure", placeholder='e.g. "150 bar"',
         save_key="design_pressure_bar", next_node="supply"),
    dict(node_key="design_pressure",
         question=f"Any preferred working pressure? "
                  f"(Skip = design at {DEFAULT_DESIGN_PRESSURE_BAR:.0f} bar)",
         input_type="number", parse_type="pressure",
         placeholder='e.g. "150 bar" — or Skip',
         skippable=True, save_key="design_pressure_bar", next_node="supply"),
    dict(node_key="supply",
         question="Electrical supply — standard 3-phase 415V 50Hz? "
                  "(pick or type a note; Skip if unknown)",
         input_type="choice", parse_type="text", allow_text=True, skippable=True,
         save_key="supply", next_node="confirm",
         choices=[
             {"id": "std415", "label": "3-Ph 415V 50Hz (standard)",
              "keywords": [], "set": {}, "next": "confirm"},
             {"id": "single230", "label": "1-Ph 230V",
              "keywords": [], "set": {}, "next": "confirm"},
         ]),
    dict(node_key="confirm", is_system=True,
         question="(auto-generated recap of all captured answers)",
         input_type="choice", parse_type="choice", allow_text=False,
         choices=[
             {"id": "confirm", "label": "✅ Confirm & Calculate",
              "keywords": [], "set": {}, "next": "FINALIZE"},
         ]),
]
