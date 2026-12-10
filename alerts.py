"""Watchdog for Madhi: fixed rule checks + Odoo price sweep + app errors → bell alerts.

No AI is used here (free and predictable). Alerts are de-duplicated by
(project_id, key): an open alert is updated in place; when the problem goes
away it is marked resolved. A dismissed alert stays hidden unless its level
gets worse. Info/todo items never ring the bell.
"""
from datetime import datetime, timedelta

from database import db
from models import AiAlert, AiState, Project
from assistant import project_checks

LEVEL_RANK = {"info": 0, "warning": 1, "error": 2}
SWEEP_EVERY = timedelta(hours=12)
PRICE_CHANGE = 0.05          # 5 % cost change in Odoo
ACTIVE_DAYS = 90             # sweep projects touched in the last 90 days


def _upsert(project_id, key, level, msg, source, page, seen):
    seen.add(key)
    a = AiAlert.query.filter_by(project_id=project_id, key=key, resolved_at=None).first()
    now = datetime.now()
    if a is None:
        db.session.add(AiAlert(project_id=project_id, key=key, level=level, msg=msg,
                               source=source, page=page, created_at=now, updated_at=now))
        return
    worse = LEVEL_RANK.get(level, 1) > LEVEL_RANK.get(a.level, 1)
    if a.msg != msg or a.level != level:
        a.msg, a.level, a.page, a.updated_at = msg, level, page, now
        if worse:                       # escalated → ring again
            a.read_at = None
            a.dismissed_at = None


def _resolve_missing(project_id, source, seen):
    q = AiAlert.query.filter_by(project_id=project_id, source=source, resolved_at=None)
    for a in q:
        if a.key not in seen:
            a.resolved_at = datetime.now()


def check_project(p):
    """Re-run rule checks for one project and sync its 'check' alerts."""
    seen = set()
    for it in project_checks(p):
        if it["level"] in ("error", "warning"):
            _upsert(p.id, it["key"], it["level"], it["msg"], "check", it["page"], seen)
    _resolve_missing(p.id, "check", seen)


def system_alert(key, msg, level="error"):
    _upsert(None, key, level, msg[:1000], "system", None, set())


def resolve_system(key):
    for a in AiAlert.query.filter_by(project_id=None, key=key, resolved_at=None):
        a.resolved_at = datetime.now()


def _state(key):
    row = db.session.get(AiState, key)
    return row.value if row else None


def _set_state(key, value):
    row = db.session.get(AiState, key) or AiState(key=key)
    row.value = value
    db.session.add(row)


def sweep_due():
    last = _state("last_sweep")
    return not last or datetime.now() - datetime.fromisoformat(last) > SWEEP_EVERY


def sweep(odoo_factory, force=False):
    """Daily-ish sweep: rule checks on recent projects + Odoo cost changes."""
    if not force and not sweep_due():
        return False
    _set_state("last_sweep", datetime.now().isoformat())
    db.session.commit()            # claim the sweep first so parallel requests skip it
    since = datetime.utcnow() - timedelta(days=ACTIVE_DAYS)
    projects = Project.query.filter(Project.updated_at >= since).all()
    for p in projects:
        check_project(p)
    db.session.commit()

    client = odoo_factory()
    if client is None:
        return True
    ids = sorted({int(b["odoo_id"]) for p in projects for b in (p.bom_items or [])
                  if str(b.get("odoo_id") or "").isdigit()})
    try:
        rows = client.models.execute_kw(
            client.db, client.uid, client.password, "product.product", "search_read",
            [[["id", "in", ids], ["active", "in", [True, False]]]],
            {"fields": ["id", "name", "standard_price", "active"]}) if ids else []
        resolve_system("odoo_down")
    except Exception as e:
        system_alert("odoo_down", f"Odoo could not be reached during the daily check: {e}")
        db.session.commit()
        return True
    odoo = {r["id"]: r for r in rows}
    for p in projects:
        seen, changed, gone = set(), [], []
        for b in p.bom_items or []:
            oid = str(b.get("odoo_id") or "")
            if not oid.isdigit():
                continue
            r = odoo.get(int(oid))
            if r is None or not r.get("active", True):
                gone.append(b.get("name"))
                continue
            old, new = float(b.get("unit_price") or 0), float(r.get("standard_price") or 0)
            if old > 0 and new > 0 and abs(new - old) / old >= PRICE_CHANGE:
                changed.append(f"{b.get('name')}: ₹{old:,.2f} → ₹{new:,.2f}")
        if changed:
            _upsert(p.id, "odoo_price", "warning",
                    f"{len(changed)} BOM cost price(s) changed in Odoo by 5% or more: "
                    + "; ".join(changed[:6]) + (" …" if len(changed) > 6 else "")
                    + (" — update these prices in Component Selection (auto-added lines refresh by themselves "
                       "when the page opens), then re-save Costing"
                       + (" and re-issue the offer." if p.status == "quoted" else ".")),
                    "odoo", "components", seen)
        if gone:
            _upsert(p.id, "odoo_gone", "error",
                    f"{len(gone)} BOM item(s) are archived or deleted in Odoo: " + "; ".join(gone[:6]),
                    "odoo", "components", seen)
        _resolve_missing(p.id, "odoo", seen)
    db.session.commit()
    return True


def open_alerts(limit=50):
    """Alerts for the bell: unresolved and not dismissed, newest first."""
    return (AiAlert.query.filter(AiAlert.resolved_at.is_(None), AiAlert.dismissed_at.is_(None))
            .order_by(AiAlert.updated_at.desc()).limit(limit).all())
