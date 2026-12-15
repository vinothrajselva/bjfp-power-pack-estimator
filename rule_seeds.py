"""One-time BOM rule additions, applied at startup on every database (local SQLite and live Neon).
Each batch runs once (marker in AiState), so later edits/deletes on the BOM Rules page stick."""
from database import db
from models import BomDependencyRule, AiState


def _d(name, qty, odoo_id=None, note=""):
    return {"odoo_id": odoo_id, "code": "", "name": name, "price": 0, "qty": qty, "note": note}


THM_PAIR = "Gear Pump-*THM*"
M8x35, M10x35, M10x20 = (17045, "Allen Bolt-M8x35"), (20140, "Allen Bolt-M10x35"), (17983, "Allen Bolt-M10x20")

# 2026-12-11 — Single-phase (Laxmi LK-series flange) motors + THM gear pumps on a bell housing.
# Bell Housing-11082675 and the M28-xx-17.5 couplings are not in Odoo yet → name-only lines (₹0)
# until they are created and linked on the BOM Rules page. 95x110 spacer for LK3195 left out (not available).
SEED_1PH_THM = [
    ("STD: 1Ph bell housing + coupling 0.25HP (63S) — THM pump", "AC Motor-1Ph*LK3195", [
        _d("Bell Housing-11082675", 1, note="Not in Odoo yet"),
        _d("Drive Coupling-M28-11-17.5", 1, note="Not in Odoo yet"),
        _d(M8x35[1], 4, M8x35[0], "Motor to bell housing"),
        _d(M10x20[1], 2, M10x20[0], "Pump to bell housing")]),
    ("STD: 1Ph bell housing + coupling 0.5HP (71S) — THM pump", "AC Motor-1Ph*LK3175", [
        _d("Bell Housing-11082675", 1, note="Not in Odoo yet"),
        _d("Drive Coupling-M28-14-17.5", 1, note="Not in Odoo yet"),
        _d(M8x35[1], 4, M8x35[0], "Motor to bell housing"),
        _d(M10x20[1], 2, M10x20[0], "Pump to bell housing")]),
    ("STD: 1Ph bell housing + coupling 1HP (80S) — THM pump", "AC Motor-1Ph*LK3015", [
        _d("Bell Housing-13082680", 1, 18139),
        _d("Drive Coupling-M28-19-17.5", 1, note="Not in Odoo yet"),
        _d(M10x35[1], 4, M10x35[0], "Motor to bell housing"),
        _d(M10x20[1], 2, M10x20[0], "Pump to bell housing")]),
    ("STD: 1Ph bell housing + coupling 1.5/2/3HP (100S) — THM pump",
     "AC Motor-1Ph*LK3023, AC Motor-1Ph*LK3024, AC Motor-1Ph*LK3298", [
        _d("Bell Housing-130826100", 1, 18137),
        _d("Drive Coupling-M28-24-17.5", 1, note="Not in Odoo yet"),
        _d(M10x35[1], 4, M10x35[0], "Motor to bell housing"),
        _d(M10x20[1], 2, M10x20[0], "Pump to bell housing")]),
]


def apply():
    _seed_1ph_thm()
    _link_1ph_couplings()
    _merge_qty_families()
    _compact_mounting_2026_12()


# 2026-12-11 — compact catalog: "…-1 No / -2 Nos …" options → one option with a Qty box
QTY_FAMILIES = [
    ("DC Valves", "DCVS", "with DC valve-Single Solenoid"),
    ("DC Valves", "DCVD", "with DC valve-Double Solenoid"),
    ("DC Valves", "DCVL", "with Lever Operated DCV (1 lever per spool)"),
    ("TC Valves", "TCVAB", "with Modular Throttle Check valve-AB line"),
    ("DPOC Valves", "DPOC", "with Dual Pilot Check valve"),
    ("Special Addon", "DCBV", "Dual Counter Balance valve -30lpm"),
    ("Special Addon", "CPB", "Double Blocking valve Block"),
]


