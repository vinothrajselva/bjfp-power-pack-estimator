import os
import re
import json
from flask import (Flask, render_template, request, redirect, url_for,
                   session, jsonify, make_response, flash)
from database import db
from models import (OdooSettings, OdooProductCache, Project, BomDependencyRule,
                    ChatSession, ChatMessage, ChatNode, CppHeading, CppOption)
import product_name as pname
from offer_content import build_offer, offer_note, DEFAULT_MARGIN_FACTOR, DEFAULT_DELIVERY
from bom_rules import active_rules_for, PACK_TYPES, COMPACT_MAX_FLOW_LPM, flow_range_text
from calculations import (calculate_cylinder, calculate_power_summary, kgcm2_to_bar,
                            extract_pump_cc, calc_pump_flow, kw_to_hp,
                            calc_theoretical_power_kw, calc_installed_power_kw,
                            standard_motor_kw, STANDARD_GEAR_PUMP_SIZES)
from odoo_client import OdooClient
from pdf_generator import generate_offer_pdf
from services import (save_cylinder_data, save_hyd_motors, save_power_data,
                      merge_power_prefill)
import chat_flow
import cpp
import auto_bom
import assistant
import alerts
import odoo_offer
from models import AiChat, AiNote, AiAlert
from datetime import datetime

def database_url():
    """DATABASE_URL (Neon Postgres on Cloud Run) or the local SQLite file."""
    u = os.environ.get("DATABASE_URL", "").strip()
    if not u:
        return "sqlite:///compact_pp.db"
    for prefix in ("postgres://", "postgresql://"):
        if u.startswith(prefix):
            return "postgresql+psycopg://" + u[len(prefix):]
    return u


ON_CLOUD = bool(os.environ.get("K_SERVICE"))          # set by Cloud Run

