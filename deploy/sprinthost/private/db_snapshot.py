"""Private PostgreSQL backup/restore. Credentials never enter command arguments."""

import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

from dotenv import dotenv_values


def main():
    if len(sys.argv) != 4 or sys.argv[1] not in {"backup", "restore", "verify"}:
        raise SystemExit("Usage: db_snapshot.py backup|restore|verify PRIVATE_ENV PRIVATE_DUMP")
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
    if action == "backup":
        dump_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with dump_path.open("xb") as output:
            os.chmod(dump_path, 0o600)
            subprocess.run(["pg_dump", "--format=custom", "--no-owner", "--no-acl", "--dbname", database],
                           stdout=output, env=process_env, check=True)
        subprocess.run(["pg_restore", "--list", str(dump_path)], stdout=subprocess.DEVNULL, check=True)
    elif action == "verify":
        subprocess.run(["pg_restore", "--list", str(dump_path)], stdout=subprocess.DEVNULL, check=True)
    else:
        subprocess.run(["pg_restore", "--clean", "--if-exists", "--no-owner", "--no-acl",
                        "--dbname", database, str(dump_path)], env=process_env, check=True)
    print(f"Database {action} completed.")


if __name__ == "__main__":
    main()