def _merge_qty_families():
    import re
    from models import CppHeading, CppOption, Project
    key = "seed:cpp_qty_box_families"
    if db.session.get(AiState, key):
        return
    projects = [p for p in Project.query.all() if (p.cpp_config or {}).get("selections")]
    for head_name, prefix, desc in QTY_FAMILIES:
        h = CppHeading.query.filter_by(name=head_name).first()
        if not h:
            continue
        fam = []
        for o in h.options:
            m = re.fullmatch(re.escape(prefix) + r"(\d+)", o.model_code or "")
            if m:
                fam.append((int(m.group(1)), o))
        if not fam:
            continue
        fam.sort(key=lambda t: t[0])
        n_keep, keep = fam[0]
        if n_keep != 1:
            continue                      # no "1" option — leave this family alone
        for n, o in fam[1:]:
            if not keep.components and o.components:
                keep.components = [{**c, "qty": float(c.get("qty") or 1) / n} for c in o.components]
            for p in projects:
                cfg = dict(p.cpp_config)
                sel = dict(cfg.get("selections") or {})
                if str(sel.get(str(h.id))) == str(o.id):
                    sel[str(h.id)] = keep.id
                    qtys = dict(cfg.get("qtys") or {})
                    qtys[str(h.id)] = n
                    p.cpp_config = {**cfg, "selections": sel, "qtys": qtys}
            if o.is_default:
                keep.is_default = True
            db.session.delete(o)
        keep.qty_box = True
        keep.description = desc
    db.session.add(AiState(key=key, value="done"))
    db.session.commit()


# 2026-12-11 — couplings created in Odoo by the user → link the name-only lines
COUPLING_LINKS = {
    "Drive Coupling-M28-11-17.5": (17778, "Drive Coupling-M28-11x17.5"),
    "Drive Coupling-M28-14-17.5": (21084, "Drive Coupling-M28-14x17.5"),
    "Drive Coupling-M28-19-17.5": (21085, "Drive Coupling-M28-19x17.5"),
    "Drive Coupling-M28-24-17.5": (21086, "Drive Coupling-M28-24x17.5"),
}


def _link_1ph_couplings():
    key = "seed:std_1ph_thm_couplings_linked"
    if db.session.get(AiState, key):
        return
    for r in BomDependencyRule.query.filter(BomDependencyRule.name.like("STD: 1Ph bell housing%")).all():
        deps, changed = [], False
        for d in r.dependents or []:
            d = dict(d)
            if d.get("name") in COUPLING_LINKS and not d.get("odoo_id"):
                d["odoo_id"], d["name"] = COUPLING_LINKS[d["name"]]
                d["note"] = ""
                changed = True
            deps.append(d)
        if changed:
            r.dependents = deps
    db.session.add(AiState(key=key, value="done"))
    db.session.commit()


def _seed_1ph_thm():
    key = "seed:std_1ph_thm_bell_housing"
    if db.session.get(AiState, key):
        return
    for name, motor_kw, deps in SEED_1PH_THM:
        if BomDependencyRule.query.filter_by(name=name).first():
            continue
        db.session.add(BomDependencyRule(
            name=name, is_active=True, pack_type="standard",
            trigger_type="category", trigger_keyword=motor_kw,
            requires_pair=True, pair_type="category", pair_keyword=THM_PAIR,
            dependents=deps))
    db.session.add(AiState(key=key, value="done"))
    db.session.commit()


# ────────────────────────────────────────────────────────────────────────────
# 2026-12-15 — Compact AC packs: new motor mounting configuration
# (Google Sheet "Compact PP Database"). Each Electric Motor option keeps its motor
# and gets flange + motor-side coupling + bolts; the pump-side coupling depends on
# the pump group, so it is a BOM Auto-Add Rule (3Ph B14 motors only — 1Ph uses a
# one-piece coupling). Bolt quantities are not in the sheet: 4 Nos each assumed.
# Parts are stored by name and linked to Odoo by exact name when quoted.
# ────────────────────────────────────────────────────────────────────────────

def _c(name, qty=1):
    return {"odoo_id": None, "name": name, "qty": float(qty)}


def _mount(flange, coupling, motor_bolt, manifold_bolt="Allen Bolt-M8x25"):
    return [_c(flange), _c(coupling), _c(motor_bolt, 4), _c(manifold_bolt, 4)]


_F71 = _mount("Aluminium Flange-560071", "Coupling-BJ-CPG-0014_[360001][Ø14 mm]", "Allen Bolt-M6x15")
_F80 = _mount("Aluminium Flange-560080", "Coupling-BJ-CPG-0015_[360002][Ø19 mm]", "Allen Bolt-M6x15")
_F90 = _mount("Aluminium Flange-BJ-FLG-0009_[560090]", "Coupling-BJ-CPG-0016_[360003][Ø24 mm]", "Allen Bolt-M8x25")
_F100 = _mount("Aluminium Flange-BJ-FLG-0006_[560100]", "Coupling-BJ-CPG-0017_[360004][Ø28 mm]", "Allen Bolt-M8x50")
_LK100 = _mount("Flange-BJ-FLG-IHD-001-3", "Coupling-BJ-CPG-0005[Ø24 mm]", "Allen Bolt-M10x25")

