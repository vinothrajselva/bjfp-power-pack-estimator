# Power Pack Estimator — notes for Claude

BJ Fluid Power's internal tool for quoting hydraulic power packs (compact and standard/bell-housing):
cylinder & motor calcs → pump/motor selection → BOM (Odoo products, auto-add rules) → costing → offer PDF → Odoo quotation.
Owner/user: Vinoth (non-developer; explain in plain words, show what changed).

## Run / deploy
- Flask + SQLAlchemy, Python 3.14. Local: `.venv\Scripts\python.exe app.py` → http://127.0.0.1:5001 (on the main PC it runs under PM2 as `compact-pp`; after edits `npx pm2 restart compact-pp`).
- Local DB = SQLite `instance/compact_pp.db` (test data only — NOT the working copy). Live DB = Neon Postgres via `DATABASE_URL` (FKs enforced).
- **Push to `main` = live deploy** (Cloud Build → Cloud Run `bjfp-power-pack-estimator`, asia-south1, ~4–5 min). Live URL: https://bjfp-power-pack-estimator-853227128201.asia-south1.run.app, embedded in Odoo at hydrakart.in → BJ Tools.
- Secrets are env vars only (`DATABASE_URL`, `SECRET_KEY`, `ADMIN_PASSPHRASE`, `ANTHROPIC_API_KEY`, `AI_DAILY_LIMIT_USD`). Never commit `.env`; never type secrets into web forms — Vinoth enters them.
- Admin gate: `is_admin()` (open locally when `ADMIN_PASSPHRASE` unset).
- Schema changes: no Alembic. Add columns in the startup block in `app.py` (`table_cols()` + `ALTER TABLE`), must work on SQLite AND Postgres.
- **Data changes that must reach live** (rules, catalog edits): put them in `rule_seeds.py` as a one-time step guarded by an `AiState` key — it runs at startup on every DB. Don't touch the live DB directly.

## Hard rules
- **Odoo must stay on the Standard plan**: no Studio, no custom fields/models/modules, no view/report/website code edits. Only standard models/fields via XML-RPC; check fields with `fields_get` first.
- Madhi (AI assistant) is **read-only** on Odoo. Only the "Send to Murali" button writes to Odoo, and only after user confirmation.
- AI model: `claude-haiku-5-5` for everything (cost-sensitive). Admin-only. Alerts = in-app bell only.
- PDFs: ReportLab only (no WeasyPrint). No internal cost in the customer PDF.
- Auto-BOM lines are one per rule dependent and are **never merged** (the user wants each reason visible).
- Dates: `datetime.now()` (IST), not `utcnow()`.
- On Windows don't rewrite files with PowerShell 5.1 Get-Content/Set-Content (corrupts ₹/emoji).

## Flow
`/customer` → `/project/<pid>/order-type` → Calculated: cylinders → hyd-motors → power → summary → components → costing → offer; Direct Input: components → costing → offer; CPP Pricing (`/project/<pid>/cpp`, compact model-code configurator) → components → costing → offer. Autosave on all step forms (`static/autosave.js`, `X-Autosave` header).

## Key modules
- `calculations.py` formulas. Cylinder UI in **mm**, stored in **cm** (÷10 on save, ×10 on display). Cylinder Qty multiplies flows; Step groups simultaneous cylinders.
- `services.py` = the only place cylinder/motor/power data is saved.
- `odoo_client.py` XML-RPC (SSL context helper works around Norton's SSLKEYLOGFILE). Customer search returns companies **and contact persons** ("Company, Person").
- `bom_rules.py` + `auto_bom.py`: `BomDependencyRule` (trigger product/category keyword with `*` wildcard & commas, optional pair, `trigger_exclude`, flow-range trigger; `pack_type` compact|standard|all — load only via `active_rules_for`). `auto_bom.reconcile` rebuilds auto lines (`auto_key` "<rule>:<idx>", user deletions in `Project.auto_excluded`, edited lines `auto_locked`). Standard-pack rules are named `STD: …`.
- `top_plate.py`: standard-pack top plate picked from Odoo product tags by motor frame + filter.
- `cpp.py`: compact catalog (`CppHeading`/`CppOption`, components priced live from Odoo). Options with `qty_box` show a Qty input; model code ends with the qty (DPOC1→DPOC3, CPB01→CPB02), selections + `qtys` in `Project.cpp_config`.
- `product_name.py`: finished product name e.g. `AC Hyd Power Pack-SDA-3P-5HP-Q4306`.
- `offer_content.py` + `pdf_generator.py`: offer preview/PDF (construction groups, editable Offer Note). Costing: sale = subtotal ÷ margin factor (default 0.8, per quote).
- `odoo_offer.py`: **Send to Murali** — finds/creates crm.lead (matched by Q-number), product (category AC/DC Hydraulic Power Packs, 18% GST S, HSN 84122920, Manufacture route), draft sale.order with Murali (res.users 6) as salesperson, PDF as product document "On quote" + internal chatter note with cost build-up + to-do activity. Lead stage left to Murali. This Odoo (saas-19.3) takes file content as base64 in `raw` (not `datas`); line taxes field is `tax_ids`. Result in `Project.odoo_sync`.
- `assistant.py` (Madhi chat, tools, `project_checks`), `alerts.py` (watchdog + bell: rule checks on save, lazy 12 h sweep for Odoo price changes/archived items, 500-error alerts), `templates/ai_notes.html` (Madhi's Notebook).

## Open items
- Bell Housing-11082675 (for 1Ph LK3195/LK3175 + THM pump) not in Odoo yet — link it in the STD 1Ph rules when created. 95x110 spacer not available yet.
- First real "Send to Murali" end-to-end run still to be checked by the user.
- Madhi Phase 4 (learn from won/lost quotes) and Phase 5 (throttled suggestions) not built.
