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
