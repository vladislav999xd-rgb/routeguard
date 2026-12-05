"""Private PostgreSQL backup/restore. Credentials never enter command arguments."""

import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

from dotenv import dotenv_values
import psycopg
from psycopg import sql


RELATION_KINDS = {"r": "TABLE", "p": "TABLE", "v": "VIEW", "m": "MATERIALIZED VIEW", "S": "SEQUENCE", "f": "FOREIGN TABLE"}


def clear_schema_relations(connection, schema="public"):
    """Remove all owned relations, including objects added after a backup."""
    with connection.cursor() as cursor:
        cursor.execute("""SELECT c.relname, c.relkind, pg_get_userbyid(c.relowner)=current_user
                          FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                          WHERE n.nspname=%s AND c.relkind IN ('r','p','v','m','S','f')""",
                       (schema,))
        relations = cursor.fetchall()
        cursor.execute("""SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
                          WHERE n.nspname=%s""", (schema,))
        functions = cursor.fetchone()[0]
        cursor.execute("""SELECT count(*) FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace
                          WHERE n.nspname=%s AND t.typtype='e'""", (schema,))
        enums = cursor.fetchone()[0]
        if functions or enums or any(not owned for _, _, owned in relations):
            raise RuntimeError("Schema contains objects requiring manual restore review")
        cursor.execute("SET lock_timeout = '5s'")
        # Tables first: CASCADE removes their dependent indexes and views.
        for kind in ("r", "p", "f", "v", "m", "S"):
            for name, actual_kind, _ in relations:
                if actual_kind == kind:
                    cursor.execute(sql.SQL("DROP {} IF EXISTS {} CASCADE").format(
                        sql.SQL(RELATION_KINDS[kind]), sql.Identifier(schema, name)))


def wait_for_quiet_database(connection, seconds=60):
    deadline = time.monotonic() + seconds
    while True:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT count(*) FROM pg_stat_activity
                              WHERE datname=current_database() AND pid<>pg_backend_pid()
                              AND (state='active' OR xact_start IS NOT NULL)""")
            active = cursor.fetchone()[0]
        if active == 0:
            return
        if time.monotonic() >= deadline:
            raise RuntimeError("Active database transactions remain; deployment stopped")
        time.sleep(1)


def main():
    if len(sys.argv) != 4 or sys.argv[1] not in {"backup", "restore", "verify", "quiescent"}:
        raise SystemExit("Usage: db_snapshot.py backup|restore|verify|quiescent PRIVATE_ENV PRIVATE_DUMP")
    action, env_file, dump_file = sys.argv[1:]
    env_path = Path(env_file).resolve(strict=True)
    dump_path = Path(dump_file).resolve()
    if "public_html" in env_path.parts or "public_html" in dump_path.parts:
        raise SystemExit("Private paths only")
    settings = dotenv_values(env_path)
    db = urlsplit(settings.get("DATABASE_URL") or "")
    if db.scheme not in {"postgres", "postgresql"} or not db.path.strip("/"):
        raise SystemExit("A PostgreSQL DATABASE_URL is required")
    process_env = os.environ.copy()
    process_env.update({
        "PGHOST": db.hostname or "localhost",
        "PGPORT": str(db.port or 5432),
        "PGUSER": unquote(db.username or ""),
        "PGPASSWORD": unquote(db.password or ""),
    })
    database = unquote(db.path.lstrip("/"))
    connection_args = {"dbname": database, "host": db.hostname or "localhost", "port": db.port or 5432,
                       "user": unquote(db.username or ""), "password": unquote(db.password or "")}
    if action == "backup":
        dump_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with dump_path.open("xb") as output:
            os.chmod(dump_path, 0o600)
            subprocess.run(["pg_dump", "--format=custom", "--no-owner", "--no-acl", "--dbname", database],
                           stdout=output, env=process_env, check=True)
        subprocess.run(["pg_restore", "--list", str(dump_path)], stdout=subprocess.DEVNULL, check=True)
    elif action == "verify":
        subprocess.run(["pg_restore", "--list", str(dump_path)], stdout=subprocess.DEVNULL, check=True)
    elif action == "quiescent":
        with psycopg.connect(**connection_args, autocommit=True) as connection:
            wait_for_quiet_database(connection)
    else:
        subprocess.run(["pg_restore", "--list", str(dump_path)], stdout=subprocess.DEVNULL, check=True)
        with psycopg.connect(**connection_args, autocommit=True) as connection:
            wait_for_quiet_database(connection)
            with connection.transaction():
                clear_schema_relations(connection)
        subprocess.run(["pg_restore", "--exit-on-error", "--no-owner", "--no-acl",
                        "--dbname", database, str(dump_path)], env=process_env, check=True)
    print(f"Database {action} completed.")


if __name__ == "__main__":
    main()
