"""Rehearse schema cleanup and pg_restore using only synthetic objects."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import uuid4

import psycopg
from dotenv import dotenv_values
from psycopg import sql

from db_snapshot import clear_schema_relations


def main():
    if len(sys.argv) != 2:
        raise SystemExit("Usage: rehearse_restore.py PRIVATE_ENV")
    values = dotenv_values(Path(sys.argv[1]).resolve(strict=True))
    parsed = urlsplit(values.get("DATABASE_URL") or "")
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise SystemExit("PostgreSQL required")
    database = unquote(parsed.path.lstrip("/"))
    credentials = {"dbname": database, "host": parsed.hostname or "localhost", "port": parsed.port or 5432,
                   "user": unquote(parsed.username or ""), "password": unquote(parsed.password or "")}
    process_env = os.environ.copy()
    process_env.update({"PGHOST": credentials["host"], "PGPORT": str(credentials["port"]),
                        "PGUSER": credentials["user"], "PGPASSWORD": credentials["password"]})
    schema = "mm_restore_probe_" + uuid4().hex[:12]
    with tempfile.TemporaryDirectory(prefix="mm-restore-") as temporary:
        dump = Path(temporary) / "synthetic.dump"
        with psycopg.connect(**credentials, autocommit=True) as connection:
            try:
                with connection.cursor() as cursor:
                    cursor.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
                    cursor.execute(sql.SQL("CREATE TABLE {} (id integer PRIMARY KEY, label text NOT NULL)").format(
                        sql.Identifier(schema, "original")))
                    cursor.execute(sql.SQL("INSERT INTO {} VALUES (1, 'synthetic')").format(
                        sql.Identifier(schema, "original")))
                subprocess.run(["pg_dump", "--format=custom", "--no-owner", "--no-acl",
                                "--table", f"{schema}.original", "--file", str(dump), "--dbname", database],
                               env=process_env, check=True, stdout=subprocess.DEVNULL)
                subprocess.run(["pg_restore", "--list", str(dump)], check=True, stdout=subprocess.DEVNULL)
                with connection.cursor() as cursor:
                    cursor.execute(sql.SQL("CREATE TABLE {} (id integer)").format(sql.Identifier(schema, "extra")))
                with connection.transaction():
                    clear_schema_relations(connection, schema)
                subprocess.run(["pg_restore", "--exit-on-error", "--no-owner", "--no-acl",
                                "--dbname", database, str(dump)], env=process_env, check=True,
                               stdout=subprocess.DEVNULL)
                with connection.cursor() as cursor:
                    cursor.execute(sql.SQL("SELECT label FROM {} WHERE id=1").format(sql.Identifier(schema, "original")))
                    assert cursor.fetchone() == ("synthetic",)
                    cursor.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                                   "WHERE n.nspname=%s AND c.relname='extra'", (schema,))
                    assert cursor.fetchone()[0] == 0
            finally:
                with connection.cursor() as cursor:
                    cursor.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
    print("Synthetic schema restore rehearsal passed; no patient data used.")


if __name__ == "__main__":
    main()
