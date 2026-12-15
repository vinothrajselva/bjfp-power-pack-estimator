"""Automatic BOM dependents.

A BOM line is either a *main* line (picked by the user, or from pump/motor/CPP
selection) or an *auto* line (has `auto_key` = "<rule_id>:<dependent index>").
`reconcile` rebuilds the auto lines from the main lines every time the BOM
changes:
  - one line per rule dependent (never merged — the reason stays visible)
  - qty = rule qty x trigger item qty
  - lines the user deleted (project.auto_excluded) stay out
  - lines the user edited (auto_locked) keep the user's qty/price
  - lines whose trigger is gone are removed
Prices for unlocked lines come live from Odoo.
"""

from datetime import datetime

from bom_rules import active_rules_for, compute_auto_lines, pump_flow_lpm
from cpp import odoo_prices
import top_plate


def split_bom(bom_items):
    main = [b for b in bom_items if not b.get("auto_key")]
    auto = {b["auto_key"]: b for b in bom_items if b.get("auto_key")}
    return main, auto


KEY_PRICE_MIN = 100.0   # ₹ — lines costing more than this are Key components by default


def apply_default_keys(lines):
    """Key = unit price above ₹100, unless the user ticked/unticked the line (key_manual)."""
    for l in lines or []:
        if not l.get("key_manual"):
            l["is_key"] = float(l.get("unit_price") or 0) > KEY_PRICE_MIN
    return lines


def reconcile(bom_items, pack_type, excluded, client, power=None, notices=None):
    """notices: optional list — messages for the user (e.g. 'pick the top plate') are appended."""
    main, existing = split_bom(bom_items or [])
    excluded = set(excluded or [])
    trigger_items = [{"odoo_id": m.get("odoo_id"), "name": m.get("name", ""),
                      "qty": m.get("qty") or 1} for m in main if m.get("name")]
    flow = pump_flow_lpm(trigger_items, power)
    desired = compute_auto_lines(active_rules_for(pack_type), trigger_items, flow)
    if pack_type == "standard":
        tp, msg = top_plate.top_plate_line(trigger_items + desired, client)
        if tp:
            desired.append(tp)
        if msg and notices is not None:
            notices.append(msg)
    desired = [d for d in desired if d["auto_key"] not in excluded]

    need_price = {d["odoo_id"] for d in desired
                  if d["odoo_id"] and not existing.get(d["auto_key"], {}).get("auto_locked")}
    prices = odoo_prices(client, need_price) if need_price else {}

    auto_lines = []
    for d in desired:
        prev = existing.get(d["auto_key"])
        line = {**d, "is_key": bool(prev and prev.get("is_key")), "auto_locked": False,
                "key_manual": bool(prev and prev.get("key_manual"))}
        if prev and prev.get("auto_locked"):
            # user changed this line — keep their numbers, refresh only the reason text
            line.update({k: prev[k] for k in ("qty", "unit_price", "name", "code", "odoo_id")
                         if k in prev})
            line["auto_locked"] = True
        else:
            p = prices.get(int(d["odoo_id"])) if d["odoo_id"] else None
            if p:
                line["name"], line["code"] = p["name"], p["code"] or d["code"]
            line["unit_price"] = round(p["price"], 2) if p else d["rule_price"]
        line["total"] = round(float(line["qty"]) * float(line["unit_price"] or 0), 2)
        line.pop("rule_price", None)
        auto_lines.append(line)

    out = apply_default_keys(main + auto_lines)
    for i, l in enumerate(out, 1):
        l["line"] = i
    return out


def snapshot_revision(project, note=""):
    """Store the current BOM as revision N and move the project to N+1."""
    hist = list(project.bom_history or [])
    rev = project.bom_revision or 0
    hist.append({"rev": rev, "saved_at": datetime.now().strftime("%d-%b-%Y %H:%M"),
                 "note": note, "bom_items": list(project.bom_items or [])})
    project.bom_history = hist
    project.bom_revision = rev + 1
