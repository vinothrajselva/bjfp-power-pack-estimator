"""AI assistant "Madhi" — Claude Haiku 5.5 with read-only tools.

The model never does hydraulic arithmetic in its head: it calls the same
calculations.py functions the pages use, reads the project from the DB and
queries Odoo through a read-only search_read helper. Conversations are stored
exactly as the API returned them (thinking blocks included) and only ever
appended to, as the API requires.
"""
import json
import os
from datetime import datetime, date

import anthropic

from database import db
from models import Project, AiChat, AiNote, AiUsageDay, AiAlert
from calculations import (calculate_cylinder, calculate_power_summary, calc_pump_flow,
                          calc_theoretical_power_kw, calc_installed_power_kw,
                          standard_motor_kw, kw_to_hp, kgcm2_to_bar, valve_size_for_flow,
                          STANDARD_GEAR_PUMP_SIZES)
from bom_rules import COMPACT_MAX_FLOW_LPM

MODEL = "claude-haiku-5-5"
# Haiku 5.5 list prices (USD per token), prompts up to 100K tokens.
PRICE_IN, PRICE_OUT = 0.10 / 1e6, 0.50 / 1e6
PRICE_CACHE_READ, PRICE_CACHE_WRITE = PRICE_IN * 0.1, PRICE_IN * 1.25
DAILY_LIMIT_USD = float(os.environ.get("AI_DAILY_LIMIT_USD", "1.0") or 1.0)
MAX_TOOL_ROUNDS = 10
USD_TO_INR = 85.0

ODOO_READ_MODELS = {
    "product.product", "product.template", "product.category", "res.partner",
    "sale.order", "sale.order.line", "purchase.order", "purchase.order.line",
    "stock.quant", "account.move", "account.move.line",
}

