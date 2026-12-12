"""What goes on the customer offer — shared by the HTML preview and the PDF so they never drift.

- Motor power = the SELECTED motor's rating (from its name, e.g. 5HP → 3.7 kW), not the calculated need.
- A short construction summary built from the important BOM components (no item codes, no prices).
"""

import re

DEFAULT_DELIVERY = "Within 4 Weeks"
DEFAULT_OFFER_NOTE = "Hydraulic Oil, Electrical control panel, Pipes & Fittings are not in our scope."
DEFAULT_MARGIN_FACTOR = 0.8   # sale price = sub total ÷ factor

# IEC standard motor ratings, HP → kW
_HP_KW = {0.12: 0.09, 0.18: 0.13, 0.25: 0.18, 0.33: 0.25, 0.35: 0.25, 0.5: 0.37, 0.75: 0.55,
          1: 0.75, 1.5: 1.1, 2: 1.5, 3: 2.2, 4: 3.0, 5: 3.7, 5.5: 4.0, 7.5: 5.5, 10: 7.5,
          12.5: 9.3, 15: 11, 20: 15, 25: 18.5, 30: 22, 40: 30, 50: 37, 60: 45, 75: 55, 100: 75}


def _fmt(x):
    return f"{x:g}"


_KW_HP = {}
for _hp, _kw in _HP_KW.items():
    _KW_HP.setdefault(_kw, _hp)   # first (most common) HP for each kW


def nominal_hp(kw):
    """Nameplate HP for a kW rating: 2.2 → 3, 0.75 → 1, 3.7 → 5 (not 2.95, 1.01, 4.96)."""
    kw = float(kw or 0)
    if kw in _KW_HP:
        return _KW_HP[kw]
    hp = kw / 0.746
    return round(hp * 2) / 2 if hp >= 1 else round(hp, 2)


def motor_power_text(kw, hp):
    """'2.2 kW / 3 HP' — one line for the offer and the Component Selection header."""
    return f"{_fmt(kw)} kW / {_fmt(hp)} HP"


def motor_rating(name):
    """(kw, hp) from a motor name like 'AC Motor-3Ph-5HP-…' or 'DC Motor-2.2kW-…'; None if absent."""
    n = name or ""
    m = re.search(r"([\d.]+)\s*HP", n, re.I)
    if m:
        hp = float(m.group(1))
        return _HP_KW.get(hp, round(hp * 0.746, 2)), hp
    m = re.search(r"([\d.]+)\s*kW", n, re.I)
    if m:
        kw = float(m.group(1))
        return kw, nominal_hp(kw)
    return None


def _is_motor(name):
    return (name or "").strip().lower().startswith(("ac motor", "dc motor", "electric motor"))


def selected_motor(bom_items, power):
    for b in bom_items or []:
        if _is_motor(b.get("name")):
            return b["name"]
    return (power or {}).get("motor_name") or ""


def _strip_prefix(name):
    """'Gear Pump-10CC/Rev-THM-TPF…' → '10CC/Rev-THM-TPF…' (drop the category word before the first '-')."""
    parts = (name or "").split("-", 1)
    return parts[1].strip() if len(parts) == 2 else (name or "")


# (label, test on lower-cased name) — order = order on the offer
_GROUPS = [
    ("Electric Motor", _is_motor),
    ("Hydraulic Pump", lambda n: "pump" in n and "hand pump" not in n),
    ("Bell Housing & Coupling", lambda n: "bell housing" in n or n.startswith("coupling")),
    ("Oil Reservoir", lambda n: n.startswith(("tank-", "tank ", "oil reservoir")) and "top plate" not in n),
    ("Manifold Block", lambda n: "manifold" in n or "lift lower block" in n),
    ("Control Valves", lambda n: any(w in n for w in ("relief valve", "directional", "solenoid valve",
                                                         "flow control", "pressure reducing",
                                                         "counterbalance", "pilot operated check",
                                                         "dcv", "release valve"))),
    ("Flow Divider", lambda n: "flow divider" in n),
    ("Check Valve", lambda n: "check valve" in n and "pilot operated" not in n),
    ("Return Line Filter", lambda n: "filter" in n and not any(w in n for w in ("breather", "element",
                                                                                  "without filter"))),
    ("Pressure Gauge", lambda n: "pressure gauge" in n),
    ("Oil Level Indicator", lambda n: "level indicator" in n or "level gauge" in n),
    ("Air Breather", lambda n: "breather" in n),
]


