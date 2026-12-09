"""Tank top plate by motor frame size + return-line filter (Standard packs).

Top plates are tagged in Odoo as  F<frames>-<filter codes>, e.g.
    F80/90-FIF04            frame 80 or 90, with a FIF-04 filter
    F80/90-TIF206/TIF208    frame 80 or 90, with a TIF2-06 or TIF2-08 filter
    F80/90-NF               frame 80 or 90, no filter
The motor's frame is read from its name (…-90L-S1 → 90, …-HSL80-S3 → 80).
A filter code matches when it appears in the filter's name with punctuation removed
("Return Line Filter-FIF-04B-025" → …FIF04B025 contains FIF04).
"""

import re
import time

VALID_FRAMES = {56, 63, 71, 80, 90, 100, 112, 132, 160, 180, 200, 225, 250, 280, 315, 355}
_FRAME_SEG = re.compile(r"^(?:HSL|F|FR)?(\d{2,3})[SML]?$", re.I)
_TAG = re.compile(r"^F(\d+(?:/\d+)*)-(.+)$", re.I)
RULE_NAME = "Top plate by motor frame"

_cache = {"at": 0, "plates": None}


def _norm(s):
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def motor_frame(name):
    """Frame size from a motor name, or None."""
    for seg in (name or "").split("-"):
        m = _FRAME_SEG.match(seg.strip())
        if m and int(m.group(1)) in VALID_FRAMES:
            return int(m.group(1))
    return None


def is_motor(name):
    return (name or "").strip().lower().startswith(("ac motor", "dc motor", "electric motor"))


def is_filter(name):
    n = (name or "").lower()
    return "filter" in n and not any(w in n for w in ("breather", "element", "without filter"))


def is_top_plate(name):
    return "top plate" in (name or "").lower()


def tagged_plates(client):
    """[{odoo_id, name, code, price, tag, frames:set, codes:[...]}] — cached 2 min."""
    if _cache["plates"] is not None and time.time() - _cache["at"] < 120:
        return _cache["plates"]
    x = lambda *a, **k: client.models.execute_kw(client.db, client.uid, client.password, *a, **k)
    tags = {t["id"]: t["name"] for t in x("product.tag", "search_read",
                                          [[["name", "=like", "F%-%"]]], {"fields": ["id", "name"]})}
    plates = []
    if tags:
        ids = list(tags)
        rows = x("product.product", "search_read",
                 [["&", ["name", "ilike", "top plate"],
                   "|", ["product_tag_ids", "in", ids], ["additional_product_tag_ids", "in", ids]]],
                 {"fields": ["id", "name", "default_code", "standard_price",
                             "product_tag_ids", "additional_product_tag_ids"]})
        for r in rows:
            for tid in (r["product_tag_ids"] or []) + (r["additional_product_tag_ids"] or []):
                m = _TAG.match((tags.get(tid) or "").strip())
                if not m:
                    continue
                plates.append({
                    "odoo_id": r["id"], "name": r["name"], "code": r.get("default_code") or "",
                    "price": float(r.get("standard_price") or 0), "tag": tags[tid],
                    "frames": {int(f) for f in m.group(1).split("/")},
                    "codes": [_norm(c) for c in m.group(2).split("/") if c.strip()],
                })
    plates.sort(key=lambda p: p["name"])
    _cache.update(at=time.time(), plates=plates)
    return plates


def top_plate_line(items, client):
    """items: every BOM line (main + rule-added). Returns (line | None, notice | None)."""
    if any(is_top_plate(i.get("name")) for i in items):
        return None, None                      # user already picked one
    motors = [i for i in items if is_motor(i.get("name"))]
    if not motors:
        return None, None
    motor = motors[0]["name"]
    frame = motor_frame(motor)
    if frame is None:
        return None, (f"Motor “{motor}” has no frame size in its name — "
                      "pick the tank top plate manually (or add the frame to the motor name in Odoo).")
    filters = [i["name"] for i in items if is_filter(i.get("name"))]
    if client is None:
        return None, "Odoo not reachable — couldn't pick the top plate automatically."
    try:
        plates = tagged_plates(client)
    except Exception as e:
        return None, f"Couldn't read top plate tags from Odoo ({e}) — pick the top plate manually."

    def fits(p):
        if frame not in p["frames"]:
            return False
        if p["codes"] == ["NF"]:
            return not filters
        return any(c in _norm(f) for f in filters for c in p["codes"] if c != "NF") or \
            ("NF" in p["codes"] and not filters)

    hits = list({p["odoo_id"]: p for p in plates if fits(p)}.values())
    filt_txt = filters[0] if filters else "no filter"
    if not hits:
        return None, (f"No top plate is tagged for frame {frame} with {filt_txt} — "
                      "pick the top plate manually, or tag it in Odoo (e.g. "
                      f"F{frame}-{'NF' if not filters else 'FIF04'}).")
    p = hits[0]
    note = f"Odoo tag {p['tag']}"
    if len(hits) > 1:
        note += " — also fits: " + ", ".join(h["name"] for h in hits[1:])
    return {
        "auto_key": f"tp:{p['odoo_id']}",
        "auto_rule_id": None,
        "auto_rule_name": RULE_NAME,
        "auto_note": note,
        "auto_trigger": f"frame {frame} + {filt_txt}",
        "odoo_id": p["odoo_id"], "code": p["code"], "name": p["name"],
        "qty": 1, "rule_price": p["price"],
    }, None