def _load_local_ai_env():
    """Local runs: take the AI key from .env (Cloud Run sets it as an env var).
    Only AI settings are read — DATABASE_URL in .env must not switch local to Neon."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8-sig"):
        k, _, v = line.strip().partition("=")
        if k in ("ANTHROPIC_API_KEY", "AI_DAILY_LIMIT_USD") and v and not os.environ.get(k):
            os.environ[k] = v.strip().strip('"').strip("'")


_load_local_ai_env()
ADMIN_PASSPHRASE = os.environ.get("ADMIN_PASSPHRASE", "").strip()
EMBED_ORIGINS = os.environ.get(
    "EMBED_ORIGIN", "https://hydrakart.in https://www.hydrakart.in https://*.odoo.com").strip()

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "compact-pp-bjfp-2024")
if ON_CLOUD and not os.environ.get("SECRET_KEY"):
    raise RuntimeError("SECRET_KEY must be set on Cloud Run")
app.config["SQLALCHEMY_DATABASE_URI"] = database_url()
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
if app.config["SQLALCHEMY_DATABASE_URI"].startswith("postgresql"):
    # Neon drops idle connections — check before use, recycle every 5 min
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True, "pool_recycle": 300}
if ON_CLOUD:
    # The app runs inside an iframe on hydrakart.in → the session cookie is third-party
    app.config.update(SESSION_COOKIE_SAMESITE="None", SESSION_COOKIE_SECURE=True,
                      SESSION_COOKIE_PARTITIONED=True)

db.init_app(app)

with app.app_context():
    db.create_all()

    # ── Migration: bom_dependency_rule single dependent_* columns -> dependents JSON list ──
    from sqlalchemy import text, inspect as sa_inspect

    def table_cols(table):
        return [c["name"] for c in sa_inspect(db.engine).get_columns(table)]

    cols = table_cols("bom_dependency_rule")
    if "dependents" not in cols:
        db.session.execute(text("ALTER TABLE bom_dependency_rule ADD COLUMN dependents TEXT"))
        db.session.commit()
    for fcol, ftype in (("flow_min", "FLOAT"), ("flow_max", "FLOAT"), ("trigger_exclude", "TEXT")):
        if fcol not in cols:
            db.session.execute(text(f"ALTER TABLE bom_dependency_rule ADD COLUMN {fcol} {ftype}"))
            db.session.commit()
    if "pack_type" not in cols:
        db.session.execute(text("ALTER TABLE bom_dependency_rule ADD COLUMN pack_type TEXT DEFAULT 'all'"))
        # Existing rules: STD: = standard (bell housing) packs, everything else was built for compact packs
        db.session.execute(text("UPDATE bom_dependency_rule SET pack_type = "
                                "CASE WHEN name LIKE 'STD:%' THEN 'standard' ELSE 'compact' END"))
        db.session.commit()
    if "dependent_name" in cols:
        rows = db.session.execute(text(
            "SELECT id, dependent_odoo_id, dependent_code, dependent_name, dependent_price, dependent_qty, note "
            "FROM bom_dependency_rule WHERE dependents IS NULL"
        )).fetchall()
        for r in rows:
            rid, odoo_id, code, name, price, qty, note = r
            if not name:
                dependents_json = json.dumps([])
            else:
                dependents_json = json.dumps([{
                    "odoo_id": odoo_id, "code": code or "", "name": name,
                    "price": price or 0, "qty": qty or 1, "note": note or "",
                }])
            db.session.execute(
                text("UPDATE bom_dependency_rule SET dependents = :d WHERE id = :id"),
                {"d": dependents_json, "id": rid},
            )
        db.session.commit()
        # Legacy columns are now fully folded into `dependents` — drop them.
        # dependent_name is NOT NULL, so leaving it in place breaks every new
        # INSERT (the model no longer supplies it).
        for legacy_col in ("dependent_odoo_id", "dependent_code", "dependent_name",
                          "dependent_price", "dependent_qty", "note"):
            db.session.execute(text(
                f"ALTER TABLE bom_dependency_rule DROP COLUMN {legacy_col}"
            ))
        db.session.commit()

    # ── Migration: project.order_type ──────────────────────────────────────
    proj_cols = table_cols("project")
    if "order_type" not in proj_cols:
        db.session.execute(text(
            "ALTER TABLE project ADD COLUMN order_type TEXT DEFAULT 'calculated'"
        ))
        db.session.commit()
    if "customer_odoo_id" not in proj_cols:
        db.session.execute(text(
            "ALTER TABLE project ADD COLUMN customer_odoo_id INTEGER"
        ))
        db.session.commit()
    if "pack_type" not in proj_cols:
        db.session.execute(text("ALTER TABLE project ADD COLUMN pack_type TEXT"))
        db.session.commit()
    if "auto_bom" not in proj_cols:
        # Existing projects stay untouched (auto_bom = 0) until the user creates a new revision
        for ddl in ("ALTER TABLE project ADD COLUMN auto_bom BOOLEAN DEFAULT 0",
                    "ALTER TABLE project ADD COLUMN auto_excluded TEXT",
                    "ALTER TABLE project ADD COLUMN bom_revision INTEGER DEFAULT 0",
                    "ALTER TABLE project ADD COLUMN bom_history TEXT"):
            db.session.execute(text(ddl))
        db.session.commit()
    if "cpp_config" not in proj_cols:
        db.session.execute(text("ALTER TABLE project ADD COLUMN cpp_config TEXT"))
        db.session.commit()
    if "product_config" not in proj_cols:
        db.session.execute(text("ALTER TABLE project ADD COLUMN product_config TEXT"))
        db.session.commit()
    if "qty_box" not in table_cols("cpp_option"):
        db.session.execute(text("ALTER TABLE cpp_option ADD COLUMN qty_box BOOLEAN DEFAULT FALSE"))
        db.session.commit()
    if "odoo_sync" not in proj_cols:
        jtype = "JSON" if db.engine.dialect.name == "postgresql" else "TEXT"
        db.session.execute(text(f"ALTER TABLE project ADD COLUMN odoo_sync {jtype}"))
        db.session.commit()

    # ── Seed: Compact Power Pack Pricing catalog (first run only) ──────────
    cpp.seed_catalog()

    # ── One-time BOM rule additions (1Ph + THM bell housing etc.) ─────────
    import rule_seeds
    rule_seeds.apply()

    # ── Seed: guided-call question tree (first run only) ───────────────────
    from models import ChatNode
    if ChatNode.query.count() == 0:
        for i, n in enumerate(chat_flow.SEED_NODES):
            db.session.add(ChatNode(sort_order=i * 10, **n))
        db.session.commit()



# ── Access: settings pages need the admin passphrase (only when ADMIN_PASSPHRASE is set) ──
ADMIN_PREFIXES = ("/odoo-settings", "/bom-rules", "/cpp-catalog", "/chat-tree")


def is_admin():
    return not ADMIN_PASSPHRASE or session.get("is_admin") is True


@app.before_request
def admin_gate():
    p = request.path
    if not ADMIN_PASSPHRASE or not p.startswith(ADMIN_PREFIXES) or is_admin():
        return None
    # Viewing rules/catalog/question tree is fine; changing them, or anything on the
    # Odoo Connection page, needs the passphrase.
    if request.method == "GET" and not p.startswith("/odoo-settings"):
        return None
    if request.method != "GET":
        flash("Admin passphrase needed to change settings.", "warning")
        return redirect(url_for("admin_login", next=request.referrer or p))
    return redirect(url_for("admin_login", next=p))


@app.route("/admin-login", methods=["GET", "POST"])
def admin_login():
    import hmac
    nxt = request.values.get("next") or url_for("index")
    if not nxt.startswith("/") and not nxt.startswith(request.host_url):
        nxt = url_for("index")
    error = None
    if request.method == "POST":
        if ADMIN_PASSPHRASE and hmac.compare_digest(
                request.form.get("passphrase", "").encode(), ADMIN_PASSPHRASE.encode()):
            session["is_admin"] = True
            session.permanent = True
            return redirect(nxt)
        error = "Wrong passphrase."
    return render_template("admin_login.html", next=nxt, error=error)


@app.route("/admin-logout")
def admin_logout():
    session.pop("is_admin", None)
    return redirect(url_for("index"))


@app.after_request
def security_headers(resp):
    resp.headers["Content-Security-Policy"] = f"frame-ancestors 'self' {EMBED_ORIGINS}"
    if resp.mimetype == "text/html":
        resp.headers["Cache-Control"] = "no-cache, must-revalidate"
    return resp


@app.context_processor
def inject_admin():
    return {"admin_required": bool(ADMIN_PASSPHRASE), "is_admin": is_admin()}


@app.context_processor
def inject_offer_note():
    return {"offer_note": offer_note}


@app.context_processor
def inject_now():
    return {"now": datetime.now().strftime("%d-%b-%Y")}
# ────────────────────────────────────────────────────────────────────────────
# Helpers
# ────────────────────────────────────────────────────────────────────────────

def get_odoo_client():
    cfg = OdooSettings.query.filter_by(is_active=True).first()
    if not cfg:
        return None
    return OdooClient(cfg.url, cfg.database, cfg.username, cfg.password)


def sync_odoo_cache(client):
    try:
        products = client.get_all_products()
        # Deduplicate — offset pagination can return the same product on two pages
        unique = {p["odoo_id"]: p for p in products}.values()
        OdooProductCache.query.delete()
        db.session.flush()
        for p in unique:
            db.session.add(OdooProductCache(
                odoo_id=p["odoo_id"],
                default_code=p["default_code"],
                name=p["name"],
                standard_price=p["standard_price"],
                qty_available=p["qty_available"],
                categ_name=p["categ_name"],
                uom_name=p["uom_name"],
                updated_at=datetime.now(),
            ))
        db.session.commit()
        cfg = OdooSettings.query.filter_by(is_active=True).first()
        if cfg:
            cfg.last_sync = datetime.now()
            db.session.commit()
    except Exception:
        db.session.rollback()
        raise


# ────────────────────────────────────────────────────────────────────────────
# Routes: Index
# ────────────────────────────────────────────────────────────────────────────

def is_autosave():
    """True when the request is a background auto-save from static/autosave.js."""
    return request.headers.get("X-Autosave") == "1"


def autosaved(**extra):
    return jsonify({"ok": True, "saved_at": datetime.now().strftime("%H:%M:%S"), **extra})


@app.route("/")
def index():
    projects = Project.query.order_by(Project.updated_at.desc()).limit(10).all()
    return render_template("index.html", projects=projects)


# ────────────────────────────────────────────────────────────────────────────
# Routes: Customer Details
# ────────────────────────────────────────────────────────────────────────────

@app.route("/customer", methods=["GET", "POST"])
@app.route("/project/<int:pid>/customer", methods=["GET", "POST"])
def customer(pid=None):
    project = Project.query.get(pid) if pid else None

    if request.method == "POST":
        customer_odoo_id = request.form.get("customer_odoo_id", "")
        data = {
            "project_no": request.form.get("project_no", ""),
            "customer_name": request.form.get("customer_name", ""),
            "customer_odoo_id": int(customer_odoo_id) if customer_odoo_id else None,
            "ref_no": request.form.get("ref_no", ""),
            "qty": int(request.form.get("qty", 1) or 1),
        }
        if project:
            for k, v in data.items():
                setattr(project, k, v)
            db.session.commit()
            pid = project.id
        else:
            if is_autosave() and not (data["project_no"].strip() and data["customer_name"].strip()):
                return jsonify({"ok": False, "message": "Saves once Project No & Customer are filled"})
            project = Project(**data, status="draft")
            db.session.add(project)
            db.session.commit()
            pid = project.id
        if is_autosave():
            return autosaved(pid=pid, url=url_for("customer", pid=pid))
        return redirect(url_for("order_type", pid=pid))

    return render_template("customer.html", project=project)


# ────────────────────────────────────────────────────────────────────────────
# Routes: Order Type (Calculated vs Direct Input)
# ────────────────────────────────────────────────────────────────────────────

@app.route("/project/<int:pid>/order-type", methods=["GET", "POST"])
def order_type(pid):
    project = Project.query.get_or_404(pid)

    if request.method == "POST":
        choice = request.form.get("order_type", "calculated")
        project.order_type = "direct" if choice == "direct" else "calculated"
        db.session.commit()
        if is_autosave():
            return autosaved()
        if project.order_type == "direct":
            return redirect(url_for("components", pid=pid))
        return redirect(url_for("cylinders", pid=pid))

    return render_template("order_type.html", project=project)


# ────────────────────────────────────────────────────────────────────────────
# Routes: Compact Power Pack Pricing (quick model-code configurator)
# Flow: Order Type → Power Calculation (pump, power, motor) → CPP Pricing → Components
# ────────────────────────────────────────────────────────────────────────────

@app.route("/project/<int:pid>/start-cpp")
def start_cpp(pid):
    project = Project.query.get_or_404(pid)
    project.order_type = "cpp"
    project.pack_type = "compact"
    db.session.commit()
    return redirect(url_for("power_calc", pid=pid))


def _sync_cpp_from_power(project, selections):
    """Pre-select the CPP Pump and Motor options that match the pump/motor picked on
    Power Calculation. Applied once per new pick, so a later change on the CPP page
    stays. Returns notes for picks that have no matching catalog option."""
    power = project.power_data or {}
    cfg = dict(project.cpp_config or {})
    sync = dict(cfg.get("power_sync") or {})
    notes, changed = [], False
    for key, label in (("pump", "pump"), ("motor", "motor")):
        try:
            oid = int(power.get(f"{key}_odoo_id") or 0)
        except (TypeError, ValueError):
            oid = 0
        if not oid or sync.get(key) == oid:
            continue
        match = next((o for o in CppOption.query.all()
                      if any(str(c.get("odoo_id") or "") == str(oid) for c in (o.components or []))),
                     None)
        if match:
            selections[str(match.heading_id)] = match.id
            sync[key] = oid
            changed = True
        else:
            notes.append(f'The {label} chosen on Power Calculation ({power.get(f"{key}_name") or oid}) '
                         f'is not linked to any option in the Compact PP Catalog — select the {label} '
                         f'option below by hand, or link it in the catalog.')
    if changed:
        cfg.update(selections=selections, power_sync=sync,
                   model_code=cpp.model_code_for(selections, cfg.get("qtys") or {}))
        project.cpp_config = cfg
        db.session.commit()
    return notes


def _cpp_catalog_payload():
    heads = CppHeading.query.order_by(CppHeading.position).all()
    return [{"id": h.id, "name": h.name, "is_dp": h.is_dp,
             "options": [{"id": o.id, "model_code": o.model_code,
                          "description": o.description, "is_default": o.is_default,
                          "qty_box": bool(o.qty_box),
                          "n_components": len(o.components or [])}
                         for o in h.options]}
            for h in heads]


@app.template_filter("regex_strip_qty")
def regex_strip_qty(code):
    """DPOC1 → DPOC, CPB01 → CPB (Qty-box options show the code without the qty)."""
    return re.sub(r"\d+$", "", code or "") or code


@app.route("/project/<int:pid>/cpp", methods=["GET", "POST"])
def cpp_pricing(pid):
    project = Project.query.get_or_404(pid)

    if request.method == "POST":
        try:
            selections = json.loads(request.form.get("selections") or "{}")
            qtys = json.loads(request.form.get("qtys") or "{}")
            extras = cpp.clean_extras(json.loads(request.form.get("extras") or "[]"))
        except ValueError:
            selections, qtys, extras = {}, {}, []
        if is_autosave():   # remember the choices; the BOM is built on "Build BOM & Continue"
            code = cpp.model_code_for(selections, qtys)
            project.cpp_config = {**(project.cpp_config or {}), "selections": selections,
                                  "qtys": qtys, "extras": extras, "model_code": code}
            db.session.commit()
            return autosaved(model_code=code)
        quote = cpp.build_quote(get_odoo_client(), selections, qtys, extras)
        project.cpp_config = {"selections": selections, "qtys": qtys, "extras": extras,
                              "model_code": quote["model_code"],
                              "power_sync": (project.cpp_config or {}).get("power_sync") or {}}
        project.bom_items = cpp.quote_to_bom(quote)
        project.order_type = "cpp"
        project.pack_type = "compact"
        db.session.commit()
        flash(f'BOM built for {quote["model_code"]} — review it below, then continue to costing.',
              "success")
        return redirect(url_for("components", pid=pid))

    catalog = _cpp_catalog_payload()
    saved = (project.cpp_config or {}).get("selections") or {}
    selections = {}
    for h in catalog:
        sel = saved.get(str(h["id"]))
        if sel is None:
            sel = next((o["id"] for o in h["options"] if o["is_default"]), None)
        selections[str(h["id"])] = sel
    sync_notes = _sync_cpp_from_power(project, selections)
    return render_template("cpp_pricing.html", project=project,
                           catalog=catalog, selections=selections, sync_notes=sync_notes,
                           power=project.power_data or {},
                           qtys=(project.cpp_config or {}).get("qtys") or {},
                           extras=(project.cpp_config or {}).get("extras") or [])


@app.route("/api/cpp/quote", methods=["POST"])
def api_cpp_quote():
    data = request.get_json(force=True) or {}
    try:
        return jsonify(cpp.build_quote(get_odoo_client(), data.get("selections") or {},
                                       data.get("qtys") or {}, data.get("extras") or []))
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/odoo-products/live")
def api_odoo_products_live():
    """Live Odoo product search (any category) for linking catalog components."""
    q = request.args.get("q", "").strip()
    client = get_odoo_client()
    if not client:
        return jsonify({"error": "Odoo not configured"}), 400
    try:
        rows = client.models.execute_kw(
            client.db, client.uid, client.password, "product.product", "search_read",
            [["|", ["name", "ilike", q], ["default_code", "ilike", q]]],
            {"fields": ["id", "name", "default_code", "standard_price", "free_qty"], "limit": 25,
             "order": "name asc"})
        return jsonify([{"odoo_id": r["id"], "name": r["name"],
                         "code": r.get("default_code") or "",
                         "price": float(r.get("standard_price") or 0),
                         "free_qty": float(r.get("free_qty") or 0)} for r in rows])
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/cpp-catalog")
def cpp_catalog():
    heads = CppHeading.query.order_by(CppHeading.position).all()
    return render_template("cpp_catalog.html", heads=heads)


@app.route("/cpp-catalog/resolve", methods=["POST"])
def cpp_catalog_resolve():
    client = get_odoo_client()
    if not client:
        flash("Odoo is not configured.", "danger")
        return redirect(url_for("cpp_catalog"))
    try:
        n = cpp.resolve_unlinked(client)
        flash(f"Linked {n} component(s) to Odoo products by exact name.", "success")
    except Exception as e:
        flash(f"Odoo lookup failed: {e}", "danger")
    return redirect(url_for("cpp_catalog"))


@app.route("/cpp-catalog/option/new/<int:heading_id>", methods=["GET", "POST"])
@app.route("/cpp-catalog/option/<int:oid>/edit", methods=["GET", "POST"])
def cpp_option_edit(oid=None, heading_id=None):
    opt = CppOption.query.get_or_404(oid) if oid else None
    heading = opt.heading if opt else CppHeading.query.get_or_404(heading_id)

    if request.method == "POST":
        ids = request.form.getlist("comp_odoo_id[]")
        names = request.form.getlist("comp_name[]")
        qtys = request.form.getlist("comp_qty[]")
        comps = []
        for i, name in enumerate(names):
            name = (name or "").strip()
            if not name:
                continue
            oid_raw = ids[i] if i < len(ids) else ""
            comps.append({"odoo_id": int(oid_raw) if oid_raw else None, "name": name,
                          "qty": float(qtys[i] or 1) if i < len(qtys) and qtys[i] else 1.0})
        code = request.form.get("model_code", "").strip()
        if not code:
            flash("Model code is required.", "danger")
            return redirect(request.url)
        if not opt:
            max_pos = max([o.position for o in heading.options] or [0])
            opt = CppOption(heading_id=heading.id, position=max_pos + 10)
            db.session.add(opt)
        opt.model_code = code
        opt.description = request.form.get("description", "").strip()
        opt.components = comps
        opt.qty_box = request.form.get("qty_box") == "on"
        if request.form.get("is_default") == "on":
            for o in heading.options:
                o.is_default = False
            opt.is_default = True
        else:
            opt.is_default = False
        db.session.commit()
        flash(f"Option {code} saved.", "success")
        return redirect(url_for("cpp_catalog") + f"#h{heading.id}")

    return render_template("cpp_option_edit.html", opt=opt, heading=heading)


@app.route("/cpp-catalog/option/<int:oid>/delete", methods=["POST"])
def cpp_option_delete(oid):
    opt = CppOption.query.get_or_404(oid)
    hid = opt.heading_id
    db.session.delete(opt)
    db.session.commit()
    flash(f"Option {opt.model_code} deleted.", "success")
    return redirect(url_for("cpp_catalog") + f"#h{hid}")


# ────────────────────────────────────────────────────────────────────────────
# Routes: Guided Call (Chat)
# ────────────────────────────────────────────────────────────────────────────

def _active_chat(project):
    return (ChatSession.query
            .filter_by(project_id=project.id, status="active")
            .order_by(ChatSession.id.desc()).first())


def _chat_log(session_id, role, node_key, text, parsed=None):
    db.session.add(ChatMessage(session_id=session_id, role=role,
                               node_key=node_key, raw_text=text,
                               parsed_value=parsed))


@app.route("/project/<int:pid>/chat")
def chat(pid):
    project = Project.query.get_or_404(pid)
    tree = chat_flow.load_tree()
    cs = _active_chat(project)

    # If the tree was edited and this session's node no longer exists, start over
    if cs and cs.current_node not in tree:
        cs.status = "abandoned"
        db.session.commit()
        cs = None

    if not cs:
        cs = ChatSession(project_id=project.id, status="active",
                         current_node=chat_flow.START_NODE,
                         context={}, node_history=[])
        db.session.add(cs)
        db.session.flush()
        q = chat_flow.node_payload(tree, cs.current_node, {})
        _chat_log(cs.id, "app", cs.current_node, q["question"])
        db.session.commit()

    msgs = (ChatMessage.query.filter_by(session_id=cs.id)
            .order_by(ChatMessage.id).all())
    boot = {
        "messages": [{"role": m.role, "text": m.raw_text} for m in msgs],
        "current": chat_flow.node_payload(tree, cs.current_node, cs.context or {}),
        "captured": chat_flow.captured_fields(cs.context or {}),
    }
    return render_template("chat.html", project=project, boot=boot)


def _finalize_chat(project, cs, ctx):
    out = chat_flow.build_outputs(ctx)
    project.order_type = "calculated"
    lines = []

    if out["branch"] == "cylinder":
        cyl = out["cylinder"]
        calc = save_cylinder_data(project, [cyl])[0]
        merge_power_prefill(project, manual_pressure_bar=out["design_pressure_bar"],
                            clear_required_flow=True)
        lines.append(f"Suggested cylinder: Ø{cyl['bore_dia']*10:.0f} mm bore "
                     f"× Ø{cyl['rod_dia']*10:.0f} mm rod × "
                     f"{cyl['stroke']*10:.0f} mm stroke "
                     f"(adjust on the Cylinder Calc page if needed).")
        lines.append(f"Required flow ≈ "
                     f"{max(calc['flow_he'], calc['flow_re']):.2f} LPM, "
                     f"actual pressure {calc['p_he']:.1f} kg/cm² "
                     f"({out['design_pressure_bar']:.0f} bar design).")
    elif out["branch"] == "rotary":
        m = out["motor"]
        saved = save_hyd_motors(project, [m])
        merge_power_prefill(project, manual_pressure_bar=out["design_pressure_bar"],
                            clear_required_flow=True)
        lines.append(f"Hydraulic motor: {m['displacement']} cc/rev @ "
                     f"{m['speed']:.0f} rpm → flow ≈ "
                     f"{saved[0]['flow_lpm']:.2f} LPM at "
                     f"{out['design_pressure_bar']:.0f} bar design.")
    elif out["branch"] == "direct":
        merge_power_prefill(project, manual_pressure_bar=out["design_pressure_bar"],
                            required_flow_lpm=out["required_flow_lpm"])
        lines.append(f"Required: {out['required_flow_lpm']:.1f} LPM at "
                     f"{out['design_pressure_bar']:.0f} bar.")

    lines.append("Taking you to pump & motor selection…")
    final_msg = "\n".join(lines)

    cs.status = "completed"
    cs.branch = out["branch"]
    cs.completed_at = datetime.now()
    _chat_log(cs.id, "app", "final", final_msg)
    return {"ok": True, "done": True, "message": final_msg,
            "redirect": url_for("power_calc", pid=project.id),
            "captured": chat_flow.captured_fields(ctx)}


@app.route("/api/chat/<int:pid>/answer", methods=["POST"])
def api_chat_answer(pid):
    project = Project.query.get_or_404(pid)
    cs = _active_chat(project)
    if not cs:
        return jsonify({"ok": False, "error": "No active chat session — reload the page."}), 400

    tree = chat_flow.load_tree()
    if cs.current_node not in tree:
        return jsonify({"ok": False,
                        "error": "The question tree changed — reload the page to restart."}), 400

    data = request.get_json(force=True) or {}
    raw = (data.get("text") or "").strip()
    skipped = bool(data.get("skip"))
    ctx = dict(cs.context or {})
    node_key = cs.current_node

    _chat_log(cs.id, "se", node_key, "[skipped]" if skipped else raw)

    try:
        updates, nxt = chat_flow.handle_answer(tree, node_key, raw, ctx, skipped=skipped)
        if nxt != "FINALIZE" and nxt not in tree:
            raise chat_flow.ParseError(
                f'This answer points to a missing question ("{nxt}") — '
                "fix the tree at /chat-tree.")
    except chat_flow.ParseError as e:
        msg = str(e)
        _chat_log(cs.id, "app", node_key, msg)
        db.session.commit()
        return jsonify({"ok": False, "error": msg,
                        "current": chat_flow.node_payload(tree, node_key, ctx),
                        "captured": chat_flow.captured_fields(ctx)})

    ctx.update(updates)
    cs.context = ctx
    hist = list(cs.node_history or [])
    hist.append(node_key)
    cs.node_history = hist

    if nxt == "FINALIZE":
        result = _finalize_chat(project, cs, ctx)
        db.session.commit()
        return jsonify(result)

    cs.current_node = nxt
    payload = chat_flow.node_payload(tree, nxt, ctx)
    _chat_log(cs.id, "app", nxt, payload["question"])
    db.session.commit()
    return jsonify({"ok": True, "current": payload,
                    "captured": chat_flow.captured_fields(ctx)})


@app.route("/api/chat/<int:pid>/back", methods=["POST"])
def api_chat_back(pid):
    project = Project.query.get_or_404(pid)
    cs = _active_chat(project)
    if not cs:
        return jsonify({"ok": False, "error": "No active chat session."}), 400
    hist = list(cs.node_history or [])
    if not hist:
        return jsonify({"ok": False, "error": "Already at the first question."})
    tree = chat_flow.load_tree()
    prev = hist.pop()
    if prev not in tree:
        return jsonify({"ok": False,
                        "error": "The question tree changed — reload the page to restart."})
    cs.node_history = hist
    cs.current_node = prev
    payload = chat_flow.node_payload(tree, prev, cs.context or {})
    _chat_log(cs.id, "se", prev, "[back]")
    _chat_log(cs.id, "app", prev, payload["question"])
    db.session.commit()
    return jsonify({"ok": True, "current": payload,
                    "captured": chat_flow.captured_fields(cs.context or {})})


@app.route("/api/chat/<int:pid>/restart", methods=["POST"])
def api_chat_restart(pid):
    project = Project.query.get_or_404(pid)
    cs = _active_chat(project)
    if cs:
        cs.status = "abandoned"
        db.session.commit()
    return jsonify({"ok": True, "reload": True})


# ────────────────────────────────────────────────────────────────────────────
# Routes: Chat Question Tree editor
# ────────────────────────────────────────────────────────────────────────────

def _walk_chat_tree(tree):
    """Flatten the tree into display lines (depth-first from the start node)."""
    lines = []
    visited = set()

    def visit(key, depth, via):
        if key == "FINALIZE":
            lines.append({"type": "finalize", "depth": depth, "via": via})
            return
        row = tree.get(key)
        if row is None:
            lines.append({"type": "missing", "key": key, "depth": depth, "via": via})
            return
        if key in visited:
            lines.append({"type": "ref", "key": key, "depth": depth, "via": via})
            return
        visited.add(key)
        lines.append({"type": "node", "row": row, "depth": depth, "via": via})
        if row.choices:
            for c in row.choices:
                visit(c.get("next") or row.next_node or "?", depth + 1,
                      c.get("label", c.get("id", "?")))
            if row.skippable and row.next_node:
                visit(row.next_node, depth + 1, "(skip)")
        elif row.next_node:
            visit(row.next_node, depth + 1, None)

    visit(chat_flow.START_NODE, 0, None)
    unreachable = [r for k, r in tree.items() if k not in visited]
    return lines, unreachable


def _parse_set_str(s):
    """'branch=cylinder, angle_deg=90' -> {'branch': 'cylinder', 'angle_deg': 90}"""
    out = {}
    for part in (s or "").split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            raise ValueError(f'"{part}" must be key=value (e.g. branch=cylinder)')
        k, v = part.split("=", 1)
        k, v = k.strip(), v.strip()
        try:
            f = float(v)
            v = int(f) if f.is_integer() else f
        except ValueError:
            pass
        out[k] = v
    return out


def _set_to_str(d):
    return ", ".join(f"{k}={v}" for k, v in (d or {}).items())


def _choices_from_form(form):
    ids = form.getlist("choice_id[]")
    labels = form.getlist("choice_label[]")
    keywords = form.getlist("choice_keywords[]")
    sets = form.getlist("choice_set[]")
    nexts = form.getlist("choice_next[]")
    choices = []
    for i, label in enumerate(labels):
        label = (label or "").strip()
        if not label:
            continue
        cid = (ids[i] if i < len(ids) else "").strip().lower()
        if not cid:
            cid = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:30]
        kw = [w.strip() for w in (keywords[i] if i < len(keywords) else "").split(",")
              if w.strip()]
        choices.append({
            "id": cid,
            "label": label,
            "keywords": kw,
            "set": _parse_set_str(sets[i] if i < len(sets) else ""),
            "next": (nexts[i] if i < len(nexts) else "").strip() or None,
        })
    return choices


@app.route("/chat-tree")
def chat_tree():
    tree = chat_flow.load_tree()
    lines, unreachable = _walk_chat_tree(tree)
    return render_template("chat_tree.html", lines=lines, unreachable=unreachable)


@app.route("/chat-tree/new", methods=["GET", "POST"])
@app.route("/chat-tree/<key>/edit", methods=["GET", "POST"])
def chat_tree_edit(key=None):
    node = ChatNode.query.filter_by(node_key=key).first_or_404() if key else None
    tree = chat_flow.load_tree()
    all_keys = sorted(tree.keys())

    if request.method == "POST":
        errors = []
        try:
            choices = _choices_from_form(request.form)
        except ValueError as e:
            errors.append(str(e))
            choices = []

        form_key = (node.node_key if node
                    else re.sub(r"[^a-z0-9_]+", "_",
                                request.form.get("node_key", "").strip().lower()).strip("_"))
        fields = dict(
            node_key=form_key,
            question=request.form.get("question", "").strip(),
            input_type=request.form.get("input_type", "number"),
            parse_type=request.form.get("parse_type", "text"),
            placeholder=request.form.get("placeholder", "").strip(),
            save_key=request.form.get("save_key", "").strip() or None,
            allow_text=request.form.get("allow_text") == "on",
            skippable=request.form.get("skippable") == "on",
            choices=choices,
            next_node=request.form.get("next_node", "").strip() or None,
        )

        if not fields["node_key"]:
            errors.append("Question key is required (letters, numbers, underscores).")
        if not node and fields["node_key"] in tree:
            errors.append(f'Key "{fields["node_key"]}" already exists.')
        if not fields["question"] and not (node and node.is_system):
            errors.append("Question text is required.")
        if fields["input_type"] == "choice" and not choices:
            errors.append("A choice question needs at least one choice.")

        # Every path out of this node must lead somewhere real
        valid_targets = set(all_keys) | {"FINALIZE"} | {fields["node_key"]}
        targets = [c["next"] for c in choices if c.get("next")]
        if fields["next_node"]:
            targets.append(fields["next_node"])
        for t in targets:
            if t not in valid_targets:
                errors.append(f'Next question "{t}" does not exist.')
        if fields["input_type"] != "choice" and not fields["next_node"]:
            errors.append("A non-choice question needs a Next question.")
        if fields["skippable"] and not fields["next_node"]:
            errors.append("A skippable question needs a Next question (the Skip target).")
        for c in choices:
            if not c.get("next") and not fields["next_node"]:
                errors.append(f'Choice "{c["label"]}" has no next question.')

        if errors:
            for e in errors:
                flash(e, "danger")
            draft = dict(fields)
            draft["is_system"] = node.is_system if node else False
            draft["choice_rows"] = [
                {"id": c["id"], "label": c["label"],
                 "keywords": ", ".join(c["keywords"]),
                 "set": _set_to_str(c["set"]), "next": c["next"] or ""}
                for c in choices]
            return render_template("chat_tree_edit.html", node=draft, is_new=not node,
                                   all_keys=all_keys,
                                   parser_labels=chat_flow.PARSER_LABELS,
                                   known_keys=chat_flow.KNOWN_FIELD_KEYS)

        if node:
            for k, v in fields.items():
                if k == "node_key":
                    continue
                setattr(node, k, v)
        else:
            max_order = db.session.query(db.func.max(ChatNode.sort_order)).scalar() or 0
            node = ChatNode(is_system=False, sort_order=max_order + 10, **fields)
            db.session.add(node)
        db.session.commit()
        flash(f'Question "{fields["node_key"]}" saved.', "success")
        return redirect(url_for("chat_tree"))

    if node:
        draft = dict(
            node_key=node.node_key, question=node.question,
            input_type=node.input_type, parse_type=node.parse_type,
            placeholder=node.placeholder, save_key=node.save_key,
            allow_text=node.allow_text, skippable=node.skippable,
            next_node=node.next_node, is_system=node.is_system,
            choice_rows=[
                {"id": c.get("id", ""), "label": c.get("label", ""),
                 "keywords": ", ".join(c.get("keywords") or []),
                 "set": _set_to_str(c.get("set")), "next": c.get("next") or ""}
                for c in (node.choices or [])])
    else:
        draft = dict(node_key="", question="", input_type="number",
                     parse_type="number", placeholder="", save_key="",
                     allow_text=True, skippable=False, next_node="",
                     is_system=False, choice_rows=[])
    return render_template("chat_tree_edit.html", node=draft, is_new=not node,
                           all_keys=all_keys,
                           parser_labels=chat_flow.PARSER_LABELS,
                           known_keys=chat_flow.KNOWN_FIELD_KEYS)


@app.route("/chat-tree/<key>/delete", methods=["POST"])
def chat_tree_delete(key):
    node = ChatNode.query.filter_by(node_key=key).first_or_404()
    if node.is_system:
        flash("This is a system question and can't be deleted.", "danger")
        return redirect(url_for("chat_tree"))
    referrers = []
    for other in ChatNode.query.all():
        if other.node_key == key:
            continue
        if other.next_node == key or any(
                c.get("next") == key for c in (other.choices or [])):
            referrers.append(other.node_key)
    if referrers:
        flash(f'Can\'t delete "{key}" — still referenced by: '
              f'{", ".join(referrers)}. Re-point those first.', "danger")
        return redirect(url_for("chat_tree"))
    db.session.delete(node)
    db.session.commit()
    flash(f'Question "{key}" deleted.', "success")
    return redirect(url_for("chat_tree"))


@app.route("/chat-tree/reset", methods=["POST"])
def chat_tree_reset():
    ChatNode.query.delete()
    for i, n in enumerate(chat_flow.SEED_NODES):
        db.session.add(ChatNode(sort_order=i * 10, **n))
    db.session.commit()
    flash("Question tree restored to defaults.", "success")
    return redirect(url_for("chat_tree"))


# ────────────────────────────────────────────────────────────────────────────
# Routes: Cylinder Configuration
# ────────────────────────────────────────────────────────────────────────────

CYL_NAMES = ["CYL A", "CYL B", "CYL C", "CYL D"]

@app.route("/project/<int:pid>/cylinders", methods=["GET", "POST"])
def cylinders(pid):
    project = Project.query.get_or_404(pid)

    if request.method == "POST":
        cyls = []
        for i, name in enumerate(CYL_NAMES):
            bore = request.form.get(f"bore_{i}", "")
            if not bore:
                continue
            cyls.append({
                "name": name,
                # The page takes mm; cylinder data is stored in cm.
                "bore_dia": float(bore or 0) / 10,
                "rod_dia": float(request.form.get(f"rod_{i}", 0) or 0) / 10,
                "stroke": float(request.form.get(f"stroke_{i}", 0) or 0) / 10,
                "qty": int(request.form.get(f"qty_{i}", 1) or 1),
                "time_fwd": float(request.form.get(f"time_fwd_{i}", 0) or 0),
                "time_rev": float(request.form.get(f"time_rev_{i}", 0) or 0),
                "load_kg": float(request.form.get(f"load_{i}", 0) or 0),
                "angle_deg": float(request.form.get(f"angle_{i}", 90) or 90),
                "step": max(int(float(request.form.get(f"step_{i}", i + 1) or i + 1)), 1),
            })
        save_cylinder_data(project, cyls)
        if is_autosave():
            return autosaved()
        return redirect(url_for("hyd_motors", pid=pid))

    saved = [calculate_cylinder(c) for c in (project.cylinder_data or [])]
    # Put each saved cylinder back on its own row (CYL C stays on row C even
    # when row B is empty); unnamed legacy rows fill the remaining slots.
    rows = [None] * len(CYL_NAMES)
    leftovers = []
    for c in saved:
        n = c.get("name")
        if n in CYL_NAMES and rows[CYL_NAMES.index(n)] is None:
            rows[CYL_NAMES.index(n)] = c
        else:
            leftovers.append(c)
    for i in range(len(rows)):
        if rows[i] is None:
            rows[i] = leftovers.pop(0) if leftovers else {}
    steps = calculate_power_summary(saved, [], 0.75)["cyl_steps"] if saved else []
    return render_template("cylinders.html", project=project,
                           cylinders=rows, cyl_names=CYL_NAMES, steps=steps)


# ────────────────────────────────────────────────────────────────────────────
# Routes: Hydraulic Motor Calculation
# ────────────────────────────────────────────────────────────────────────────

@app.route("/project/<int:pid>/hyd-motors", methods=["GET", "POST"])
def hyd_motors(pid):
    project = Project.query.get_or_404(pid)

    if request.method == "POST":
        motors = [{"name": request.form.get(f"motor_name_{i}", ""),
                   "displacement": request.form.get(f"displacement_{i}", ""),
                   "speed": request.form.get(f"speed_{i}", 0)}
                  for i in range(4)]
        save_hyd_motors(project, motors)
        if is_autosave():
            return autosaved()
        return redirect(url_for("power_calc", pid=pid))

    motors_data = project.motor_data or []
    while len(motors_data) < 4:
        motors_data.append({})
    return render_template("hyd_motors.html", project=project, motors=motors_data)


# ────────────────────────────────────────────────────────────────────────────
# Routes: Power Calculation (Pump + Electric Motor Selection)
# ────────────────────────────────────────────────────────────────────────────

@app.route("/project/<int:pid>/power", methods=["GET", "POST"])
def power_calc(pid):
    project = Project.query.get_or_404(pid)

    is_cpp = project.order_type == "cpp"
    if request.method == "POST":
        pack_type = "compact" if is_cpp else request.form.get("pack_type")
        if is_autosave():   # save what's there; the checks run on Next
            flow = calc_pump_flow(float(request.form.get("pump_displacement") or 0),
                                  float(request.form.get("pump_speed") or 1440))
            if pack_type in PACK_TYPES and not (pack_type == "compact" and flow > COMPACT_MAX_FLOW_LPM):
                project.pack_type = pack_type
            save_power_data(project, request.form)
            return autosaved()
        if pack_type not in PACK_TYPES:
            flash("Select the power pack type (Compact or Standard) before continuing.", "danger")
            return redirect(url_for("power_calc", pid=pid))
        flow = calc_pump_flow(float(request.form.get("pump_displacement") or 0),
                              float(request.form.get("pump_speed") or 1440))
        if pack_type == "compact" and flow > COMPACT_MAX_FLOW_LPM:
            flash(f"Compact power packs can't exceed {COMPACT_MAX_FLOW_LPM:g} lpm — this pump gives "
                  f"{flow:.1f} lpm. " + ("Choose a smaller pump." if is_cpp
                                         else "Choose Standard, or a smaller pump."), "danger")
            return redirect(url_for("power_calc", pid=pid))
        project.pack_type = pack_type
        save_power_data(project, request.form)
        return redirect(url_for("cpp_pricing" if is_cpp else "summary", pid=pid))

    motors_data = project.motor_data or []
    power = project.power_data or {}

    # Cylinder-derived suggestions for the page
    cyls = [calculate_cylinder(c) for c in (project.cylinder_data or [])]
    cyl_summary = calculate_power_summary(cyls, motors_data, 0.75) if cyls else {}

    return render_template("power_calc.html", project=project,
                           power=power, cyl_summary=cyl_summary, is_cpp=is_cpp,
                           compact_max=COMPACT_MAX_FLOW_LPM)


# ────────────────────────────────────────────────────────────────────────────
# API: Gear Pump List
# ────────────────────────────────────────────────────────────────────────────

def _live_or_cached(name_like):
    """Products whose name contains name_like: live from Odoo (with free qty), else the local copy."""
    client = get_odoo_client()
    if client:
        try:
            rows = client.models.execute_kw(
                client.db, client.uid, client.password, "product.product", "search_read",
                [[["name", "ilike", name_like]]],
                {"fields": ["id", "name", "default_code", "standard_price", "free_qty"],
                 "order": "name asc"})
            out = [{"odoo_id": r["id"], "code": r.get("default_code") or "", "name": r["name"],
                    "price": float(r.get("standard_price") or 0),
                    "qty": float(r.get("free_qty") or 0)} for r in rows]
            return sorted(out, key=lambda x: (-x["qty"], x["name"]))
        except Exception:
            pass
    rows = (OdooProductCache.query.filter(OdooProductCache.name.ilike(f"%{name_like}%"))
            .order_by(OdooProductCache.qty_available.desc(), OdooProductCache.name).all())
    return [{"odoo_id": r.odoo_id, "code": r.default_code or "", "name": r.name,
             "price": r.standard_price, "qty": r.qty_available} for r in rows]


@app.route("/api/gear-pumps")
def api_gear_pumps():
    """Gear pumps (live from Odoo, free qty) with displacement read from the name."""
    import re
    pattern = re.compile(r'(\d+\.?\d*)\s*cc\s*/?\s*rev', re.IGNORECASE)
    results = []
    for p in _live_or_cached("gear pump"):
        m = pattern.search(p["name"])
        if m:
            results.append({**p, "displacement": float(m.group(1))})

    # Fallback: standard sizes if no Odoo gear pumps found
    if not results:
        for s in STANDARD_GEAR_PUMP_SIZES:
            results.append({"odoo_id": None, "code": "", "name": f"Gear Pump - {s} cc/rev",
                            "displacement": s, "price": 0, "qty": 0})
    return jsonify(results)


@app.route("/api/electric-motors")
def api_electric_motors():
    """AC motors (live from Odoo, free qty); ?all=1 adds DC motors (compact packs)."""
    rows = _live_or_cached("ac motor")
    if request.args.get("all"):
        rows = sorted(rows + _live_or_cached("dc motor"), key=lambda x: (-x["qty"], x["name"]))
    return jsonify(rows)


# ────────────────────────────────────────────────────────────────────────────
# Routes: Summary
# ────────────────────────────────────────────────────────────────────────────

@app.route("/project/<int:pid>/summary")
def summary(pid):
    project = Project.query.get_or_404(pid)
    cylinders_data = [calculate_cylinder(c) for c in (project.cylinder_data or [])]
    motors_data = project.motor_data or []
    power = project.power_data or {}
    return render_template("summary.html", project=project,
                           cylinders=cylinders_data, motors=motors_data, power=power)


# ────────────────────────────────────────────────────────────────────────────
# Routes: Odoo Settings
# ────────────────────────────────────────────────────────────────────────────

@app.route("/odoo-settings", methods=["GET", "POST"])
def odoo_settings():
    cfg = OdooSettings.query.first()
    error = None
    success = None

    if request.method == "POST":
        action = request.form.get("action", "save")
        url = request.form.get("url", "").strip()
        database = request.form.get("database", "").strip()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()
        if not password and cfg:
            password = cfg.password      # left blank → keep the saved password

        client = OdooClient(url, database, username, password)
        ok, info = client.test_connection()
        if not ok:
            error = f"Connection failed: {info}"
        else:
            if cfg:
                cfg.url = url
                cfg.database = database
                cfg.username = username
                cfg.password = password
                cfg.is_active = True
            else:
                cfg = OdooSettings(url=url, database=database,
                                   username=username, password=password)
                db.session.add(cfg)
            db.session.commit()

            if action == "sync":
                try:
                    sync_odoo_cache(client)
                    count = OdooProductCache.query.count()
                    success = f"Connected and synced {count} products from Odoo."
                except Exception as e:
                    db.session.rollback()
                    error = f"Sync failed: {e}"
            else:
                success = f"Connected to Odoo {info.get('server_version', '')} successfully."

    try:
        cache_count = OdooProductCache.query.count()
    except Exception:
        db.session.rollback()
        cache_count = 0
    last_sync = cfg.last_sync if cfg else None
    return render_template("odoo_settings.html", cfg=cfg, error=error,
                           success=success, cache_count=cache_count, last_sync=last_sync)


# ────────────────────────────────────────────────────────────────────────────
# Routes: BOM Dependency Rules
# ────────────────────────────────────────────────────────────────────────────

def _float_or_none(v):
    try:
        return float(v) if str(v).strip() != "" else None
    except ValueError:
        return None


@app.route("/bom-rules", methods=["GET", "POST"])
@app.route("/bom-rules/<int:rid>/edit", methods=["GET", "POST"])
def bom_rules(rid=None):
    rule = BomDependencyRule.query.get(rid) if rid else None

    if request.method == "POST":
        trigger_type = request.form.get("trigger_type", "product")
        requires_pair = request.form.get("requires_pair") == "on"
        pair_type = request.form.get("pair_type") if requires_pair else None

        dep_odoo_ids = request.form.getlist("dependent_odoo_id[]")
        dep_codes = request.form.getlist("dependent_code[]")
        dep_names = request.form.getlist("dependent_name[]")
        dep_prices = request.form.getlist("dependent_price[]")
        dep_qtys = request.form.getlist("dependent_qty[]")
        dep_notes = request.form.getlist("dependent_note[]")
        dependents = []
        for i, name in enumerate(dep_names):
            name = (name or "").strip()
            if not name:
                continue
            oid = dep_odoo_ids[i] if i < len(dep_odoo_ids) else ""
            dependents.append({
                "odoo_id": int(oid) if oid else None,
                "code": (dep_codes[i] if i < len(dep_codes) else "").strip(),
                "name": name,
                "price": float(dep_prices[i] or 0) if i < len(dep_prices) and dep_prices[i] else 0,
                "qty": float(dep_qtys[i] or 1) if i < len(dep_qtys) and dep_qtys[i] else 1,
                "note": (dep_notes[i] if i < len(dep_notes) else "").strip(),
            })

        fields = dict(
            name=request.form.get("name", "").strip(),
            trigger_type=trigger_type,
            trigger_odoo_id=int(request.form.get("trigger_odoo_id"))
                if trigger_type == "product" and request.form.get("trigger_odoo_id") else None,
            trigger_display=request.form.get("trigger_display", "").strip(),
            trigger_keyword=request.form.get("trigger_keyword", "").strip() if trigger_type == "category" else None,
            trigger_exclude=(request.form.get("trigger_exclude", "").strip() or None) if trigger_type != "flow" else None,
            flow_min=_float_or_none(request.form.get("flow_min")) if trigger_type == "flow" else None,
            flow_max=_float_or_none(request.form.get("flow_max")) if trigger_type == "flow" else None,
            requires_pair=requires_pair,
            pair_type=pair_type,
            pair_odoo_id=int(request.form.get("pair_odoo_id"))
                if pair_type == "product" and request.form.get("pair_odoo_id") else None,
            pair_display=request.form.get("pair_display", "").strip() if requires_pair else None,
            pair_keyword=request.form.get("pair_keyword", "").strip() if pair_type == "category" else None,
            dependents=dependents,
            pack_type=request.form.get("pack_type") if request.form.get("pack_type") in ("compact", "standard") else "all",
        )
        if rule:
            for k, v in fields.items():
                setattr(rule, k, v)
        else:
            rule = BomDependencyRule(is_active=True, **fields)
            db.session.add(rule)
        db.session.commit()
        flash("BOM rule saved.", "success")
        return redirect(url_for("bom_rules"))

    order = {"compact": 0, "standard": 1, "all": 2}
    rules = sorted(BomDependencyRule.query.order_by(BomDependencyRule.name).all(),
                   key=lambda r: order.get(r.pack_type or "all", 2))
    return render_template("bom_rules.html", rules=rules, rule=rule, flow_text=flow_range_text)


@app.route("/bom-rules/<int:rid>/delete", methods=["POST"])
def delete_bom_rule(rid):
    rule = BomDependencyRule.query.get_or_404(rid)
    db.session.delete(rule)
    db.session.commit()
    flash("Rule deleted.", "success")
    return redirect(url_for("bom_rules"))


@app.route("/bom-rules/<int:rid>/toggle", methods=["POST"])
def toggle_bom_rule(rid):
    rule = BomDependencyRule.query.get_or_404(rid)
    rule.is_active = not rule.is_active
    db.session.commit()
    return redirect(url_for("bom_rules"))


@app.route("/project/<int:pid>/pack-type", methods=["POST"])
def set_pack_type(pid):
    project = Project.query.get_or_404(pid)
    pt = (request.get_json(silent=True) or request.form).get("pack_type")
    project.pack_type = pt if pt in PACK_TYPES else None
    db.session.commit()
    return jsonify({"ok": True, "pack_type": project.pack_type})


# ────────────────────────────────────────────────────────────────────────────
# Routes: Component / BOM Selection
# ────────────────────────────────────────────────────────────────────────────

@app.route("/project/<int:pid>/components", methods=["GET", "POST"])
def components(pid):
    project = Project.query.get_or_404(pid)
    odoo_cfg = OdooSettings.query.filter_by(is_active=True).first()
    cache_count = OdooProductCache.query.count()

    if request.method == "POST":
        # Build BOM from submitted rows
        bom = []
        codes = request.form.getlist("item_code[]")
        names = request.form.getlist("item_name[]")
        odoo_ids = request.form.getlist("odoo_id[]")
        qtys = request.form.getlist("item_qty[]")
        prices = request.form.getlist("item_price[]")
        auto_rules = request.form.getlist("auto_rule[]")
        auto_notes = request.form.getlist("auto_note[]")
        auto_keys = request.form.getlist("auto_key[]")
        auto_locked = request.form.getlist("auto_locked[]")
        is_keys = request.form.getlist("is_key[]")  # checkbox values
        key_set = set(is_keys)
        key_manual = request.form.getlist("key_manual[]")

        def _at(lst, i, default=""):
            return lst[i] if i < len(lst) else default

        for i, code in enumerate(codes):
            if not names[i]:
                continue
            qty = float(qtys[i] or 1)
            price = float(prices[i] or 0)
            auto_rule = _at(auto_rules, i)
            line = {
                "line": i + 1,
                "code": code,
                "name": names[i],
                "odoo_id": int(_at(odoo_ids, i)) if _at(odoo_ids, i) else None,
                "qty": qty,
                "unit_price": price,
                "total": round(qty * price, 2),
                "is_key": str(i) in key_set,
                "key_manual": _at(key_manual, i) == "1",
                "auto_rule_id": int(auto_rule) if auto_rule else None,
                "auto_note": _at(auto_notes, i),
            }
            if _at(auto_keys, i):
                line["auto_key"] = _at(auto_keys, i)
                line["auto_locked"] = _at(auto_locked, i) == "1"
            bom.append(line)

        if project.auto_bom:   # safety net: make sure every required dependent is in
            bom = auto_bom.reconcile(bom, project.pack_type, project.auto_excluded, get_odoo_client(),
                                     power=project.power_data)
        project.bom_items = bom
        db.session.commit()
        if is_autosave():
            return autosaved(lines=len(bom))
        return redirect(url_for("costing", pid=pid))

    bom_items = list(project.bom_items or [])
    power = project.power_data or {}

    def _already_in_bom(odoo_id, name):
        for b in bom_items:
            if odoo_id and b.get("odoo_id") and str(b["odoo_id"]) == str(odoo_id):
                return True
            if not odoo_id and name and b.get("name", "").strip().lower() == name.strip().lower():
                return True
        return False

    # Auto-inject electric motor at position 0
    m_id = power.get("motor_odoo_id", "")
    m_name = power.get("motor_name", "")
    if m_name and not _already_in_bom(m_id, m_name):
        bom_items.insert(0, {
            "line": 0, "code": power.get("motor_code", ""),
            "name": m_name,
            "odoo_id": int(m_id) if m_id else None,
            "qty": 1,
            "unit_price": power.get("motor_price", 0),
            "total": power.get("motor_price", 0),
            "is_key": True, "auto_rule_id": None, "auto_note": "",
        })

    # Auto-inject gear pump at position 0 (before motor)
    p_id = power.get("pump_odoo_id", "")
    p_name = power.get("pump_name", "")
    if p_name and not _already_in_bom(p_id, p_name):
        bom_items.insert(0, {
            "line": 0, "code": power.get("pump_code", ""),
            "name": p_name,
            "odoo_id": int(p_id) if p_id else None,
            "qty": 1,
            "unit_price": power.get("pump_price", 0),
            "total": power.get("pump_price", 0),
            "is_key": True, "auto_rule_id": None, "auto_note": "",
        })

    notices = []
    if project.auto_bom:
        try:
            bom_items = auto_bom.reconcile(bom_items, project.pack_type, project.auto_excluded,
                                           get_odoo_client(), power=project.power_data, notices=notices)
        except Exception as e:
            flash(f"Couldn't apply auto-add rules: {e}", "warning")

    tech = build_offer(project.pack_type, project.power_data, bom_items, project.cost_data)["tech"]
    return render_template("components.html", project=project, tech=tech,
                           bom_items=bom_items, odoo_cfg=odoo_cfg,
                           cache_count=cache_count,
                           excluded_count=len(project.auto_excluded or []),
                           auto_notices=notices)


@app.route("/api/project/<int:pid>/auto-bom", methods=["POST"])
def api_auto_bom(pid):
    """Live reconcile while editing. Body: {items: [main + auto rows], excluded_add: [keys],
    restore: bool}. Persists the deleted-auto list; returns the auto lines to show."""
    project = Project.query.get_or_404(pid)
    data = request.get_json(force=True) or {}
    excluded = set(project.auto_excluded or [])
    if data.get("restore"):
        excluded = set()
    excluded |= set(data.get("excluded_add") or [])
    project.auto_excluded = sorted(excluded)
    db.session.commit()
    try:
        notices = []
        bom = auto_bom.reconcile(data.get("items") or [], project.pack_type,
                                 excluded, get_odoo_client(), power=project.power_data, notices=notices)
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    return jsonify({"auto_lines": [b for b in bom if b.get("auto_key")], "notices": notices,
                    "excluded_count": len(excluded), "pack_type": project.pack_type})


@app.route("/project/<int:pid>/bom-revision", methods=["POST"])
def bom_revision(pid):
    project = Project.query.get_or_404(pid)
    upgrading = not project.auto_bom
    auto_bom.snapshot_revision(
        project, "Before auto-add rules" if upgrading else request.form.get("note", ""))
    if upgrading:
        # lines added by the old one-by-one suggestions are regenerated by the rules
        project.bom_items = [b for b in (project.bom_items or []) if not b.get("auto_rule_id")]
        project.auto_bom = True
        project.auto_excluded = []
    project.bom_items = auto_bom.reconcile(project.bom_items or [], project.pack_type,
                                           project.auto_excluded, get_odoo_client(), power=project.power_data)
    db.session.commit()
    flash(f"BOM Rev {project.bom_revision} created"
          + (" with automatic accessories." if upgrading else "."), "success")
    return redirect(url_for("components", pid=pid))


# ────────────────────────────────────────────────────────────────────────────
# API: Product Search (AJAX)
# ────────────────────────────────────────────────────────────────────────────

@app.route("/api/customers/search")
def api_search_customers():
    query = request.args.get("q", "")
    limit = int(request.args.get("limit", 20))

    client = get_odoo_client()
    if not client:
        return jsonify({"error": "Odoo not configured"}), 400
    try:
        customers = client.search_customers(query, limit=limit)
        return jsonify(customers)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


_TAG_CACHE = {"at": 0, "tags": {}}


def odoo_tag_names(client):
    """{tag_id: name} for all Odoo product tags, cached for 2 minutes."""
    import time
    if time.time() - _TAG_CACHE["at"] > 120 or not _TAG_CACHE["tags"]:
        rows = client.models.execute_kw(client.db, client.uid, client.password,
                                        "product.tag", "search_read", [[]],
                                        {"fields": ["id", "name"]})
        _TAG_CACHE.update(at=time.time(), tags={r["id"]: r["name"] for r in rows})
    return _TAG_CACHE["tags"]


_LIVE_FIELDS = ["id", "name", "default_code", "standard_price", "qty_available", "free_qty",
                "categ_id", "uom_id", "product_tag_ids", "additional_product_tag_ids"]


def _live_product_json(r, tag_names):
    tids = list(dict.fromkeys((r.get("product_tag_ids") or []) + (r.get("additional_product_tag_ids") or [])))
    return {"odoo_id": r["id"], "code": r.get("default_code") or "", "name": r.get("name") or "",
            "price": float(r.get("standard_price") or 0),
            "qty_available": float(r.get("qty_available") or 0),
            "free_qty": float(r.get("free_qty") or 0),
            "categ": (r.get("categ_id") or [None, ""])[1],
            "uom": (r.get("uom_id") or [None, "Unit(s)"])[1],
            "tags": [tag_names.get(t, "") for t in tids if tag_names.get(t)]}


@app.route("/api/stock")
def api_stock():
    """Live free stock (on hand minus reserved) from Odoo for ?ids=1,2,3 → {odoo_id: free_qty}."""
    ids = sorted({int(x) for x in request.args.get("ids", "").split(",") if x.strip().isdigit()})[:300]
    client = get_odoo_client()
    if not ids or client is None:
        return jsonify(stock={})
    try:
        rows = client.models.execute_kw(client.db, client.uid, client.password, "product.product",
                                        "search_read", [[["id", "in", ids]]],
                                        {"fields": ["id", "free_qty"]})
    except Exception as e:
        return jsonify(stock={}, error=str(e)), 502
    return jsonify(stock={str(r["id"]): float(r.get("free_qty") or 0) for r in rows})


@app.route("/api/product-tags")
def api_product_tags():
    """Odoo product tags matching ?q=, with how many products carry each."""
    q = request.args.get("q", "").strip()
    client = get_odoo_client()
    if not client:
        return jsonify({"error": "Odoo not configured"}), 400
    try:
        ex = lambda *a, **k: client.models.execute_kw(client.db, client.uid, client.password, *a, **k)
        tags = ex("product.tag", "search_read", [[["name", "ilike", q]] if q else []],
                  {"fields": ["id", "name"], "order": "name asc", "limit": 30})
        out = []
        for t in tags:
            n = ex("product.product", "search_count",
                   [["|", ["product_tag_ids", "in", [t["id"]]], ["additional_product_tag_ids", "in", [t["id"]]]]])
            out.append({"id": t["id"], "name": t["name"], "count": n})
        return jsonify(out)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/products/search")
def api_search_products():
    """Product search for the BOM. ?q= name/code text, ?tag=<odoo tag id> limits to that tag.
    Prices and tags are read live from Odoo; the local cache only speeds up the text match."""
    query = request.args.get("q", "").strip()
    tag = request.args.get("tag", type=int)
    limit = int(request.args.get("limit", 30))
    client = get_odoo_client()

    if tag:   # tag filter: always live, so newly tagged items show up at once
        if not client:
            return jsonify({"error": "Odoo not configured"}), 400
        try:
            domain = ["|", ["product_tag_ids", "in", [tag]], ["additional_product_tag_ids", "in", [tag]]]
            if query:
                domain = ["&"] + domain + ["|", ["name", "ilike", query], ["default_code", "ilike", query]]
            rows = client.models.execute_kw(client.db, client.uid, client.password,
                                            "product.product", "search_read", [domain],
                                            {"fields": _LIVE_FIELDS, "limit": 100, "order": "name asc"})
            names = odoo_tag_names(client)
            return jsonify([_live_product_json(r, names) for r in rows])
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # Live Odoo search first, so products created after the last Odoo Sync are found too.
    if client:
        try:
            rows = client.models.execute_kw(
                client.db, client.uid, client.password, "product.product", "search_read",
                [["|", ["name", "ilike", query], ["default_code", "ilike", query]]],
                {"fields": _LIVE_FIELDS, "limit": limit, "order": "name asc"})
            names = odoo_tag_names(client)
            return jsonify([_live_product_json(r, names) for r in rows])
        except Exception:
            pass   # Odoo unreachable — fall back to the local copy below

    if OdooProductCache.query.count() > 0:
        like = f"%{query}%"
        rows = OdooProductCache.query.filter(
            db.or_(
                OdooProductCache.name.ilike(like),
                OdooProductCache.default_code.ilike(like),
            )
        ).limit(limit).all()
        out = [{
            "odoo_id": r.odoo_id,
            "code": r.default_code,
            "name": r.name,
            "price": r.standard_price,
            "qty_available": r.qty_available,
            "free_qty": None,   # not in the local copy; filled live below
            "categ": r.categ_name,
            "uom": r.uom_name,
            "tags": [],
        } for r in rows]
        # live prices + tags for these results (cache may be days old)
        if client and out:
            try:
                live = client.models.execute_kw(
                    client.db, client.uid, client.password, "product.product", "read",
                    [[o["odoo_id"] for o in out]],
                    {"fields": ["standard_price", "free_qty", "product_tag_ids", "additional_product_tag_ids"]})
                names = odoo_tag_names(client)
                by_id = {r["id"]: r for r in live}
                for o in out:
                    r = by_id.get(o["odoo_id"])
                    if r:
                        o["price"] = float(r.get("standard_price") or 0)
                        o["free_qty"] = float(r.get("free_qty") or 0)
                        tids = list(dict.fromkeys((r.get("product_tag_ids") or [])
                                                  + (r.get("additional_product_tag_ids") or [])))
                        o["tags"] = [names[t] for t in tids if t in names]
            except Exception:
                pass   # fall back to cached prices, no tags
        return jsonify(out)

    # Live Odoo search
    if not client:
        return jsonify({"error": "Odoo not configured"}), 400
    try:
        rows = client.models.execute_kw(
            client.db, client.uid, client.password, "product.product", "search_read",
            [["|", ["name", "ilike", query], ["default_code", "ilike", query]]],
            {"fields": _LIVE_FIELDS, "limit": limit, "order": "default_code asc"})
        names = odoo_tag_names(client)
        return jsonify([_live_product_json(r, names) for r in rows])
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ────────────────────────────────────────────────────────────────────────────
# Routes: Costing
# ────────────────────────────────────────────────────────────────────────────

@app.route("/project/<int:pid>/costing", methods=["GET", "POST"])
def costing(pid):
    project = Project.query.get_or_404(pid)
    bom_items = project.bom_items or []
    bom_total = sum(i.get("total", 0) for i in bom_items)

    if request.method == "POST":
        design_pct = float(request.form.get("design_pct", 0) or 0)
        assembly_pct = float(request.form.get("assembly_pct", 0) or 0)
        testing_pct = float(request.form.get("testing_pct", 0) or 0)
        offer_notes = request.form.get("offer_notes", "")
        try:
            margin_factor = float(request.form.get("margin_factor", "") or DEFAULT_MARGIN_FACTOR)
        except ValueError:
            margin_factor = DEFAULT_MARGIN_FACTOR
        if margin_factor <= 0:
            margin_factor = DEFAULT_MARGIN_FACTOR
        margin_factor = min(max(margin_factor, 0.1), 1.0)
        delivery = (request.form.get("delivery") or "").strip() or DEFAULT_DELIVERY

        design_cost = round(bom_total * design_pct / 100, 2)
        assembly_cost = round(bom_total * assembly_pct / 100, 2)
        testing_cost = round(bom_total * testing_pct / 100, 2)
        subtotal = round(bom_total + design_cost + assembly_cost + testing_cost, 2)
        sale_price = round(subtotal / margin_factor, 2)  # e.g. ÷ 0.8

        project.cost_data = {
            "bom_total": bom_total,
            "design_pct": design_pct,
            "assembly_pct": assembly_pct,
            "testing_pct": testing_pct,
            "design_cost": design_cost,
            "assembly_cost": assembly_cost,
            "testing_cost": testing_cost,
            "subtotal": subtotal,
            "margin_factor": margin_factor,
            "sale_price": sale_price,
            "delivery": delivery,
        }
        project.offer_notes = offer_notes
        pname.save_from_form(project, request.form)
        if is_autosave():
            db.session.commit()
            return autosaved(sale_price=sale_price)
        project.status = "quoted"
        db.session.commit()
        return redirect(url_for("offer_preview", pid=pid))

    cost_data = project.cost_data or {}
    return render_template("costing.html", project=project,
                           bom_items=bom_items, bom_total=bom_total,
                           cost_data=cost_data, default_margin=DEFAULT_MARGIN_FACTOR,
                           margin_factor=cost_data.get("margin_factor") or DEFAULT_MARGIN_FACTOR,
                           pn=pname, pn_values=pname.current(project)[0],
                           pn_suggested=pname.current(project)[1],
                           default_delivery=DEFAULT_DELIVERY)


# ────────────────────────────────────────────────────────────────────────────
# Routes: Offer Preview & PDF
# ────────────────────────────────────────────────────────────────────────────

@app.route("/project/<int:pid>/offer")
def offer_preview(pid):
    project = Project.query.get_or_404(pid)
    cylinders_data = [calculate_cylinder(c) for c in (project.cylinder_data or [])]
    offer = build_offer(project.pack_type, project.power_data, project.bom_items, project.cost_data)
    return render_template("offer_preview.html", project=project,
                           cylinders=cylinders_data, offer=offer,
                           power=project.power_data or {},
                           bom_items=project.bom_items or [],
                           cost=project.cost_data or {},
                           product_name=pname.product_name(project),
                           odoo_base=_odoo_base_url(),
                           now=datetime.now().strftime("%d-%b-%Y"))


def offer_pdf(project):
    """(pdf_bytes, filename) for the project's offer — used by download and by Send to Murali."""
    cylinders_data = [calculate_cylinder(c) for c in (project.cylinder_data or [])]
    proj_dict = {
        "project_no": project.project_no,
        "customer_name": project.customer_name,
        "ref_no": project.ref_no,
        "qty": project.qty,
        "product_name": pname.product_name(project),
        "offer_notes": project.offer_notes,
    }
    pdf_bytes = generate_offer_pdf(
        proj_dict,
        cylinders_data,
        project.power_data or {},
        project.bom_items or [],
        project.cost_data or {},
        offer=build_offer(project.pack_type, project.power_data, project.bom_items, project.cost_data),
    )
    filename = f"Offer_{project.project_no or project.id}_{project.customer_name or 'Customer'}.pdf"
    return pdf_bytes, filename


