"""Compact Power Pack Pricing — quick model-code configurator.

Catalog (headings → options → Odoo components) lives in cpp_heading /
cpp_option, seeded from cpp_seed.json (exported from the BJ-Master Data
Google Sheet: Database + Module_BOM tabs). Every component price is read
live from Odoo by product id; the local product cache is only a fallback.
"""

import json
import os
import re
import time

from database import db
from models import CppHeading, CppOption, OdooProductCache, BomDependencyRule
from bom_rules import compute_auto_lines, active_rules_for, pump_flow_lpm

SEED_PATH = os.path.join(os.path.dirname(__file__), "cpp_seed.json")
_PRICE_TTL = 120          # seconds a live Odoo price is reused
_price_cache = {}         # odoo_id -> (fetched_at, {name, code, price})


def seed_catalog():
    """Insert the catalog from cpp_seed.json if the tables are empty."""
    if CppHeading.query.count():
        return
    with open(SEED_PATH, encoding="utf-8") as f:
        heads = json.load(f)
    for hi, h in enumerate(heads):
        head = CppHeading(name=h["name"], position=hi * 10, is_dp=h["is_dp"])
        db.session.add(head)
        for oi, o in enumerate(h["options"]):
            desc = (o["description"] or "").strip()
            if h["name"] == "Series":
                default = o["model_code"] == "BJCAPP"
            else:
                default = desc in ("-", "") or desc.lower().startswith("without")
            head.options.append(CppOption(
                model_code=o["model_code"], description=desc,
                components=[{"odoo_id": None, "name": c["name"], "qty": c["qty"]}
                            for c in o["components"]],
                position=oi * 10, is_default=default))
    db.session.commit()


# ────────────────────────────────────────────────────────────────────────────
# Live Odoo lookups
# ────────────────────────────────────────────────────────────────────────────

def resolve_unlinked(client, options=None):
    """Find Odoo ids for components stored by name only. Persists matches.
    Returns number of components newly linked."""
    options = options if options is not None else CppOption.query.all()
    pending = {c["name"] for o in options for c in (o.components or [])
               if not c.get("odoo_id") and c.get("name")}
    if not pending or client is None:
        return 0
    rows = client.models.execute_kw(
        client.db, client.uid, client.password, "product.product", "search_read",
        [[["name", "in", sorted(pending)]]], {"fields": ["id", "name"]})
    by_name = {r["name"].strip().lower(): r["id"] for r in rows}
    linked = 0
    for o in options:
        changed = False
        comps = []
        for c in o.components or []:
            c = dict(c)
            if not c.get("odoo_id"):
                oid = by_name.get((c.get("name") or "").strip().lower())
                if oid:
                    c["odoo_id"] = oid
                    linked += 1
                    changed = True
            comps.append(c)
        if changed:
            o.components = comps
    if linked:
        db.session.commit()
    return linked


def odoo_prices(client, odoo_ids):
    """{odoo_id: {name, code, price, source}} — live from Odoo, short TTL,
    falling back to the local product cache if Odoo can't be reached."""
    now = time.time()
    ids = {int(i) for i in odoo_ids if i}
    out, stale = {}, []
    for i in ids:
        hit = _price_cache.get(i)
        if hit and now - hit[0] < _PRICE_TTL:
            out[i] = hit[1]
        else:
            stale.append(i)
    if stale and client is not None:
        try:
            rows = client.models.execute_kw(
                client.db, client.uid, client.password, "product.product", "read",
                [stale], {"fields": ["id", "name", "default_code", "standard_price", "free_qty"]})
            for r in rows:
                info = {"name": r["name"], "code": r.get("default_code") or "",
                        "price": float(r.get("standard_price") or 0),
                        "free_qty": float(r.get("free_qty") or 0), "source": "odoo"}
                _price_cache[r["id"]] = (now, info)
                out[r["id"]] = info
            stale = [i for i in stale if i not in out]
        except Exception:
            pass
    for i in stale:  # Odoo unreachable or id gone — use cache
        row = OdooProductCache.query.filter_by(odoo_id=i).first()
        if row:
            out[i] = {"name": row.name, "code": row.default_code or "",
                      "price": float(row.standard_price or 0), "source": "cache"}
    return out


