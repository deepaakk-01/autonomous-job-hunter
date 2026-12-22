"""Validate roles in a fresh disposable Compose project; never reads real .env."""

import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import uuid

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import OperationalError


ROOT = Path(__file__).resolve().parents[2]
project = "ajhverify" + uuid.uuid4().hex[:12]
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
passwords = {name: secrets.token_urlsafe(48) for name in ("bootstrap", "migration", "runtime")}
environment = os.environ.copy()
environment.update({
    "POSTGRES_DB": "ajh_test_roles",
    "POSTGRES_USER": "ajh_bootstrap",
    "POSTGRES_PASSWORD": passwords["bootstrap"],
    "AJH_MIGRATION_PASSWORD": passwords["migration"],
    "AJH_RUNTIME_PASSWORD": passwords["runtime"],
    "POSTGRES_PORT": str(port),
})


def run(arguments, *, env=environment, expected=0):
    result = subprocess.run(arguments, cwd=ROOT / "backend", env=env,
                            capture_output=True, text=True, timeout=240)
    # Never print subprocess output that might include connection credentials.
    output = result.stdout + result.stderr
    for password in passwords.values():
        output = output.replace(password, "<redacted>")
    print(output, flush=True)
    if result.returncode != expected:
        raise RuntimeError(f"Command failed with exit code {result.returncode}")
    return result


with tempfile.TemporaryDirectory(prefix="ajh-role-verification-") as temporary:
    empty_env = Path(temporary) / "empty.env"
    empty_env.write_text("", encoding="utf-8")
    compose = ["docker", "compose", "--env-file", str(empty_env), "-p", project,
               "-f", str(ROOT / "docker-compose.yml")]
    try:
        run([*compose, "up", "-d", "--wait", "--wait-timeout", "90"])
        urls = {}
        for name, username in (("bootstrap", "ajh_bootstrap"),
                               ("migration", "ajh_migrator"), ("runtime", "ajh_runtime")):
            urls[name] = URL.create("postgresql+psycopg", username=username,
                password=passwords[name], host="127.0.0.1", port=port,
                database="ajh_test_roles", query={"connect_timeout": "5"})
        # pg_isready can succeed against the temporary initialization server.
        # Wait for the final TCP server before testing password logins.
        readiness_engine = create_engine(urls["bootstrap"])
        for attempt in range(12):
            try:
                with readiness_engine.connect() as connection:
                    connection.execute(text("SELECT 1"))
                break
            except OperationalError:
                if attempt == 11:
                    run([*compose, "logs", "--tail", "30", "db"])
                    raise
                time.sleep(2)
        readiness_engine.dispose()
        test_env = environment.copy()
        for variable, name in (("DATABASE_URL", "runtime"),
                ("TEST_APPLICATION_DATABASE_URL", "runtime"),
                ("MIGRATION_DATABASE_URL", "migration"),
                ("TEST_DATABASE_ADMIN_URL", "bootstrap"),
                ("TEST_DATABASE_RUNTIME_URL", "runtime"),
                ("TEST_DATABASE_MIGRATION_URL", "migration")):
            test_env[variable] = urls[name].render_as_string(hide_password=False)
        for name in ("migration", "runtime"):
            engine = create_engine(urls[name])
            with engine.connect() as connection:
                assert connection.scalar(text("SELECT current_user")) == urls[name].username
                state = connection.execute(text("SELECT rolsuper, rolcreatedb, rolcreaterole, "
                    "rolinherit, rolreplication, rolbypassrls FROM pg_roles WHERE rolname=current_user")).one()
                assert tuple(state) == (False,) * 6
            engine.dispose()
        print("Independent password connections and role attributes verified", flush=True)
        for revision in ("head", "base", "head"):
            run([sys.executable, "-m", "alembic",
                 "downgrade" if revision == "base" else "upgrade", revision], env=test_env)
        runtime_engine = create_engine(urls["runtime"])
        with runtime_engine.connect() as connection:
            assert connection.scalar(text("SELECT has_schema_privilege(current_user, 'public', 'USAGE')"))
            connection.execute(text("SELECT document_id FROM public.candidate_document LIMIT 1"))
        runtime_engine.dispose()
        missing = test_env.copy()
        missing["MIGRATION_DATABASE_URL"] = ""
        result = run([sys.executable, "-m", "alembic", "current"], env=missing, expected=1)
        assert "MIGRATION_DATABASE_URL must be configured" in result.stderr
        run([sys.executable, "-m", "pytest", "-v", "-rs"], env=test_env)
    finally:
        run([*compose, "down", "--volumes", "--remove-orphans"])