@app.route("/project/<int:pid>/download-offer")
def download_offer(pid):
    project = Project.query.get_or_404(pid)
    pdf_bytes, filename = offer_pdf(project)
    resp = make_response(pdf_bytes)
    resp.headers["Content-Type"] = "application/pdf"
    resp.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp


# ── Send to Murali: create/update the Odoo lead + quotation with the PDF ─────
def _offer_figures(project):
    cd = project.cost_data or {}
    unit = round(float(cd.get("sale_price") or 0), 2)
    qty = project.qty or 1
    rows = [("BOM total (per pack)", f"₹{float(cd.get('bom_total') or 0):,.2f}"),
            (f"Design {cd.get('design_pct', 0)}%", f"₹{float(cd.get('design_cost') or 0):,.2f}"),
            (f"Assembly {cd.get('assembly_pct', 0)}%", f"₹{float(cd.get('assembly_cost') or 0):,.2f}"),
            (f"Testing {cd.get('testing_pct', 0)}%", f"₹{float(cd.get('testing_cost') or 0):,.2f}"),
            ("Subtotal", f"₹{float(cd.get('subtotal') or 0):,.2f}"),
            ("Margin factor", f"{cd.get('margin_factor') or DEFAULT_MARGIN_FACTOR}"),
            ("Sale price per pack", f"₹{unit:,.2f}"),
            ("Qty", f"{qty}"),
            ("Total (before GST)", f"₹{unit * qty:,.2f}")]
    return unit, qty, {"bom_total": float(cd.get("bom_total") or 0), "rows": rows}


