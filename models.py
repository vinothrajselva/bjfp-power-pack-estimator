from database import db
from datetime import datetime


class OdooSettings(db.Model):
    __tablename__ = "odoo_settings"
    id = db.Column(db.Integer, primary_key=True)
    url = db.Column(db.String(500), nullable=False)
    database = db.Column(db.String(200), nullable=False)
    username = db.Column(db.String(200), nullable=False)
    password = db.Column(db.String(500), nullable=False)
    is_active = db.Column(db.Boolean, default=True)
    last_sync = db.Column(db.DateTime)


class OdooProductCache(db.Model):
    __tablename__ = "odoo_product_cache"
    id = db.Column(db.Integer, primary_key=True)
    odoo_id = db.Column(db.Integer, unique=True)
    default_code = db.Column(db.String(100))
    name = db.Column(db.String(500), nullable=False)
    standard_price = db.Column(db.Float, default=0.0)
    qty_available = db.Column(db.Float, default=0.0)
    categ_name = db.Column(db.String(200))
    uom_name = db.Column(db.String(100))
    updated_at = db.Column(db.DateTime, default=datetime.utcnow)


class BomDependencyRule(db.Model):
    __tablename__ = "bom_dependency_rule"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    is_active = db.Column(db.Boolean, default=True)
    pack_type = db.Column(db.String(20), default="all")   # compact | standard | all

    # Trigger — fires when a matching item is in the BOM
    trigger_type = db.Column(db.String(20), nullable=False)     # 'product' | 'category' | 'flow'
    # 'flow' trigger: fires when pump flow is above flow_min and up to flow_max (lpm)
    flow_min = db.Column(db.Float)
    flow_max = db.Column(db.Float)
    trigger_odoo_id = db.Column(db.Integer)
    trigger_display = db.Column(db.String(300))
    trigger_keyword = db.Column(db.String(200))
    # items whose name contains any of these (comma-separated, * wildcard) never trigger the rule
    trigger_exclude = db.Column(db.String(300))

    # Optional pair condition — fires only when a second matching item is ALSO in the BOM
    requires_pair = db.Column(db.Boolean, default=False)
    pair_type = db.Column(db.String(20))                        # 'product' | 'category'
    pair_odoo_id = db.Column(db.Integer)
    pair_display = db.Column(db.String(300))
    pair_keyword = db.Column(db.String(200))

    # Dependent items suggested/added to the BOM — list of dicts:
    # {odoo_id, code, name, price, qty, note}
    dependents = db.Column(db.JSON, default=list)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class CppHeading(db.Model):
    """One row of the Compact Power Pack Pricing configurator (Series, Type, Motor…)."""
    __tablename__ = "cpp_heading"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    position = db.Column(db.Integer, default=0)
    is_dp = db.Column(db.Boolean, default=False)   # DP rows are key components
    options = db.relationship("CppOption", backref="heading", lazy=True,
                              order_by="CppOption.position", cascade="all, delete-orphan")


class CppOption(db.Model):
    """A dropdown choice for a heading. components JSON:
    [{"odoo_id": int|None, "name": str, "qty": float}] — prices always read from Odoo."""
    __tablename__ = "cpp_option"
    id = db.Column(db.Integer, primary_key=True)
    heading_id = db.Column(db.Integer, db.ForeignKey("cpp_heading.id"), nullable=False)
    model_code = db.Column(db.String(50), nullable=False)
    description = db.Column(db.String(300), default="")
    components = db.Column(db.JSON, default=list)
    position = db.Column(db.Integer, default=0)
    is_default = db.Column(db.Boolean, default=False)
    qty_box = db.Column(db.Boolean, default=False)   # configurator shows a Qty box; code ends with the qty


class ChatNode(db.Model):
    """One question in the guided-call tree. Editable at /chat-tree.

    choices JSON: [{"id","label","keywords":[..],"set":{ctx updates},"next":node_key}]
    next_node: where non-choice answers (and Skip) go; 'FINALIZE' ends the call.
    """
    __tablename__ = "chat_node"
    id = db.Column(db.Integer, primary_key=True)
    node_key = db.Column(db.String(50), unique=True, nullable=False)
    question = db.Column(db.Text, default="")
    input_type = db.Column(db.String(20), default="number")   # choice | number | text
    parse_type = db.Column(db.String(30), default="text")
    placeholder = db.Column(db.String(200), default="")
    save_key = db.Column(db.String(50))
    allow_text = db.Column(db.Boolean, default=True)
    skippable = db.Column(db.Boolean, default=False)
    choices = db.Column(db.JSON, default=list)
    next_node = db.Column(db.String(50))
    is_system = db.Column(db.Boolean, default=False)  # start/confirm — undeletable
    sort_order = db.Column(db.Integer, default=0)


