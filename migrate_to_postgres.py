"""One-time copy: local SQLite (instance/compact_pp.db) -> Neon Postgres.

    set DATABASE_URL=postgresql://...      (Neon, pooled or direct)
    python migrate_to_postgres.py --dry-run
    python migrate_to_postgres.py           (refuses if the target already has projects)
    python migrate_to_postgres.py --force   (wipe target tables first)

Keeps ids, then resets the Postgres id sequences. If this PC's DNS can't resolve the Neon host
(router returns NXDOMAIN), the IP is looked up via 8.8.8.8 and passed as libpq `hostaddr`
(hostname kept for TLS). Override with --hostaddr <ip>.
"""

import argparse
import os
import re
import subprocess
import socket
import sys
from urllib.parse import urlparse

from sqlalchemy import create_engine, select, text, func

HERE = os.path.dirname(os.path.abspath(__file__))
SQLITE = "sqlite:///" + os.path.join(HERE, "instance", "compact_pp.db").replace("\\", "/")


def pg_url(u):
    for prefix in ("postgres://", "postgresql://"):
        if u.startswith(prefix):
            return "postgresql+psycopg://" + u[len(prefix):]
    return u


def resolve_via_google(host):
    try:
        socket.getaddrinfo(host, 5432)
        return None                      # local DNS works
    except socket.gaierror:
        pass
    out = subprocess.run(["nslookup", host, "8.8.8.8"], capture_output=True, text=True).stdout
    tail = out.split("Name:", 1)[-1]
    ips = [ip for ip in re.findall(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", tail) if ip != "8.8.8.8"]
    return ips[0] if ips else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--hostaddr")
    a = ap.parse_args()

    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        sys.exit("Set DATABASE_URL to the Neon connection string first.")
    host = urlparse(url).hostname
    hostaddr = a.hostaddr or resolve_via_google(host)
    connect_args = {"hostaddr": hostaddr} if hostaddr else {}
    if hostaddr:
        print(f"Using hostaddr {hostaddr} for {host}")

    # Import the models WITHOUT starting the Flask app (app.py would connect on import).
    sys.path.insert(0, HERE)
    from database import db
    import models  # noqa: F401  (registers tables on db.metadata)
    meta = db.metadata

    src = create_engine(SQLITE)
    dst = create_engine(pg_url(url), connect_args=connect_args, pool_pre_ping=True)

    meta.create_all(dst)
    tables = meta.sorted_tables

    with dst.connect() as c:
        existing = c.execute(select(func.count()).select_from(meta.tables["project"])).scalar()
    if existing and not a.force:
        sys.exit(f"Target already has {existing} projects — use --force to replace.")

    data = {}
    with src.connect() as s:
        for t in tables:
            src_cols = {r[1] for r in s.execute(text(f"PRAGMA table_info({t.name})"))}
            cols = [c for c in t.columns if c.name in src_cols]
            data[t.name] = (cols, [dict(r._mapping) for r in s.execute(select(*cols))])
            print(f"{t.name:24} {len(data[t.name][1]):5} rows")
    if a.dry_run:
        print("Dry run — nothing written.")
        return

    with dst.begin() as c:
        for t in reversed(tables):
            c.execute(t.delete())
        for t in tables:
            cols, rows = data[t.name]
            if rows:
                c.execute(t.insert(), rows)
            if "id" in t.columns:
                c.execute(text(
                    f"SELECT setval(pg_get_serial_sequence('{t.name}', 'id'), "
                    f"COALESCE((SELECT MAX(id) FROM {t.name}), 1), "
                    f"(SELECT MAX(id) FROM {t.name}) IS NOT NULL)"))
    with dst.connect() as c:
        for t in tables:
            n = c.execute(select(func.count()).select_from(t)).scalar()
            ok = "OK" if n == len(data[t.name][1]) else "MISMATCH"
            print(f"  {t.name:24} {n:5} in Neon  {ok}")


if __name__ == "__main__":
    main()