def _odoo_base_url():
    cfg = OdooSettings.query.filter_by(is_active=True).first()
    return cfg.url.rstrip("/") if cfg else ""


@app.route("/api/project/<int:pid>/odoo-offer")
def api_odoo_offer_options(pid):
    if not is_admin():
        return jsonify(error="Unlock admin to send offers to Odoo."), 403
    project = Project.query.get_or_404(pid)
    unit, qty, summary = _offer_figures(project)
    product = pname.product_name(project)
    if unit <= 0:
        return jsonify(error="Costing has no sale price yet — save the Costing page first."), 400
    if not product:
        return jsonify(error="No finished product name — set it on the Offer/Summary page first."), 400
    client = get_odoo_client()
    if client is None:
        return jsonify(error="Odoo connection is not configured."), 400
    try:
        opts = odoo_offer.options(client, project, product, unit * qty)
    except odoo_offer.OfferError as e:
        return jsonify(error=str(e)), 400
    except Exception as e:
        app.logger.exception("odoo offer options failed")
        return jsonify(error=f"Odoo error: {e}"), 502
    return jsonify({**opts, "unit_price": unit, "total": round(unit * qty, 2), "cost_rows": summary["rows"]})


@app.route("/api/project/<int:pid>/odoo-offer", methods=["POST"])
def api_odoo_offer_send(pid):
    if not is_admin():
        return jsonify(error="Unlock admin to send offers to Odoo."), 403
    project = Project.query.get_or_404(pid)
    ch = request.get_json(force=True) or {}
    if not ch.get("contact_id"):
        return jsonify(error="Pick the customer contact person."), 400
    unit, qty, summary = _offer_figures(project)
    product = pname.product_name(project)
    if unit <= 0 or not product:
        return jsonify(error="Sale price or product name missing."), 400
    client = get_odoo_client()
    try:
        pdf_bytes, filename = offer_pdf(project)
        sync, action = odoo_offer.send(client, project, ch, pdf_bytes, filename, product, unit, summary)
    except odoo_offer.OfferError as e:
        return jsonify(error=str(e)), 400
    except Exception as e:
        app.logger.exception("odoo offer send failed")
        alerts.system_alert(f"odoo_offer:{pid}", f"Send to Murali failed for {project.project_no}: {e}")
        db.session.commit()
        return jsonify(error=f"Odoo error: {e}"), 502
    project.odoo_sync = sync
    db.session.commit()
    base = _odoo_base_url()
    return jsonify(ok=True, action=action, order_name=sync["order_name"],
                   order_url=f"{base}/odoo/sales/{sync['order_id']}" if base else "",
                   lead_url=f"{base}/odoo/crm/{sync['lead_id']}" if base else "")