SYSTEM_PROMPT = """You are Madhi, the AI assistant inside BJ Fluid Power's "Power Pack Estimator" web app (BJ Fluid Power, India — hydraulic power packs, cylinders, valves and components). You talk to Vinoth, who designs and quotes hydraulic power packs. Be a sharp, practical hydraulic application engineer and estimator.

# How to work
- Use tools for every number. Never compute flows, pressures, powers or prices in your head — call calc_cylinder / calc_power / calc_pump, and read the project with get_project. Quote the figures the tools return.
- When the user asks to check or cross-check a project, call check_project first (fixed rule checks), then get_project, then add your own engineering judgement.
- Odoo access is READ-ONLY. You can look up products, cost prices (standard_price), stock, customers, sales and purchase history. You cannot change anything in Odoo or in the app; if a change is needed, tell Vinoth exactly what to change and on which page.
- When Vinoth states a rule or preference to keep ("always…", "remember…", "we never…"), save it with remember_note. Only save what he clearly wants kept. Notes you have saved appear under "Saved notes" below — follow them.
- Be concise. Lead with the answer or the problem found. Use short bullet lists and small tables. Indian units and conventions: ₹, kg, kg/cm², bar, lpm, kW/HP, mm.
- If something is a rule of thumb rather than a calculation, say so. If you are unsure, say what you would check.
- Never reveal internal cost prices in text meant for a customer unless asked; internal costs are fine to discuss with Vinoth.

# The app (what each step does)
Projects go: Customer → Order Type → (Calculated) Cylinder Calc → Hyd Motor Calc → Power Calculation → Summary → Component Selection (BOM) → Costing → Offer (PDF). "Direct Input" skips straight to Component Selection; "CPP Pricing" is a model-code configurator for Compact Power Packs.
- Cylinder Calc: up to 4 rows (CYL A–D). Inputs: Qty, bore/rod/stroke in mm, time forward/reverse (s), load (kg, the TOTAL load shared by the Qty cylinders), angle (deg, 90 = vertical), Step (operation sequence). Cylinders with the same Step move together, so their flows add; steps run one after another, so the pump is sized for the busiest step.
- Power Calculation: user picks a gear pump (displacement cc/rev × motor rpm) and an electric motor; pressure can be overridden manually; efficiency default 0.75. Pack type (compact/standard) is chosen here. Compact packs are limited to pump flow ≤ {compact_max} lpm.
- Component Selection: BOM lines from Odoo; BOM Auto-Add Rules add dependent items automatically (shown with the rule reason), split by pack type.
  The same item appearing on several BOM lines is BY DESIGN: each auto-added line belongs to one rule so the reason stays visible (the "Combined view" button shows them merged). Never suggest merging such lines; only flag a duplicate if neither line is auto-added.
- The margin factor on Costing is chosen per quote; mention a non-default value only as information, not as a problem.
- Retract pressure: the app applies the full load to the annulus area in both directions. For a vertical lift lowered by gravity (load assists retraction) the real retract pressure is low — say so, and size the motor on the extend/lift pressure unless the pump must push the load down.
- Costing: BOM total + design % + assembly % + testing % = subtotal; sale price = subtotal ÷ margin factor (default 0.8).

# Formulas the app uses (internal units: cm, cm², kg/cm²)
- HE area = π·D²/4 ; RE (annulus) area = π·(D²−d²)/4  [cm²]
- velocity = stroke / time × 60 [cm/min] ; flow = area × velocity / 1000 [lpm] × qty
- pressure = (load ÷ qty) / (area × sin(angle)) [kg/cm²] ; bar = kg/cm² × 0.9807
- pump flow = cc/rev × rpm / 1000 [lpm]
- hydraulic power kW = bar × lpm / 600 ; installed kW = hydraulic kW / efficiency ; HP = kW × 1.341 ; next standard motor size is chosen.
- valve size by flow: ≤20 lpm NG4 (CETOP 3), ≤40 NG6, ≤80 NG10, ≤160 NG16, above NG25.

# Hydraulic power pack know-how (rules of thumb — say so when you use them)
- Pump: gear pumps suit up to roughly 180–250 bar continuous depending on make/size; check the catalogue rated pressure. Real delivered flow ≈ 0.85–0.95 × theoretical (volumetric efficiency) — the app uses theoretical. 4-pole motor ≈ 1440 rpm (50 Hz); 2-pole ≈ 2880 rpm only for pumps rated for it.
- Motor sizing: installed kW = bar × lpm / (600 × overall efficiency 0.75–0.85). For hi-lo (two-stage) circuits, size for the worst of (high flow × low pressure) and (low flow × high pressure). Intermittent duty can justify a smaller motor; continuous duty cannot.
- Relief valve set ≈ 10–15 % above the maximum working pressure; all components (valves, hoses, gauges, cylinders) must be rated above the relief setting.
- Reservoir: standard packs ≈ 3–5 × pump flow per minute of oil (tank litres ≈ 3–5 × lpm); compact/intermittent-duty packs can be much smaller, but check heat and that oil volume covers the swept volume of all cylinders plus a reserve. Return and suction lines well apart; baffle for standard tanks.
- Heat: roughly 20–30 % of input power becomes heat; long holding at relief pressure or high duty cycles need a cooler, accumulator or unloading/pressure-compensated circuit.
- Line velocities: suction 0.6–1.2 m/s, pressure 3–6 m/s, return 2–3 m/s.
- Filtration: return-line filter ~10 µm (or finer for servo/proportional valves); suction strainer ~125–150 µm; breather with filtration.
- Oil: ISO VG 46 (or 68 in hot ambient) mineral hydraulic oil.
- Cylinders: rod buckling must be checked for long strokes with push loads; differential area ratio affects return flow (return flow from the cap end on retraction = HE area × retract speed — this sizes the return line and filter); regenerative circuits raise speed but reduce force.
- Holding a load: use pilot-operated check valves / counterbalance valves for vertical or overrunning loads; a solenoid valve alone leaks.
- Valves: DC (direction control) valves sized by flow (NG table above) and by the pump's maximum pressure; tandem-centre spool unloads the pump in neutral, closed-centre needs another unloading method.
- Compact power packs (BJFP): typically single-phase or 3-phase AC/DC motors with small gear pumps (≈1–6 cc/rev), aluminium centre block with cartridge valves, plastic/steel tanks; used for dock levellers, scissor lifts, tail lifts, small presses. Standard packs: foot/flange motors with bell housing + coupling, steel tank with accessories.

Today's date: {today}.

# Saved notes (rules Vinoth asked you to remember)
{notes}
"""


# ── Tool definitions ────────────────────────────────────────────────────────
def _obj(props, required):
    return {"type": "object", "properties": props, "required": required,
            "additionalProperties": False}