# ────────────────────────────────────────────────────────────────────────────
# Quote builder
# ────────────────────────────────────────────────────────────────────────────

LABEL_ONLY_HEADINGS = {"Series", "Mounting"}   # describe the pack; carry no parts


def is_none_option(opt):
    d = (opt.description or "").strip().lower()
    return d in ("-", "") or d.startswith("without")


def _needs_link(heading, opt, comps):
    """True when a selected option should cost something but isn't fully linked to Odoo."""
    if not opt or heading.name in LABEL_ONLY_HEADINGS or is_none_option(opt):
        return False
    return not comps or any(not c["linked"] for c in comps)


def option_qty(opt, qtys, heading_id):
    """Qty chosen for a Qty-box option (1 for normal options)."""
    if not opt or not opt.qty_box:
        return 1
    try:
        return max(1, int(float((qtys or {}).get(str(heading_id)) or 1)))
    except (TypeError, ValueError):
        return 1


def coded(opt, n):
    """Model code with the qty: DPOC1 + 3 → DPOC3, CPB01 + 2 → CPB02, DCVL1 + 4 → DCVL4."""
    code = opt.model_code
    if not opt.qty_box:
        return code
    m = re.search(r"(\d+)$", code)
    if not m:
        return f"{code}{n}"
    return code[:m.start()] + str(n).zfill(len(m.group(1)))


def model_code_for(selections, qtys):
    heads = CppHeading.query.order_by(CppHeading.position).all()
    parts = []
    for h in heads:
        oid = (selections or {}).get(str(h.id))
        opt = CppOption.query.get(int(oid)) if oid else None
        if opt and opt.heading_id == h.id:
            parts.append(coded(opt, option_qty(opt, qtys, h.id)))
    return "-".join(parts)


def clean_extras(extras):
    """Manually added items: [{odoo_id|None, name, code, qty, unit_price}] — drop blanks."""
    out = []
    for e in extras or []:
        name = (e.get("name") or "").strip()
        if not name and not e.get("odoo_id"):
            continue
        try:
            qty = max(0.0, float(e.get("qty") or 1))
            unit = max(0.0, float(e.get("unit_price") or 0))
        except (TypeError, ValueError):
            qty, unit = 1.0, 0.0
        out.append({"odoo_id": int(e["odoo_id"]) if e.get("odoo_id") else None,
                    "name": name, "code": (e.get("code") or "").strip(),
                    "qty": qty, "unit_price": unit})
    return out