# ────────────────────────────────────────────────────────────────────────────
# Route: Delete Project
# ────────────────────────────────────────────────────────────────────────────

@app.route("/project/<int:pid>/delete", methods=["POST"])
def delete_project(pid):
    project = Project.query.get_or_404(pid)
    # Postgres enforces the foreign keys (SQLite did not): remove the project's
    # guided-call transcripts first, or the delete fails for projects that have them.
    session_ids = [s.id for s in ChatSession.query.filter_by(project_id=pid)]
    if session_ids:
        ChatMessage.query.filter(ChatMessage.session_id.in_(session_ids)).delete(synchronize_session=False)
        ChatSession.query.filter(ChatSession.id.in_(session_ids)).delete(synchronize_session=False)
    db.session.delete(project)
    db.session.commit()
    return redirect(url_for("index"))


# ────────────────────────────────────────────────────────────────────────────
# API: Live Cylinder Calculation (AJAX)
# ────────────────────────────────────────────────────────────────────────────

@app.route("/api/calculate-cylinder", methods=["POST"])
def api_calc_cylinder():
    data = request.get_json(force=True)
    result = calculate_cylinder(data)
    return jsonify(result)


# ────────────────────────────────────────────────────────────────────────────
# AI assistant (admin only — it can read Odoo and spends API credit)
# ────────────────────────────────────────────────────────────────────────────

