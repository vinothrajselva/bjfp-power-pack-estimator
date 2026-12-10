"""'Send to Murali' — create the Odoo quotation for a finished offer.

Standard Odoo models and fields only (no Studio, no custom fields/modules — the
Odoo subscription must stay on the Standard plan):
  crm.lead (opportunity), product.template, product.document, sale.order,
  ir.attachment, message_post (internal note), activity_schedule (Murali's to-do).

Follows the team's existing pattern: one finished product per quote named like
"AC Hyd Power Pack-…-Q4306" (category B112/B113, 18% GST S, HSN 84122920,
Manufacture route, Nos), lead + quotation with the same name as origin,
Murali as salesperson, Marketing team. The lead's stage is left to Murali.
"""
import base64
import re
from datetime import date
from html import escape

MURALI_LOGIN = "marketing2@bjfluidpower.in"
DEFAULT_HSN = "84122920"
FG_PARENT = "B1-Finished_Goods"
APP_DOC_PREFIX = "Offer_"


class OfferError(Exception):
    pass


def _call(c, model, method, args, kw=None):
    return c.models.execute_kw(c.db, c.uid, c.password, model, method, args, kw or {})


def _sr(c, model, domain, fields, **kw):
    return _call(c, model, "search_read", [domain], {"fields": fields, **kw})


def _m2o(v):
    return v[0] if isinstance(v, (list, tuple)) and v else (v or None)


def is_dc(product_name):
    return (product_name or "").strip().upper().startswith("DC")


def options(c, project, product_name, total):
    """Everything the confirmation dialog needs, with sensible defaults."""
    if not project.customer_odoo_id:
        raise OfferError("This project's customer is not linked to Odoo. Open the Customer page and "
                         "pick the customer from the Odoo list first.")
    p = _sr(c, "res.partner", [["id", "=", project.customer_odoo_id]], ["commercial_partner_id", "name"])
    if not p:
        raise OfferError("The linked Odoo customer no longer exists — re-pick it on the Customer page.")
    company_id = _m2o(p[0]["commercial_partner_id"]) or p[0]["id"]

    contacts = _sr(c, "res.partner", [["commercial_partner_id", "=", company_id]],
                   ["display_name", "email", "phone", "is_company", "commercial_partner_id"],
                   order="is_company desc, name")

    qno = (project.project_no or "").strip()
    lead_fields = ["name", "partner_id", "stage_id", "expected_revenue", "user_id"]
    leads = _sr(c, "crm.lead", [["type", "=", "opportunity"], ["stage_id.is_won", "=", False],
                                ["partner_id.commercial_partner_id", "=", company_id]],
                lead_fields, order="id desc", limit=30)
    if qno and re.match(r"^[A-Za-z]*\d+$", qno):
        for l in _sr(c, "crm.lead", [["type", "=", "opportunity"], ["stage_id.is_won", "=", False],
                                     ["name", "ilike", qno]],
                     lead_fields, order="id desc", limit=10):
            if all(l["id"] != x["id"] for x in leads):
                leads.insert(0, l)
    sync = project.odoo_sync or {}
    lead_default = sync.get("lead_id")
    if not lead_default:
        match = next((l for l in leads if qno and qno.lower() in l["name"].lower()), None)
        lead_default = match["id"] if match else "new"

    default_contact = project.customer_odoo_id
    if isinstance(lead_default, int):
        ld = next((l for l in leads if l["id"] == lead_default), None)
        if ld and _m2o(ld["partner_id"]):
            default_contact = _m2o(ld["partner_id"])
    # contacts of every lead's company too, so the contact can follow the chosen lead
    lead_partners = {_m2o(l["partner_id"]) for l in leads if _m2o(l["partner_id"])}
    have = {x["id"] for x in contacts}
    missing = [pid for pid in lead_partners if pid not in have]
    if missing:
        comps = {_m2o(r["commercial_partner_id"]) or r["id"]
                 for r in _sr(c, "res.partner", [["id", "in", missing]], ["commercial_partner_id"])}
        contacts += [x for x in _sr(c, "res.partner", [["commercial_partner_id", "in", list(comps)]],
                                    ["display_name", "email", "phone", "is_company", "commercial_partner_id"],
                                    order="is_company desc, name") if x["id"] not in have]

    taxes = _sr(c, "account.tax", [["type_tax_use", "=", "sale"]], ["name", "amount"], order="amount")
    tax_default = next((t["id"] for t in taxes if t["name"].strip().upper().startswith("18% GST S")), None) \
        or next((t["id"] for t in taxes if abs(t["amount"] - 18) < 0.01), None)

    cats = _sr(c, "product.category", [["complete_name", "=like", FG_PARENT + "%"]], ["complete_name"],
               order="complete_name")
    want = "DC Hydraulic Power Packs" if is_dc(product_name) else "AC Hydraulic Power Packs"
    cat_default = next((x["id"] for x in cats if want in x["complete_name"]), None)

    tags = _sr(c, "crm.tag", [], ["name"], order="name")
    want_tag = "CDCPP" if is_dc(product_name) else ("CACPP" if project.pack_type == "compact" else None)
    tag_default = next((t["id"] for t in tags if t["name"] == want_tag), None)

    terms = _sr(c, "account.payment.term", [], ["name"], order="sequence, id")
    term_default = None
    comp = _sr(c, "res.partner", [["id", "=", company_id]], ["property_payment_term_id"])
    if comp:
        term_default = _m2o(comp[0].get("property_payment_term_id"))

    existing = _sr(c, "product.product", [["name", "=", product_name]], ["id", "l10n_in_hsn_code"], limit=1)
    order = None
    if sync.get("order_id"):
        o = _sr(c, "sale.order", [["id", "=", sync["order_id"]]], ["name", "state"])
        order = o[0] if o else None

    return {
        "product_name": product_name, "product_exists": bool(existing),
        "qty": project.qty or 1,
        "contacts": [{"id": x["id"], "name": x["display_name"], "email": x.get("email") or "",
                      "company_id": _m2o(x.get("commercial_partner_id")) or x["id"]} for x in contacts],
        "contact_default": default_contact,
        "company_id": company_id,
        "leads": [{"id": l["id"], "name": l["name"], "partner": (l["partner_id"] or [0, ""])[1],
                   "partner_id": _m2o(l["partner_id"]),
                   "stage": (l["stage_id"] or [0, ""])[1]} for l in leads],
        "lead_default": lead_default,
        "taxes": [{"id": t["id"], "name": t["name"]} for t in taxes], "tax_default": tax_default,
        "categories": [{"id": x["id"], "name": x["complete_name"]} for x in cats], "categ_default": cat_default,
        "tags": [{"id": t["id"], "name": t["name"]} for t in tags], "tag_default": tag_default,
        "terms": [{"id": t["id"], "name": t["name"]} for t in terms], "term_default": term_default,
        "hsn_default": (existing[0].get("l10n_in_hsn_code") if existing else None) or DEFAULT_HSN,
        "order": {"id": order["id"], "name": order["name"], "state": order["state"]} if order else None,
    }