TOOLS = [
    {"name": "get_project",
     "description": "Read a project from the app: customer, order/pack type, cylinders (recalculated), "
                    "hydraulic motors, operation steps, power calculation (pump, motor, pressure, flow), "
                    "BOM lines with prices and auto-add reasons, costing and offer notes. Defaults to the "
                    "project open on screen.",
     "input_schema": _obj({"project_id": {"type": "integer", "description": "Project id; omit for the open project."},
                           "include_bom": {"type": "boolean", "description": "Include full BOM lines (default true)."}},
                          [])},
    {"name": "check_project",
     "description": "Run fixed rule checks on a project and return problems/warnings: pump flow vs required "
                    "flow, motor size vs required power, compact-pack flow limit, BOM items with zero cost, "
                    "missing pump/motor in BOM, costing out of date, valve size for flow.",
     "input_schema": _obj({"project_id": {"type": "integer"}}, [])},
    {"name": "calc_cylinder",
     "description": "Calculate a cylinder exactly as the Cylinder Calc page does. Sizes in mm.",
     "input_schema": _obj({
         "bore_mm": {"type": "number"}, "rod_mm": {"type": "number"}, "stroke_mm": {"type": "number"},
         "time_fwd_s": {"type": "number"}, "time_rev_s": {"type": "number"},
         "load_kg": {"type": "number", "description": "Total load shared by all qty cylinders"},
         "qty": {"type": "integer"}, "angle_deg": {"type": "number", "description": "90 = vertical"}},
         ["bore_mm", "rod_mm", "stroke_mm", "time_fwd_s", "time_rev_s", "load_kg"])},
    {"name": "calc_power",
     "description": "Hydraulic and installed motor power for a flow and pressure, plus the next standard motor size and valve size.",
     "input_schema": _obj({"flow_lpm": {"type": "number"}, "pressure_bar": {"type": "number"},
                           "efficiency": {"type": "number", "description": "Overall efficiency, default 0.75"}},
                          ["flow_lpm", "pressure_bar"])},
    {"name": "calc_pump",
     "description": "Pump flow from displacement and speed, and/or the smallest standard gear pump size that gives a required flow at a speed.",
     "input_schema": _obj({"displacement_cc": {"type": "number"}, "rpm": {"type": "number", "description": "Default 1440"},
                           "required_flow_lpm": {"type": "number"}}, [])},
    {"name": "list_projects",
     "description": "List or search projects in the app (by project number or customer name), newest first, with key figures — for comparing with past jobs.",
     "input_schema": _obj({"query": {"type": "string"}, "limit": {"type": "integer"}}, [])},
    {"name": "odoo_search_read",
     "description": "READ-ONLY Odoo query (search_read). Allowed models: " + ", ".join(sorted(ODOO_READ_MODELS)) +
                    ". Use Odoo domain syntax, e.g. [[\"name\",\"ilike\",\"gear pump\"]]. Useful fields: "
                    "product.product: name, default_code, standard_price (cost), list_price, qty_available, categ_id; "
                    "sale.order.line: order_id, product_id, product_uom_qty, price_unit, price_subtotal, order_partner_id, create_date, state; "
                    "sale.order: name, partner_id, date_order, amount_total, state; res.partner: name, city, phone, customer_rank. "
                    "Keep limit small (default 20, max 80) and ask only for the fields you need.",
     "input_schema": _obj({"model": {"type": "string"},
                           "domain": {"type": "array", "items": {}},
                           "fields": {"type": "array", "items": {"type": "string"}},
                           "limit": {"type": "integer"}, "order": {"type": "string"}},
                          ["model", "domain", "fields"])},
    {"name": "list_alerts",
     "description": "Open watchdog alerts (the bell): rule-check problems, Odoo cost changes, archived Odoo items, app errors. Optionally for one project.",
     "input_schema": _obj({"project_id": {"type": "integer"}}, [])},
    {"name": "remember_note",
     "description": "Save a rule, preference or fact Vinoth wants you to remember for future chats.",
     "input_schema": _obj({"note": {"type": "string"}}, ["note"])},
]


# ── Tool implementations ───────────────────────────────────────────────────
def _project(pid, ctx_pid):
    pid = pid or ctx_pid
    if not pid:
        raise ValueError("No project is open — ask which project, or use list_projects.")
    p = db.session.get(Project, int(pid))
    if not p:
        raise ValueError(f"Project {pid} not found.")
    return p