def _ai_guard():
    if not is_admin():
        return jsonify(error="Unlock admin (sidebar → Admin login) to use the assistant."), 403
    return None


def _ai_chat_for(pid, chat_id=None):
    if chat_id:
        return db.session.get(AiChat, int(chat_id))
    q = AiChat.query.filter_by(project_id=pid) if pid else AiChat.query.filter(AiChat.project_id.is_(None))
    return q.order_by(AiChat.updated_at.desc()).first()


@app.route("/api/ai/chat")
def ai_chat_get():
    g = _ai_guard()
    if g:
        return g
    pid = request.args.get("pid", type=int)
    chat = _ai_chat_for(pid)
    return jsonify(configured=assistant.is_configured(),
                   chat_id=chat.id if chat else None,
                   turns=assistant.transcript(chat) if chat else [],
                   cost_inr=round((chat.cost_usd or 0) * assistant.USD_TO_INR, 2) if chat else 0,
                   today_inr=round(assistant.spent_today() * assistant.USD_TO_INR, 2))


@app.route("/api/ai/chat", methods=["POST"])
def ai_chat_send():
    g = _ai_guard()
    if g:
        return g
    data = request.get_json(force=True) or {}
    text = (data.get("text") or "").strip()[:4000]
    if not text:
        return jsonify(error="Empty message."), 400
    pid = data.get("pid") or None
    if pid and not db.session.get(Project, int(pid)):
        pid = None
    chat = _ai_chat_for(pid, data.get("chat_id")) if not data.get("new") else None
    if chat is None:
        chat = AiChat(project_id=pid, messages=[], cost_usd=0)
        db.session.add(chat)
        db.session.commit()
    try:
        reply, tools = assistant.send(chat, text, data.get("page") or "", get_odoo_client)
    except Exception as e:
        db.session.rollback()
        app.logger.exception("AI assistant failed")
        return jsonify(error=f"Assistant error: {e}"), 502
    return jsonify(chat_id=chat.id, reply=reply, tools=tools,
                   cost_inr=round((chat.cost_usd or 0) * assistant.USD_TO_INR, 2),
                   today_inr=round(assistant.spent_today() * assistant.USD_TO_INR, 2))