COMPACT_MOUNTING = {   # Electric Motor option model code → mounting parts
    "A3B14S14PRM/0.5": _F71,                         # frame 71
    "A3B14S14PRM/0.75": _F80, "A3B14S14PRM/1": _F80,  # frame 80
    "A3B14S14PRM/1.5": _F90, "A3B14S14PRM/2": _F90,   # frame 90S / 90L
    "A3B14S14PRM/3": _F100,                          # frame 100
    "A3B14S14PRM/5": _F100,                          # frame 112 (same flange & coupling as 100)
    "A1RFS1GL/0.25": _mount("Aluminium Flange-BJ-FLG-0009_[560090]", "Coupling-BJ-CPG-0009[Ø11 mm]",
                            "Allen Bolt-M8x30"),     # LK3195, 63S
    "A1RFS1GL/0.5": _mount("Flange-BJ-FLG-IHD-001-1", "Coupling-BJ-CPG-0008[Ø14 mm]",
                           "Allen Bolt-M8x30"),      # LK3175, 71S
    "A1RFS1GL/1": _mount("Flange-BJ-FLG-IHD-001-2", "Coupling-BJ-CPG-0004[Ø19 mm]",
                         "Allen Bolt-M10x25"),       # LK3015, 80S
    "A1RFS1GL/1.5": _LK100, "A1RFS1GL/2": _LK100, "A1RFS1GL/3": _LK100,   # LK3023/3024/3298, 100S
}

# Pump group from the Odoo name: GP-F1xx series = 0.5P, GP-F2xx / CBK / BKP1 = 1P
COMPACT_PUMP_COUPLING_RULES = [
    ("CPP: Pump-side coupling — 0.5P pump (3Ph B14 motor)",
     "Gear Pump-*GP-F10*, Gear Pump-*GP-F-10*", "Coupling-BJ-CPG-0019_[360006]"),
    ("CPP: Pump-side coupling — 1P pump (3Ph B14 motor)",
     "Gear Pump-*GP-F20*, Gear Pump-CBK*, Gear Pump-*BKP1*", "Coupling-BJ-CPG-0013_[360005]"),
]

_OLD_MOUNT_WORDS = ("flange", "coupling", "adaptor", "allen bolt")


def _compact_mounting_2026_12():
    from models import CppHeading, AiAlert
    key = "seed:cpp_mounting_2026_12"
    if db.session.get(AiState, key):
        return
    changed, missing = [], []
    head = CppHeading.query.filter_by(name="Electric Motor").first()
    by_code = {o.model_code: o for o in (head.options if head else [])}
    for code, parts in COMPACT_MOUNTING.items():
        o = by_code.get(code)
        if not o:
            missing.append(code)
            continue
        keep = [c for c in (o.components or [])
                if (c.get("name") or "").lower().startswith(("ac motor", "dc motor"))
                or not any(w in (c.get("name") or "").lower() for w in _OLD_MOUNT_WORDS)]
        o.components = keep + [dict(p) for p in parts]
        changed.append(code)

    # Older compact rules that add flanges/couplings would double up — switch them off
    # (not deleted: they can be switched back on from the BOM Rules page).
    turned_off = []
    for r in BomDependencyRule.query.filter_by(pack_type="compact", is_active=True).all():
        names = " ".join((d.get("name") or "").lower() for d in (r.dependents or []))
        if "flange" in names or "coupling" in names or "adaptor" in names:
            r.is_active = False
            turned_off.append(r.name)

    for name, pump_kw, coupling in COMPACT_PUMP_COUPLING_RULES:
        if BomDependencyRule.query.filter_by(name=name).first():
            continue
        db.session.add(BomDependencyRule(
            name=name, is_active=True, pack_type="compact",
            trigger_type="category", trigger_keyword=pump_kw,
            requires_pair=True, pair_type="category", pair_keyword="AC Motor-3Ph*B14*",
            dependents=[_d(coupling, 1, note="Pump-side coupling")]))

    msg = (f"Compact PP Catalog updated to the new motor mounting configuration: "
           f"{len(changed)} motor options now carry flange, motor-side coupling and bolts; "
           f"pump-side coupling added as 2 BOM rules (0.5P / 1P).")
    if turned_off:
        msg += " Older compact rules switched off to avoid double parts: " + "; ".join(turned_off) + "."
    if missing:
        msg += " Motor options not found in the catalog: " + ", ".join(missing) + "."
    db.session.add(AiAlert(project_id=None, key=key, level="info", source="system",
                           page=None, msg=msg))
    db.session.add(AiState(key=key, value="done"))
    db.session.commit()