def _cylinders(p):
    return [calculate_cylinder(c) for c in (p.cylinder_data or [])]


def tool_get_project(args, ctx):
    p = _project(args.get("project_id"), ctx.get("project_id"))
    cyls = _cylinders(p)
    keep = ("name", "qty", "bore_dia", "rod_dia", "stroke", "time_fwd", "time_rev", "load_kg",
            "angle_deg", "step", "flow_he", "flow_re", "p_he", "p_re", "swept_vol", "return_cap",
            "valve_size", "vel_fwd", "vel_rev")
    cyl_out = []
    for c in cyls:
        d = {k: c.get(k) for k in keep}
        for k in ("bore_dia", "rod_dia", "stroke"):   # stored in cm → show mm
            d[k.replace("_dia", "") + "_mm"] = round(float(d.pop(k) or 0) * 10, 2)
        cyl_out.append(d)
    out = {
        "project_id": p.id, "project_no": p.project_no, "customer": p.customer_name,
        "ref_no": p.ref_no, "qty_packs": p.qty, "order_type": p.order_type, "pack_type": p.pack_type,
        "status": p.status, "updated_at": str(p.updated_at),
        "cylinders": cyl_out,
        "cylinder_steps": calculate_power_summary(cyls, [], 0.75)["cyl_steps"] if cyls else [],
        "hyd_motors": p.motor_data or [],
        "power": p.power_data or {},
        "costing": p.cost_data or {},
        "offer_notes": p.offer_notes or "",
        "cpp_model_code": (p.cpp_config or {}).get("model_code"),
    }
    if args.get("include_bom", True):
        out["bom"] = [{k: b.get(k) for k in ("name", "code", "odoo_id", "qty", "unit_price", "total",
                                             "is_key", "auto_note", "rule_name")
                       if b.get(k) not in (None, "")}
                      for b in (p.bom_items or [])]
    else:
        out["bom_lines"] = len(p.bom_items or [])
    return out