def build_quote(client, selections, qtys=None, extras=None):
    """selections: {heading_id(str|int): option_id|None}; qtys: {heading_id: n} for Qty-box
    options; extras: manually added items. Returns rows, auto-added dependents, extras,
    full model code and total — priced live."""
    extras = clean_extras(extras)
    selections = {str(k): v for k, v in (selections or {}).items()}
    heads = CppHeading.query.order_by(CppHeading.position).all()
    chosen = []
    for h in heads:
        oid = selections.get(str(h.id))
        opt = CppOption.query.get(int(oid)) if oid else None
        if opt and opt.heading_id != h.id:
            opt = None
        chosen.append((h, opt))

    picked = [o for _, o in chosen if o]
    try:
        resolve_unlinked(client, picked)
    except Exception:
        pass

    rules = active_rules_for("compact")   # this configurator only builds compact packs
    ids = {c.get("odoo_id") for o in picked for c in (o.components or [])}
    ids |= {d.get("odoo_id") for r in rules for d in (r.dependents or [])}
    ids |= {e["odoo_id"] for e in extras if e["odoo_id"]}
    prices = odoo_prices(client, ids)

    rows, items_for_rules, total = [], [], 0.0
    for h, o in chosen:
        comps, row_total = [], 0.0
        n = option_qty(o, qtys, h.id)
        for c in (o.components if o else []) or []:
            p = prices.get(int(c["odoo_id"])) if c.get("odoo_id") else None
            qty = float(c.get("qty") or 1) * n
            unit = p["price"] if p else 0.0
            comps.append({"odoo_id": c.get("odoo_id"),
                          "name": p["name"] if p else c.get("name", ""),
                          "code": p["code"] if p else "",
                          "qty": qty, "unit_price": round(unit, 2),
                          "total": round(unit * qty, 2),
                          "free_qty": p.get("free_qty") if p else None,
                          "linked": bool(p), "source": p["source"] if p else None})
            row_total += unit * qty
            items_for_rules.append({"odoo_id": c.get("odoo_id"), "qty": qty,
                                    "name": p["name"] if p else c.get("name", "")})
        total += row_total
        rows.append({"heading_id": h.id, "heading": h.name, "is_dp": h.is_dp,
                     "option_id": o.id if o else None,
                     "qty_box": bool(o and o.qty_box), "qty": n,
                     "model_code": coded(o, n) if o else "",
                     "description": o.description if o else "",
                     "components": comps, "price": round(row_total, 2),
                     "unpriced": _needs_link(h, o, comps)})

    extra_rows = []   # manual items: Odoo-linked ones priced live, others at the typed price
    for e in extras:
        p = prices.get(e["odoo_id"]) if e["odoo_id"] else None
        unit = p["price"] if p else e["unit_price"]
        row = {"odoo_id": e["odoo_id"], "name": p["name"] if p else e["name"],
               "code": p["code"] if p else e["code"], "qty": e["qty"],
               "unit_price": round(unit, 2), "total": round(unit * e["qty"], 2),
               "free_qty": p.get("free_qty") if p else None, "linked": bool(p)}
        extra_rows.append(row)
        total += unit * e["qty"]
        items_for_rules.append({"odoo_id": e["odoo_id"], "qty": e["qty"], "name": row["name"]})

    dependents = []   # one line per rule dependent — never merged
    for d in compute_auto_lines(rules, items_for_rules, pump_flow_lpm(items_for_rules)):
        p = prices.get(int(d["odoo_id"])) if d.get("odoo_id") else None
        unit = p["price"] if p else d["rule_price"]
        qty = float(d["qty"])
        dependents.append({"auto_key": d["auto_key"], "rule_id": d["auto_rule_id"],
                           "rule_name": d["auto_rule_name"], "trigger": d["auto_trigger"],
                           "odoo_id": d["odoo_id"],
                           "name": p["name"] if p else d["name"],
                           "code": p["code"] if p else d["code"],
                           "qty": qty, "unit_price": round(unit, 2),
                           "total": round(unit * qty, 2), "note": d["auto_note"],
                           "linked": bool(p)})
        total += unit * qty

    model_code = "-".join(r["model_code"] for r in rows)
    return {"rows": rows, "dependents": dependents, "extras": extra_rows, "model_code": model_code,
            "total": round(total, 2)}


def quote_to_bom(quote):
    """Flatten a quote into project.bom_items lines (same shape the Components page uses)."""
    lines = []
    for r in quote["rows"]:
        for c in r["components"]:
            lines.append({"code": c["code"], "name": c["name"], "odoo_id": c["odoo_id"],
                          "qty": c["qty"], "unit_price": c["unit_price"], "total": c["total"],
                          "is_key": r["is_dp"], "auto_rule_id": None,
                          "auto_note": f'{r["heading"]}: {r["model_code"]}'})
    for e in quote.get("extras") or []:
        lines.append({"code": e["code"], "name": e["name"], "odoo_id": e["odoo_id"],
                      "qty": e["qty"], "unit_price": e["unit_price"], "total": e["total"],
                      "is_key": False, "auto_rule_id": None, "auto_note": "Added manually"})
    for d in quote["dependents"]:
        lines.append({"code": d["code"], "name": d["name"], "odoo_id": d["odoo_id"],
                      "qty": d["qty"], "unit_price": d["unit_price"], "total": d["total"],
                      "is_key": False, "auto_key": d["auto_key"], "auto_locked": False,
                      "auto_rule_id": d["rule_id"], "auto_rule_name": d["rule_name"],
                      "auto_trigger": d["trigger"], "auto_note": d["note"]})
    from auto_bom import apply_default_keys
    apply_default_keys(lines)
    for i, l in enumerate(lines, 1):
        l["line"] = i
    return lines
