"""Finished-product name, per the 'Model Code' tab of the Standard Power Pack sheet:

    Name-Type-Phase/Voltage-HP/kW[-Special]-ProjectNo
    e.g. AC Hyd Power Pack-SDA-3P-5HP-Q4304

Each part is suggested from the project (motor, pack type, manifold / CPP model code) and can be
overridden on the Costing page. A saved part keeps following the BOM until the user changes it:
we store the suggestion next to the value, and only a value that differs from its suggestion counts
as a user override.
"""

import re

HSN_CODE = "84798999"

NAMES = ["AC Hyd Power Pack", "DC Hyd Power Pack"]
TYPES = [("CSA", "Compact Single Acting"), ("CDA", "Compact Double Acting"),
         ("SSA", "Standard Single Acting"), ("SDA", "Standard Double Acting"), ("BPU", "BPU")]
PHASES = ["1P", "3P", "12V", "24V", "48V"]
POWERS = ["0.25HP", "0.5HP", "0.75HP", "1HP", "1.5HP", "2HP", "3HP", "5HP", "7.5HP", "10HP",
          "1.6kW", "2.2kW", "3kW"]
SPECIALS = [("-", "None"), ("TPL", "Two Post Lift"), ("2STN", "2 Station"), ("3STN", "3 Station"),
            ("VMC-CLAMP", "VMC Clamp"), ("ACC-PS", "Accumulator + Pressure Switch"),
            ("FLP", "Flame Proof"), ("PCFCV", "PCFCV"), ("2PU", "2 Pumping Unit"), ("SPL", "Special"),
            ("DL", "Dock Leveller"), ("WOT", "Without Tank"), ("CPOI", "Car Parking Oil Immersed"),
            ("WOM", "WOM"), ("HLOI", "Hyd Lift Oil Immersed")]
PARTS = ("name", "type", "phase", "power", "special")


def _motor(bom_items, power):
    for b in bom_items or []:
        n = (b.get("name") or "").strip()
        if n.lower().startswith(("ac motor", "dc motor", "electric motor")):
            return n
    return (power or {}).get("motor_name") or ""


def _acting(project, bom_items):
    code = ((project.cpp_config or {}).get("model_code") or "").upper()
    segs = set(re.split(r"[-\s/]+", code))
    if "SA" in segs:
        return "SA"
    if "DA" in segs:
        return "DA"
    names = " ".join((b.get("name") or "").lower() for b in bom_items or [])
    if "lift lower block" in names:
        return "SA"
    if re.search(r"manifold-ng(06|10)", names) or "solenoid valve" in names or "directional" in names:
        return "DA"
    return ""


def suggest(project):
    bom = project.bom_items or []
    motor = _motor(bom, project.power_data)
    ml = motor.lower()
    s = {p: "" for p in PARTS}
    s["special"] = "-"
    if ml.startswith("dc"):
        s["name"] = "DC Hyd Power Pack"
        v = re.search(r"(\d+)\s*V\b", motor, re.I)
        s["phase"] = f"{v.group(1)}V" if v else ""
    elif motor:
        s["name"] = "AC Hyd Power Pack"
        s["phase"] = "1P" if "1ph" in ml else ("3P" if "3ph" in ml else "")
    m = re.search(r"([\d.]+)\s*HP", motor, re.I) or re.search(r"([\d.]+)\s*kW", motor, re.I)
    if m:
        unit = "HP" if "hp" in m.group(0).lower() else "kW"
        s["power"] = f"{float(m.group(1)):g}{unit}"
    if re.search(r"(^|-)FLP\b", motor):
        s["special"] = "FLP"
    size = "C" if (project.pack_type == "compact" or project.order_type == "cpp") else \
           ("S" if project.pack_type == "standard" else "")
    acting = _acting(project, bom)
    if size and acting:
        s["type"] = size + acting
    return s


def current(project):
    """(values, suggested) — what the Costing form should show."""
    sug = suggest(project)
    cfg = project.product_config or {}
    saved, saved_sug = cfg.get("values") or {}, cfg.get("suggested") or {}
    vals = {}
    for p in PARTS:
        v = (saved.get(p) or "").strip()
        overridden = v and v != (saved_sug.get(p) or "")
        vals[p] = v if overridden else sug[p]
    return vals, sug


def compose(values, project_no):
    parts = [values.get("name"), values.get("type"), values.get("phase"), values.get("power")]
    sp = (values.get("special") or "-").strip()
    if sp and sp != "-":
        parts.append(sp)
    parts.append(project_no)
    return "-".join(p.strip() for p in parts if p and p.strip())


def product_name(project):
    """Full name, or "" while the name is incomplete (no motor / type yet)."""
    vals, _ = current(project)
    if not (vals.get("name") and vals.get("type") and vals.get("power")):
        return ""
    return compose(vals, project.project_no or "")


def save_from_form(project, form):
    vals = {p: (form.get(f"pn_{p}") or "").strip() for p in PARTS}
    project.product_config = {"values": vals, "suggested": suggest(project)}