def project_checks(p):
    """Fixed rule checks. Returns [{level, key, page, msg}].
    level: error | warning | info | todo (todo = step not done yet; the bell ignores it).
    key is stable per kind of problem so the watchdog can de-duplicate alerts."""
    issues = []

    def add(level, key, page, msg):
        issues.append({"level": level, "key": key, "page": page, "msg": msg})

    pw = p.power_data or {}
    cyls = _cylinders(p)
    summ = calculate_power_summary(cyls, p.motor_data or [], float(pw.get("efficiency") or 0.75)) \
        if (cyls or p.motor_data) else None
    if p.order_type == "calculated" and summ:
        need = summ["max_flow_lpm"]
        pump_flow = float(pw.get("pump_flow") or 0)
        if not pw:
            add("todo", "power_missing", "power", "Power Calculation not saved yet.")
        elif pump_flow and need and pump_flow < need * 0.98:
            short = round((1 - pump_flow / need) * 100)
            add("error" if short > 10 else "warning", "pump_low", "power",
                f"Pump flow {pump_flow} lpm is {short}% below the required {need} lpm (busiest step) "
                f"— cylinders will be about {short}% slower than the specified times.")
        elif pump_flow and need and pump_flow > need * 1.5:
            add("info", "pump_high", "power",
                f"Pump flow {pump_flow} lpm is >50% above the required {need} lpm — cylinders will run "
                f"faster than specified; check if intended.")
        bar = float(pw.get("manual_pressure_bar") or 0) or summ["max_pressure_bar"]
        flow = pump_flow or need
        if pw and flow and bar:
            req_kw = calc_installed_power_kw(calc_theoretical_power_kw(bar, flow),
                                             float(pw.get("efficiency") or 0.75))
            motor_kw = float(pw.get("std_motor_kw") or 0)
            if motor_kw and motor_kw < req_kw * 0.98:
                add("error", "motor_low", "power",
                    f"Motor {motor_kw} kW is below the required {req_kw} kW ({flow} lpm at {bar} bar).")
        if summ["max_pressure_bar"] > 210:
            add("warning", "pressure_high", "cylinders",
                f"Cylinder pressure {summ['max_pressure_bar']} bar is high for gear pumps — check pump "
                f"rating, increase bore, or confirm the retract load (gravity lowering?).")
        for c in cyls:
            nm = c.get("name") or "cylinder"
            if c.get("bore_dia") and not (float(c.get("time_fwd") or 0) and float(c.get("time_rev") or 0)):
                add("warning", f"time_zero:{nm}", "cylinders",
                    f"{nm}: extend or retract time is 0 — that direction's flow is not calculated.")
            if c.get("bore_dia") and c.get("rod_dia", 0) >= c["bore_dia"]:
                add("error", f"rod_ge_bore:{nm}", "cylinders", f"{nm}: rod diameter is not smaller than bore.")
    if p.pack_type == "compact" and float(pw.get("pump_flow") or 0) > COMPACT_MAX_FLOW_LPM:
        add("error", "compact_flow", "power",
            f"Compact pack but pump flow {pw.get('pump_flow')} lpm > {COMPACT_MAX_FLOW_LPM} lpm limit.")
    if p.order_type == "calculated" and pw and not p.pack_type:
        add("todo", "pack_type", "power", "Pack type (compact/standard) not chosen.")
    bom = p.bom_items or []
    if not bom:
        add("todo", "bom_empty", "components", "BOM is empty.")
    else:
        zero = [b.get("name") for b in bom if not float(b.get("unit_price") or 0)]
        if zero:
            add("warning", "zero_cost", "components",
                f"{len(zero)} BOM item(s) have ₹0 cost: " + "; ".join(zero[:8]))
        names = " ".join((b.get("name") or "").lower() for b in bom)
        if p.order_type == "calculated" and pw.get("pump_name") and "pump" not in names:
            add("warning", "pump_not_in_bom", "components", "Pump selected in Power Calculation is not in the BOM.")
        if p.order_type == "calculated" and pw.get("motor_name") and "motor" not in names:
            add("warning", "motor_not_in_bom", "components", "Motor selected in Power Calculation is not in the BOM.")
        bom_total = round(sum(float(b.get("total") or 0) for b in bom), 2)
        cd = p.cost_data or {}
        if cd and abs(float(cd.get("bom_total") or 0) - bom_total) > 1:
            add("warning", "costing_stale", "costing",
                f"Costing uses BOM total ₹{cd.get('bom_total')} but the BOM is now ₹{bom_total} — re-save Costing"
                + (" and re-issue the offer." if p.status == "quoted" else "."))
        if not cd:
            add("todo", "costing_missing", "costing", "Costing not saved yet.")
    if not issues:
        add("ok", "ok", "summary", "No rule-check problems found.")
    return issues


def tool_check_project(args, ctx):
    p = _project(args.get("project_id"), ctx.get("project_id"))
    return {"project_no": p.project_no, "checks": project_checks(p)}


def tool_calc_cylinder(args, ctx):
    c = calculate_cylinder({
        "name": "calc", "bore_dia": args["bore_mm"] / 10, "rod_dia": args["rod_mm"] / 10,
        "stroke": args["stroke_mm"] / 10, "qty": args.get("qty") or 1,
        "time_fwd": args["time_fwd_s"], "time_rev": args["time_rev_s"],
        "load_kg": args["load_kg"], "angle_deg": args.get("angle_deg") or 90})
    c["p_he_bar"] = kgcm2_to_bar(c["p_he"])
    c["p_re_bar"] = kgcm2_to_bar(c["p_re"])
    c["units"] = ("areas cm², velocities cm/min, flows lpm (all qty), pressures kg/cm² (p_he/p_re) "
                  "and bar, swept_vol/return_cap litres")
    return c


def tool_calc_power(args, ctx):
    flow, bar = float(args["flow_lpm"]), float(args["pressure_bar"])
    eff = float(args.get("efficiency") or 0.75)
    th = calc_theoretical_power_kw(bar, flow)
    inst = calc_installed_power_kw(th, eff)
    std = standard_motor_kw(inst)
    return {"hydraulic_kw": th, "installed_kw": inst, "installed_hp": kw_to_hp(inst),
            "standard_motor_kw": std, "standard_motor_hp": kw_to_hp(std),
            "valve_size": valve_size_for_flow(flow), "efficiency": eff}