def construction(bom_items):
    """[(label, [descriptions])] for the important components present in the BOM."""
    out = []
    used = set()
    for label, test in _GROUPS:
        names = []
        for i, b in enumerate(bom_items or []):
            n = (b.get("name") or "").strip()
            if i in used or not n or not test(n.lower()):
                continue
            used.add(i)
            q = float(b.get("qty") or 1)
            d = n
            names.append(f"{d} × {_fmt(q)}" if q > 1 else d)
        if names:
            out.append((label, list(dict.fromkeys(names))))
    # ★ Key items that fit no group above get their own row, labelled by the
    # product's category word ("Accumulator-4L-…" → "Accumulator").
    extra = {}
    for i, b in enumerate(bom_items or []):
        n = (b.get("name") or "").strip()
        if i in used or not n or not b.get("is_key"):
            continue
        label = n.split("-", 1)[0].strip() or "Other"
        label = label[0].upper() + label[1:]
        q = float(b.get("qty") or 1)
        extra.setdefault(label, []).append(f"{n} × {_fmt(q)}" if q > 1 else n)
    for label, names in extra.items():
        out.append((label, list(dict.fromkeys(names))))
    return out


def tech_specs(kw, hp, flow, pressure):
    """[(label, value, unit)] in offer order: motor power (one line), flow, pressure."""
    tech = []
    if kw:
        tech.append(("Motor Power (Installed)", motor_power_text(kw, hp), "kW / HP"))
    if flow:
        tech.append(("Flow Rate", f"{flow:.2f}", "lpm"))
    if pressure:
        tech.append(("Pressure", f"{pressure:g}", "Bar"))
    return tech


def build_offer(project_pack_type, power, bom_items, cost):
    power = power or {}
    cost = cost or {}
    motor = selected_motor(bom_items, power)
    rating = motor_rating(motor)
    if rating:
        kw, hp = rating
    else:   # no motor picked — fall back to the calculated standard motor
        kw = float(power.get("std_motor_kw") or power.get("installed_kw") or 0)
        hp = nominal_hp(kw)
    flow = float(power.get("max_flow_lpm") or power.get("pump_flow") or 0)
    pressure = float(power.get("max_pressure_bar") or 0)

    tech = tech_specs(kw, hp, flow, pressure)

    groups = construction(bom_items)
    tank = next((d for lbl, ds in groups if lbl == "Oil Reservoir" for d in ds), "")
    tank_l = re.search(r"(\d+)\s*L", tank, re.I)
    kind = {"standard": "bell-housing mounted", "compact": "compact"}.get(project_pack_type or "", "")
    intro = "The offered unit is a " + (f"{kind} " if kind else "") + "hydraulic power pack"
    if tank_l:
        intro += f" with a {tank_l.group(1)} litre oil reservoir"
    if kw:
        intro += f", driven by a {_fmt(kw)} kW ({_fmt(hp)} HP) electric motor"
    if flow and pressure:
        intro += f", delivering {flow:.1f} lpm at {pressure:.0f} bar"
    intro += ". It is built with the following main components:"

    return {
        "tech": tech,
        "intro": intro,
        "construction": groups,
        "sale_price": float(cost.get("sale_price") or 0),
        "delivery": (cost.get("delivery") or DEFAULT_DELIVERY).strip(),
    }


def offer_note(saved):
    """Text for the offer's 'Note:' line (editable in Offer Notes on the Costing page).
    Never saved → the standard scope note. Older projects whose notes don't mention
    scope keep their text with the standard note added below it."""
    saved = (saved or "").strip()
    if not saved:
        return DEFAULT_OFFER_NOTE
    if "scope" not in saved.lower():
        return saved + "\n" + DEFAULT_OFFER_NOTE
    return saved