# ── Watchdog: re-check a project after every successful change ─────────────
_PROJECT_PATH = re.compile(r"^/(?:api/)?project/(\d+)/")


@app.after_request
def watchdog_after_save(resp):
    if request.method == "POST" and resp.status_code < 400:
        m = _PROJECT_PATH.match(request.path)
        if m and not request.path.endswith("/delete"):
            try:
                p = db.session.get(Project, int(m.group(1)))
                if p:
                    alerts.check_project(p)
                    db.session.commit()
            except Exception:
                db.session.rollback()
                app.logger.exception("watchdog check failed")
    return resp


@app.errorhandler(500)
def watchdog_server_error(e):
    orig = getattr(e, "original_exception", None) or e
    try:
        db.session.rollback()
        alerts.system_alert(f"error:{request.endpoint}:{type(orig).__name__}"[:120],
                            f"App error on {request.method} {request.path}: {type(orig).__name__}: {orig}")
        db.session.commit()
    except Exception:
        db.session.rollback()
    return "Internal Server Error — the error was logged in the bell.", 500


def _alert_link(a):
    if a.project_id and a.page:
        return f"/project/{a.project_id}/{a.page}"
    return None


@app.route("/api/alerts")
def api_alerts():
    g = _ai_guard()
    if g:
        return g
    try:
        alerts.sweep(get_odoo_client)
    except Exception:
        db.session.rollback()
        app.logger.exception("watchdog sweep failed")
    rows = alerts.open_alerts()
    pids = {a.project_id for a in rows if a.project_id}
    names = {p.id: f"{p.project_no or 'Draft'} · {p.customer_name or ''}".strip(" ·")
             for p in Project.query.filter(Project.id.in_(pids))} if pids else {}
    items = [{"id": a.id, "level": a.level, "source": a.source, "msg": a.msg,
              "project_id": a.project_id, "project": names.get(a.project_id, "App" if not a.project_id else f"Project {a.project_id}"),
              "link": _alert_link(a), "unread": a.read_at is None,
              "when": a.updated_at.strftime("%d-%b %H:%M") if a.updated_at else ""} for a in rows]
    return jsonify(items=items, unread=sum(1 for i in items if i["unread"]))