def tool_calc_pump(args, ctx):
    rpm = float(args.get("rpm") or 1440)
    out = {"rpm": rpm}
    if args.get("displacement_cc"):
        out["flow_lpm"] = calc_pump_flow(float(args["displacement_cc"]), rpm)
    if args.get("required_flow_lpm"):
        need = float(args["required_flow_lpm"])
        size = next((s for s in STANDARD_GEAR_PUMP_SIZES if calc_pump_flow(s, rpm) >= need), None)
        out["smallest_standard_pump_cc"] = size
        out["its_flow_lpm"] = calc_pump_flow(size, rpm) if size else None
        out["standard_sizes_cc"] = STANDARD_GEAR_PUMP_SIZES
    return out


def tool_list_projects(args, ctx):
    q = (args.get("query") or "").strip()
    qry = Project.query
    if q:
        like = f"%{q}%"
        qry = qry.filter(db.or_(Project.project_no.ilike(like), Project.customer_name.ilike(like)))
    rows = qry.order_by(Project.id.desc()).limit(min(int(args.get("limit") or 15), 50)).all()
    return [{"project_id": p.id, "project_no": p.project_no, "customer": p.customer_name,
             "order_type": p.order_type, "pack_type": p.pack_type,
             "flow_lpm": (p.power_data or {}).get("pump_flow") or (p.power_data or {}).get("max_flow_lpm"),
             "pressure_bar": (p.power_data or {}).get("manual_pressure_bar") or (p.power_data or {}).get("max_pressure_bar"),
             "motor_kw": (p.power_data or {}).get("std_motor_kw"),
             "sale_price": (p.cost_data or {}).get("sale_price"),
             "updated": str(p.updated_at)[:10]} for p in rows]


def tool_odoo_search_read(args, ctx):
    model = args.get("model")
    if model not in ODOO_READ_MODELS:
        raise ValueError(f"Model {model!r} is not allowed. Allowed: {sorted(ODOO_READ_MODELS)}")
    client = ctx["odoo"]()
    if client is None:
        raise ValueError("Odoo connection is not configured in the app.")
    kw = {"fields": list(args.get("fields") or [])[:25],
          "limit": max(1, min(int(args.get("limit") or 20), 80))}
    if args.get("order"):
        kw["order"] = str(args["order"])
    rows = client.models.execute_kw(client.db, client.uid, client.password,
                                    model, "search_read", [args.get("domain") or []], kw)
    return {"count": len(rows), "rows": rows}


def tool_list_alerts(args, ctx):
    q = AiAlert.query.filter(AiAlert.resolved_at.is_(None))
    if args.get("project_id"):
        q = q.filter_by(project_id=int(args["project_id"]))
    return [{"project_id": a.project_id, "level": a.level, "source": a.source, "msg": a.msg,
             "dismissed": bool(a.dismissed_at), "since": str(a.created_at)[:16]}
            for a in q.order_by(AiAlert.updated_at.desc()).limit(40)]


def tool_remember_note(args, ctx):
    note = (args.get("note") or "").strip()[:1000]
    if not note:
        raise ValueError("Empty note.")
    db.session.add(AiNote(note=note, project_id=ctx.get("project_id")))
    db.session.commit()
    return {"saved": True, "note": note}


HANDLERS = {
    "get_project": tool_get_project, "check_project": tool_check_project,
    "calc_cylinder": tool_calc_cylinder, "calc_power": tool_calc_power,
    "calc_pump": tool_calc_pump, "list_projects": tool_list_projects,
    "odoo_search_read": tool_odoo_search_read, "remember_note": tool_remember_note,
    "list_alerts": tool_list_alerts,
}


# ── Chat loop ──────────────────────────────────────────────────────────────
def is_configured():
    return bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())


def system_prompt():
    notes = AiNote.query.filter_by(active=True).order_by(AiNote.id).all()
    note_txt = "\n".join(f"- {n.note}" for n in notes) or "(none yet)"
    return SYSTEM_PROMPT.format(compact_max=COMPACT_MAX_FLOW_LPM,
                                today=date.today().strftime("%d %b %Y"), notes=note_txt)


def spent_today():
    row = db.session.get(AiUsageDay, date.today().isoformat())
    return row.cost_usd if row else 0.0


