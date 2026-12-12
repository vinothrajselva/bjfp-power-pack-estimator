import xmlrpc.client
import ssl
import os
from datetime import datetime

# Shared SSL context that skips certificate verification.
# Needed for Odoo instances whose CA cert has a non-critical Basic Constraints
# extension, which Python's ssl module rejects by default.
def _ssl_context():
    # Norton sets SSLKEYLOGFILE to a kernel-mode device path
    # (\\.\nllMonFltProxy\...) for its own TLS inspection. Python's
    # ssl.create_default_context() tries to open that path for key logging
    # and crashes with PermissionError. Hide the var for this call only.
    keylog = os.environ.pop("SSLKEYLOGFILE", None)
    try:
        ctx = ssl.create_default_context()
    finally:
        if keylog is not None:
            os.environ["SSLKEYLOGFILE"] = keylog
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


class OdooClient:
    def __init__(self, url, database, username, password):
        self.url = url.rstrip("/")
        self.db = database
        self.username = username
        self.password = password
        self._uid = None
        self._models = None
        self._ctx = _ssl_context()

    def _proxy(self, endpoint):
        return xmlrpc.client.ServerProxy(
            f"{self.url}/xmlrpc/2/{endpoint}",
            context=self._ctx,
        )

    def _connect(self):
        common = self._proxy("common")
        uid = common.authenticate(self.db, self.username, self.password, {})
        if not uid:
            raise ValueError("Odoo authentication failed. Check URL, database, username, and password.")
        self._uid = uid
        self._models = self._proxy("object")
        return uid

    @property
    def uid(self):
        if self._uid is None:
            self._connect()
        return self._uid

    @property
    def models(self):
        if self._models is None:
            self._connect()
        return self._models

    def test_connection(self):
        """Returns (True, version_info) or (False, error_message)"""
        try:
            common = self._proxy("common")
            version = common.version()
            uid = common.authenticate(self.db, self.username, self.password, {})
            if not uid:
                return False, "Authentication failed"
            return True, version
        except Exception as e:
            return False, str(e)

    def search_products(self, query="", limit=100, offset=0):
        """Search products by name or code. Returns list of dicts."""
        domain = [["sale_ok", "=", True]]
        if query:
            domain.append("|")
            domain.append(["name", "ilike", query])
            domain.append(["default_code", "ilike", query])
        try:
            records = self.models.execute_kw(
                self.db, self.uid, self.password,
                "product.product", "search_read",
                [domain],
                {
                    "fields": ["id", "name", "default_code", "standard_price",
                               "qty_available", "categ_id", "uom_id"],
                    "limit": limit,
                    "offset": offset,
                    "order": "default_code asc",
                }
            )
            return [self._normalise(r) for r in records]
        except Exception as e:
            raise RuntimeError(f"Odoo search_products failed: {e}")

    def get_all_products(self, page_size=500):
        """Fetch purchasable goods, excluding raw-material and company-asset categories."""
        # Resolve category IDs to exclude
        try:
            excl_cat_ids = self.models.execute_kw(
                self.db, self.uid, self.password,
                "product.category", "search",
                [[["name", "in", ["B5-Raw_Materials", "Company Assets"]]]],
                {}
            )
        except Exception:
            excl_cat_ids = []

        domain = [
            ["purchase_ok", "=", True],
            ["type", "=", "consu"],
        ]
        if excl_cat_ids:
            domain.append(["categ_id", "not in", excl_cat_ids])

        all_records = []
        offset = 0
        try:
            while True:
                batch = self.models.execute_kw(
                    self.db, self.uid, self.password,
                    "product.product", "search_read",
                    [domain],
                    {
                        "fields": ["id", "name", "default_code", "standard_price",
                                   "qty_available", "categ_id", "uom_id"],
                        "limit": page_size,
                        "offset": offset,
                        "order": "id asc",
                    }
                )
                if not batch:
                    break
                all_records.extend(batch)
                offset += len(batch)
                if len(batch) < page_size:
                    break
            return [self._normalise(r) for r in all_records]
        except Exception as e:
            raise RuntimeError(f"Odoo get_all_products failed: {e}")

    def search_customers(self, query="", limit=50):
        """Search customer companies AND their contact persons (a company may have
        several people enquiring). Name is Odoo's "Company, Person" form."""
        # A new enquiry (CRM lead only, no quotation yet) has customer_rank = 0, so a
        # rank-only filter hides it. Show everyone except pure suppliers and our own users.
        domain = [
            "|", ["commercial_partner_id.customer_rank", ">", 0],
                 ["commercial_partner_id.supplier_rank", "=", 0],
            ["user_ids", "=", False],
        ]
        if query:
            domain += ["|", ["complete_name", "ilike", query], ["email", "ilike", query]]
        try:
            records = self.models.execute_kw(
                self.db, self.uid, self.password,
                "res.partner", "search_read",
                [domain],
                {
                    "fields": ["id", "complete_name", "email", "phone", "city", "is_company"],
                    "limit": limit,
                    "order": "complete_name asc",
                }
            )
            return [{
                "odoo_id": r["id"],
                "name": r.get("complete_name") or "",
                "email": r.get("email") or "",
                "phone": r.get("phone") or "",
                "city": r.get("city") or "",
                "is_company": bool(r.get("is_company")),
            } for r in records]
        except Exception as e:
            raise RuntimeError(f"Odoo search_customers failed: {e}")

    def get_product_by_id(self, product_id):
        try:
            records = self.models.execute_kw(
                self.db, self.uid, self.password,
                "product.product", "read",
                [[product_id]],
                {"fields": ["id", "name", "default_code", "standard_price",
                            "qty_available", "categ_id", "uom_id"]}
            )
            return self._normalise(records[0]) if records else None
        except Exception as e:
            raise RuntimeError(f"Odoo get_product_by_id failed: {e}")

    @staticmethod
    def _normalise(r):
        return {
            "odoo_id": r.get("id"),
            "default_code": r.get("default_code") or "",
            "name": r.get("name") or "",
            "standard_price": float(r.get("standard_price") or 0),
            "qty_available": float(r.get("qty_available") or 0),
            "categ_name": (r.get("categ_id") or [None, ""])[1],
            "uom_name": (r.get("uom_id") or [None, "Unit(s)"])[1],
        }
