# Power Pack Estimator — deployment

Same setup as the Manifold Estimator / Flow Meter / Cartridge tools.

| Piece | Value |
|---|---|
| GitHub | `vinothrajselva/bjfp-power-pack-estimator` (private), branch `main` |
| Database | Neon project shared with the other tools, **new database `power_pack_estimator`** (pooled endpoint) |
| Cloud Run | service `bjfp-power-pack-estimator`, project `aw-lake-vafm`, region `asia-south1`, continuous deploy from GitHub `main` (Dockerfile), allow unauthenticated, port 8080, 1 GiB |
| Odoo | page `/power-pack-estimator`, iframe, under **BJ Tools**, Visibility = Restricted Group 19 "Sales / User: All Documents" |

## Cloud Run environment variables (runtime container — add each one separately)
- `DATABASE_URL` — Neon pooled string for database `power_pack_estimator`; must end with `channel_binding=require`
- `SECRET_KEY` — any long random string (app refuses to start on Cloud Run without it)
- `ADMIN_PASSPHRASE` — protects Odoo Connection / BOM Rules / Catalog / Question Tree changes
- optional `EMBED_ORIGIN` — default `https://hydrakart.in https://www.hydrakart.in https://*.odoo.com`

Do NOT set `HOST` or `PORT`.

## Data
Local data → Neon (once): `set DATABASE_URL=...` then `python migrate_to_postgres.py --dry-run`, then without `--dry-run`.
Handles this PC's router DNS not resolving Neon hosts (looks up via 8.8.8.8).
After go-live the live data is in Neon; the local PM2 app (:5001) keeps its own SQLite copy.

## Odoo embed
```html
<iframe src="https://<cloud-run-url>" style="width:100%;height:calc(100vh - 120px);min-height:900px;border:0"></iframe>
```