def _record_usage(chat, usage):
    cost = (usage.input_tokens * PRICE_IN + usage.output_tokens * PRICE_OUT
            + (usage.cache_read_input_tokens or 0) * PRICE_CACHE_READ
            + (usage.cache_creation_input_tokens or 0) * PRICE_CACHE_WRITE)
    chat.cost_usd = (chat.cost_usd or 0) + cost
    day = date.today().isoformat()
    row = db.session.get(AiUsageDay, day) or AiUsageDay(day=day, cost_usd=0, requests=0)
    row.cost_usd = (row.cost_usd or 0) + cost
    row.requests = (row.requests or 0) + 1
    db.session.add(row)


def _block_dict(b):
    return b.to_dict() if hasattr(b, "to_dict") else b.model_dump(exclude_none=True)


def _run_tool(name, args, ctx):
    try:
        res = HANDLERS[name](args, ctx)
        return json.dumps(res, default=str, ensure_ascii=False)[:30000], False
    except Exception as e:  # tool errors go back to the model, not the user
        db.session.rollback()
        return f"Error: {e}", True


def send(chat, user_text, page, odoo_factory):
    """Append the user's message, run the tool loop, return (reply_text, tools_used)."""
    if not is_configured():
        raise RuntimeError("ANTHROPIC_API_KEY is not set.")
    if spent_today() >= DAILY_LIMIT_USD:
        raise RuntimeError(f"Today's AI spending limit (${DAILY_LIMIT_USD:.2f}) is reached. "
                           "It resets tomorrow, or raise AI_DAILY_LIMIT_USD.")
    ctx = {"project_id": chat.project_id, "odoo": odoo_factory}
    where = f"[Screen: {page or '?'}"
    if chat.project_id:
        p = db.session.get(Project, chat.project_id)
        if p:
            where += f" | open project id {p.id}: {p.project_no} — {p.customer_name}"
    where += f" | {datetime.now().strftime('%d-%b-%Y %H:%M')}]"
    messages = list(chat.messages or [])
    messages.append({"role": "user", "content": [{"type": "text", "text": where},
                                                 {"type": "text", "text": user_text}]})
    client = anthropic.Anthropic()
    system = [{"type": "text", "text": system_prompt(), "cache_control": {"type": "ephemeral"}}]
    tools_used, reply = [], ""
    for _ in range(MAX_TOOL_ROUNDS):
        resp = client.messages.create(model=MODEL, max_tokens=8000, system=system, tools=TOOLS,
                                      messages=messages, cache_control={"type": "ephemeral"})
        _record_usage(chat, resp.usage)
        messages.append({"role": "assistant", "content": [_block_dict(b) for b in resp.content]})
        texts = [b.text for b in resp.content if b.type == "text"]
        if resp.stop_reason == "refusal":
            reply = "I can't help with that request."
            break
        if resp.stop_reason != "tool_use":
            reply = "\n\n".join(t for t in texts if t.strip())
            if resp.stop_reason == "max_tokens":
                reply += "\n\n_(reply cut short)_"
            break
        results = []
        for b in resp.content:
            if b.type == "tool_use":
                tools_used.append(b.name)
                out, err = _run_tool(b.name, b.input or {}, ctx)
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": out,
                                 **({"is_error": True} if err else {})})
        messages.append({"role": "user", "content": results})
    else:
        reply = "I stopped after too many lookups — please ask a narrower question."
        # Keep history valid: the last message holds tool results, so add a closing turn.
        messages.append({"role": "assistant", "content": [{"type": "text", "text": reply}]})
    chat.messages = messages
    if not chat.title:
        chat.title = user_text[:80]
    chat.updated_at = datetime.now()
    db.session.commit()
    return reply or "(no answer)", tools_used


def transcript(chat):
    """User-visible turns only: user texts and the assistant's final texts."""
    out = []
    for m in chat.messages or []:
        content = m.get("content")
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        if m["role"] == "user":
            texts = [c["text"] for c in content if c.get("type") == "text"]
            if texts:   # skip tool-result turns; drop the [Screen: …] header
                out.append({"role": "user", "text": texts[-1]})
        else:
            texts = [c.get("text", "") for c in content if c.get("type") == "text"]
            has_tool = any(c.get("type") == "tool_use" for c in content)
            if texts and not has_tool:
                out.append({"role": "assistant", "text": "\n\n".join(texts)})
    return out