def _murali(c):
    u = _sr(c, "res.users", [["login", "=", MURALI_LOGIN]], ["id", "name", "sale_team_id"], limit=1)
    if not u:
        raise OfferError(f"Odoo user {MURALI_LOGIN} (Murali) not found.")
    return u[0]


def send(c, project, ch, pdf_bytes, pdf_name, product_name, unit_price, cost_summary):
    """ch = dialog choices: contact_id, lead_id ('new' or id), tax_id, categ_id, tag_id, term_id, hsn.
    Returns dict for project.odoo_sync."""
    murali = _murali(c)
    team_id = _m2o(murali.get("sale_team_id"))
    qty = float(project.qty or 1)
    contact_id = int(ch["contact_id"])
    tag_ids = [int(ch["tag_id"])] if ch.get("tag_id") else []
    tax_ids = [int(ch["tax_id"])] if ch.get("tax_id") else []
    sync = dict(project.odoo_sync or {})

    # 1. Lead (stage is left to Murali; a new lead starts in Odoo's first stage)
    if ch.get("lead_id") in (None, "", "new"):
        vals = {"name": product_name, "type": "opportunity", "partner_id": contact_id,
                "user_id": murali["id"], "expected_revenue": round(unit_price * qty, 2),
                "tag_ids": [(6, 0, tag_ids)]}
        if team_id:
            vals["team_id"] = team_id
        lead_id = _call(c, "crm.lead", "create", [vals])
    else:
        lead_id = int(ch["lead_id"])

    # 2. Finished product (re-used if it already exists under the same name)
    found = _sr(c, "product.product", [["name", "=", product_name]], ["id", "product_tmpl_id"], limit=1)
    if found:
        product_id, tmpl_id = found[0]["id"], _m2o(found[0]["product_tmpl_id"])
        upd = {"standard_price": cost_summary.get("bom_total") or 0}
        if tax_ids:
            upd["taxes_id"] = [(6, 0, tax_ids)]
        if ch.get("hsn"):
            upd["l10n_in_hsn_code"] = ch["hsn"]
        _call(c, "product.template", "write", [[tmpl_id], upd])
    else:
        manufacture = _sr(c, "stock.route", [["name", "=", "Manufacture"]], ["id"], limit=1)
        vals = {"name": product_name, "type": "consu", "is_storable": True, "sale_ok": True,
                "invoice_policy": "order", "taxes_id": [(6, 0, tax_ids)],
                "l10n_in_hsn_code": ch.get("hsn") or DEFAULT_HSN,
                "standard_price": cost_summary.get("bom_total") or 0}
        if ch.get("categ_id"):
            vals["categ_id"] = int(ch["categ_id"])
        if manufacture:
            vals["route_ids"] = [(6, 0, [manufacture[0]["id"]])]
        tmpl_id = _call(c, "product.template", "create", [vals])
        product_id = _sr(c, "product.product", [["product_tmpl_id", "=", tmpl_id]], ["id"], limit=1)[0]["id"]

    # 3. Offer PDF as a product document "On quote" → Odoo adds it to the quotation e-mail
    old_docs = _sr(c, "product.document", [["res_model", "=", "product.template"], ["res_id", "=", tmpl_id],
                                           ["name", "=like", APP_DOC_PREFIX + "%"]], ["id"])
    if old_docs:
        _call(c, "product.document", "unlink", [[d["id"] for d in old_docs]])
    raw = base64.b64encode(pdf_bytes).decode()   # this Odoo takes base64 in "raw" ("datas" is rejected)
    _call(c, "product.document", "create", [{
        "name": pdf_name, "res_model": "product.template", "res_id": tmpl_id,
        "raw": raw, "mimetype": "application/pdf", "attached_on_sale": "quotation"}])

    # 4. Quotation — update the one sent before if it is still a quotation, else create
    order = None
    if sync.get("order_id"):
        o = _sr(c, "sale.order", [["id", "=", sync["order_id"]]], ["name", "state", "order_line"])
        if o and o[0]["state"] in ("draft", "sent"):
            order = o[0]
        elif o and o[0]["state"] == "sale":
            raise OfferError(f"{o[0]['name']} is already a confirmed sales order — change it in Odoo.")
    line_vals = {"product_id": product_id, "product_uom_qty": qty, "price_unit": unit_price,
                 "tax_ids": [(6, 0, tax_ids)]}
    head = {"partner_id": contact_id, "user_id": murali["id"], "opportunity_id": lead_id,
            "origin": product_name, "tag_ids": [(6, 0, tag_ids)]}
    if team_id:
        head["team_id"] = team_id
    if ch.get("term_id"):
        head["payment_term_id"] = int(ch["term_id"])
    if order:
        lines = _sr(c, "sale.order.line", [["order_id", "=", order["id"]], ["product_id", "=", product_id]], ["id"])
        cmds = [(1, lines[0]["id"], line_vals)] if lines else [(0, 0, line_vals)]
        _call(c, "sale.order", "write", [[order["id"]], {**head, "order_line": cmds}])
        order_id, order_name, action = order["id"], order["name"], "updated"
    else:
        order_id = _call(c, "sale.order", "create", [{**head, "order_line": [(0, 0, line_vals)]}])
        order_name = _sr(c, "sale.order", [["id", "=", order_id]], ["name"])[0]["name"]
        action = "created"

    # 5. Internal note with price build-up + the PDF, visible to staff only
    att_id = _call(c, "ir.attachment", "create", [{
        "name": pdf_name, "raw": raw, "mimetype": "application/pdf",
        "res_model": "sale.order", "res_id": order_id}])
    rows = "".join(f"<tr><td>{escape(k)}</td><td style='text-align:right'>{escape(v)}</td></tr>"
                   for k, v in cost_summary.get("rows", []))
    body = (f"<p><b>Offer from Power Pack Estimator</b> — project {escape(project.project_no or str(project.id))}"
            f" ({action}). Internal cost build-up, not for the customer:</p>"
            f"<table border='1' cellpadding='3' style='border-collapse:collapse'>{rows}</table>"
            f"<p>The offer PDF is attached and is also set on the product as a quote document, so it goes "
            f"out automatically with <b>Send by Email</b>.</p>")
    _call(c, "sale.order", "message_post", [[order_id]],
          {"body": body, "message_type": "comment", "subtype_xmlid": "mail.mt_note",
           "attachment_ids": [att_id]})

    # 6. To-do for Murali
    _call(c, "sale.order", "activity_schedule", [[order_id]],
          {"act_type_xmlid": "mail.mail_activity_data_todo", "user_id": murali["id"],
           "date_deadline": date.today().isoformat(),
           "summary": "Review & send offer to customer",
           "note": f"Offer PDF for {escape(product_name)} is attached. Check the quotation, then "
                   f"Send by Email (the PDF is added automatically). Update the lead stage when sent."})

    sync.update({"lead_id": lead_id, "order_id": order_id, "order_name": order_name,
                 "product_id": product_id, "sent_at": date.today().isoformat(),
                 "unit_price": unit_price, "qty": qty})
    return sync, action