@app.route("/api/alerts/<int:aid>/dismiss", methods=["POST"])
def api_alert_dismiss(aid):
    g = _ai_guard()
    if g:
        return g
    a = db.session.get(AiAlert, aid)
    if a:
        a.dismissed_at = datetime.now()
        db.session.commit()
    return jsonify(ok=True)


@app.route("/api/alerts/read-all", methods=["POST"])
def api_alerts_read_all():
    g = _ai_guard()
    if g:
        return g
    now = datetime.now()
    for a in AiAlert.query.filter(AiAlert.read_at.is_(None), AiAlert.resolved_at.is_(None)):
        a.read_at = now
    db.session.commit()
    return jsonify(ok=True)


@app.route("/ai-notes", methods=["GET", "POST"])
def ai_notes():
    if not is_admin():
        return redirect(url_for("admin_login", next=request.path))
    if request.method == "POST":
        nid = request.form.get("id", type=int)
        n = db.session.get(AiNote, nid) if nid else None
        action = request.form.get("action")
        if action == "add" and request.form.get("note", "").strip():
            db.session.add(AiNote(note=request.form["note"].strip()[:1000]))
        elif n and action == "delete":
            db.session.delete(n)
        elif n and action == "save":
            n.note = request.form.get("note", n.note).strip()[:1000]
            n.active = bool(request.form.get("active"))
        db.session.commit()
        return redirect(url_for("ai_notes"))
    notes = AiNote.query.order_by(AiNote.id.desc()).all()
    return render_template("ai_notes.html", notes=notes,
                           today_inr=round(assistant.spent_today() * assistant.USD_TO_INR, 2),
                           limit_inr=round(assistant.DAILY_LIMIT_USD * assistant.USD_TO_INR, 2),
                           configured=assistant.is_configured())


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5001)), debug=False)