class ChatSession(db.Model):
    """One guided-call conversation for a project. Full transcript kept in
    ChatMessage; context holds the accumulated parsed answers."""
    __tablename__ = "chat_session"
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("project.id"), nullable=False)
    status = db.Column(db.String(20), default="active")   # active | completed | abandoned
    branch = db.Column(db.String(20))                     # cylinder | rotary | direct
    current_node = db.Column(db.String(50), default="application")
    context = db.Column(db.JSON, default=dict)            # {field: parsed value}
    node_history = db.Column(db.JSON, default=list)       # visited nodes, for Back
    created_at = db.Column(db.DateTime, default=datetime.now)
    completed_at = db.Column(db.DateTime)


class ChatMessage(db.Model):
    __tablename__ = "chat_message"
    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(db.Integer, db.ForeignKey("chat_session.id"), nullable=False)
    role = db.Column(db.String(10), nullable=False)       # app | se
    node_key = db.Column(db.String(50))
    raw_text = db.Column(db.Text)
    parsed_value = db.Column(db.JSON)
    created_at = db.Column(db.DateTime, default=datetime.now)


class Project(db.Model):
    __tablename__ = "project"
    id = db.Column(db.Integer, primary_key=True)
    project_no = db.Column(db.String(100))
    customer_name = db.Column(db.String(200))
    customer_odoo_id = db.Column(db.Integer)   # linked Odoo res.partner id, if picked from the list
    ref_no = db.Column(db.String(100))
    qty = db.Column(db.Integer, default=1)
    order_type = db.Column(db.String(20), default="calculated")   # 'calculated' | 'direct' | 'cpp'
    pack_type = db.Column(db.String(20))   # compact | standard — picks which BOM rules apply
    auto_bom = db.Column(db.Boolean, default=True)      # rules add dependents automatically
    auto_excluded = db.Column(db.JSON, default=list)    # auto_keys the user deleted
    bom_revision = db.Column(db.Integer, default=0)
    bom_history = db.Column(db.JSON, default=list)      # [{rev, saved_at, note, bom_items}]
    product_config = db.Column(db.JSON)   # finished product name parts {values, suggested}
    odoo_sync = db.Column(db.JSON)   # {lead_id, order_id, order_name, product_id, sent_at} after "Send to Murali"
    cpp_config = db.Column(db.JSON)   # {"selections": {heading_id: option_id}, "model_code": str}
    cylinder_data = db.Column(db.JSON)      # list of cylinder dicts
    motor_data = db.Column(db.JSON)          # list of motor dicts
    power_data = db.Column(db.JSON)          # calculated power summary
    bom_items = db.Column(db.JSON)           # list of BOM line items
    cost_data = db.Column(db.JSON)           # design%, assembly%, testing%, margin, totals
    offer_notes = db.Column(db.Text)
    status = db.Column(db.String(50), default="draft")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AiChat(db.Model):
    """AI assistant conversation. messages = API-format turns, append-only."""
    __tablename__ = "ai_chat"
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, index=True)   # no FK: chats outlive deleted projects
    title = db.Column(db.String(200))
    messages = db.Column(db.JSON, default=list)
    cost_usd = db.Column(db.Float, default=0.0)
    created_at = db.Column(db.DateTime, default=datetime.now)
    updated_at = db.Column(db.DateTime, default=datetime.now)


class AiNote(db.Model):
    """Things the user asked the assistant to remember (its 'learning notebook')."""
    __tablename__ = "ai_note"
    id = db.Column(db.Integer, primary_key=True)
    note = db.Column(db.Text, nullable=False)
    project_id = db.Column(db.Integer)
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.now)


class AiUsageDay(db.Model):
    """Daily AI spend, for the daily limit."""
    __tablename__ = "ai_usage_day"
    day = db.Column(db.String(10), primary_key=True)   # YYYY-MM-DD
    cost_usd = db.Column(db.Float, default=0.0)
    requests = db.Column(db.Integer, default=0)


class AiAlert(db.Model):
    """Watchdog alert shown in the bell. One row per (project, key) while the problem lasts."""
    __tablename__ = "ai_alert"
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, index=True)    # None = system alert
    key = db.Column(db.String(120), nullable=False)   # problem kind, for de-duplication
    level = db.Column(db.String(10), default="warning")   # error | warning | info
    source = db.Column(db.String(20), default="check")    # check | odoo | system
    page = db.Column(db.String(30))                  # project step to open
    msg = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.now)
    updated_at = db.Column(db.DateTime, default=datetime.now)
    read_at = db.Column(db.DateTime)
    dismissed_at = db.Column(db.DateTime)            # user hid it; reappears only if it gets worse
    resolved_at = db.Column(db.DateTime)             # problem gone


class AiState(db.Model):
    """Small key/value store (last watchdog sweep time etc.)."""
    __tablename__ = "ai_state"
    key = db.Column(db.String(50), primary_key=True)
    value = db.Column(db.String(500))
