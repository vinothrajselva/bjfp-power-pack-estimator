import re

COMPACT_MAX_FLOW_LPM = 12.0   # compact packs can't be built above this pump flow

PACK_TYPES = {"compact": "Compact Power Pack", "standard": "Standard Power Pack (Bell Housing)"}


def active_rules_for(pack_type):
    """Active rules that apply to this pack type. No pack type chosen → only 'all' rules,
    so compact and standard rules never mix."""
    from models import BomDependencyRule
    allowed = ["all"] + ([pack_type] if pack_type in PACK_TYPES else [])
    return (BomDependencyRule.query.filter_by(is_active=True)
            .filter(BomDependencyRule.pack_type.in_(allowed)).all())


def _keyword_matches(kw, name):
    """kw may contain '*' as a wildcard for any run of characters, e.g.
    'AC Motor-3Ph*56*' matches any name containing 'AC Motor-3Ph', then
    anything, then '56'. Without '*' it's a plain substring match."""
    if "*" in kw:
        pattern = ".*".join(re.escape(part) for part in kw.split("*"))
        return re.search(pattern, name) is not None
    return kw in name


def _matches(item, m_type, odoo_id, keyword):
    if m_type == "product":
        return odoo_id is not None and item.get("odoo_id") and int(item["odoo_id"]) == int(odoo_id)
    if m_type == "category":
        name = (item.get("name") or "").lower()
        keywords = [k.strip().lower() for k in (keyword or "").split(",") if k.strip()]
        return bool(keywords) and any(_keyword_matches(kw, name) for kw in keywords)
    return False


_PUMP_CC = re.compile(r"gear pump\s*-\s*([\d.]+)\s*cc", re.I)


def pump_flow_lpm(main_items, power=None):
    """Pump flow for flow-range rules. Taken from the gear pump in the BOM
    ("Gear Pump-10CC…" → 10 cc/rev × speed ÷ 1000), so it follows the pump actually
    selected; falls back to the Power Calculation's pump flow. None if unknown."""
    power = power or {}
    speed = float(power.get("pump_speed") or 1440)
    flows = []
    for i in main_items:
        m = _PUMP_CC.search(i.get("name") or "")
        if m:
            try:
                flows.append(float(m.group(1)) * speed / 1000)
            except ValueError:
                pass
    if flows:
        return round(max(flows), 2)
    f = float(power.get("pump_flow") or 0)
    return round(f, 2) if f > 0 else None


def flow_in_range(rule, flow):
    if flow is None:
        return False
    lo, hi = rule.flow_min, rule.flow_max
    return (lo is None or flow > lo) and (hi is None or flow <= hi)


def flow_range_text(rule):
    lo, hi = rule.flow_min, rule.flow_max
    if lo and hi is not None:
        return f"above {lo:g} up to {hi:g} lpm"
    if hi is not None:
        return f"up to {hi:g} lpm"
    return f"above {lo or 0:g} lpm"


def compute_auto_lines(rules, main_items, flow=None):
    """Every dependent each triggered rule requires — one line per rule dependent, never merged,
    qty = rule qty x total qty of the matching trigger items. main_items: [{odoo_id, name, qty}].
    flow: pump flow in lpm, for 'flow' rules (they fire once, qty not multiplied)."""
    out = []
    for r in rules:
        if r.trigger_type == "flow":
            if not flow_in_range(r, flow):
                continue
            trig = [{"name": f"pump flow {flow:g} lpm", "qty": 1}]
        else:
            trig = [i for i in main_items if _matches(i, r.trigger_type, r.trigger_odoo_id, r.trigger_keyword)
                    and not (r.trigger_exclude and _matches(i, "category", None, r.trigger_exclude))]
        if not trig:
            continue
        if r.requires_pair and not any(
                _matches(i, r.pair_type, r.pair_odoo_id, r.pair_keyword) for i in main_items):
            continue
        mult = sum(float(i.get("qty") or 1) for i in trig)
        trig_names = ", ".join(dict.fromkeys(i.get("name", "") for i in trig))
        for idx, dep in enumerate(r.dependents or []):
            base_qty = float(dep.get("qty") or 1)
            out.append({
                "auto_key": f"{r.id}:{idx}",
                "auto_rule_id": r.id,
                "auto_rule_name": r.name,
                "auto_note": dep.get("note") or "",
                "auto_trigger": trig_names,
                "odoo_id": dep.get("odoo_id"),
                "code": dep.get("code") or "",
                "name": dep.get("name", ""),
                "qty": round(base_qty * mult, 3),
                "rule_price": float(dep.get("price") or 0),
            })
    return out
