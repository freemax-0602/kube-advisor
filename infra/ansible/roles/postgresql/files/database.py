"""Reconcile managed database objects. Vault input arrives on stdin only."""
import base64
import hashlib
import hmac
import json
import os
import sys



def verifier(password, salt=None, rounds=4096):
    salt = salt or os.urandom(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds)
    client = hmac.digest(salted, b"Client Key", "sha256")
    stored = hashlib.sha256(client).digest()
    server = hmac.digest(salted, b"Server Key", "sha256")
    def enc(value):
        return base64.b64encode(value).decode()
    return f"SCRAM-SHA-256${rounds}:{enc(salt)}${enc(stored)}:{enc(server)}"


def matches(password, existing):
    if not existing or not existing.startswith("SCRAM-SHA-256$"):
        return False
    rounds, salt = existing.split("$")[1].split(":")
    return hmac.compare_digest(existing, verifier(password, base64.b64decode(salt), int(rounds)))


def one(cur, query, params=()):
    cur.execute(query, params)
    return cur.fetchone()[0]


def connect(cfg, database):
    import psycopg2

    params = dict(dbname=database, user="postgres", hostaddr="127.0.0.1", host=cfg["ip"],
                  sslrootcert=cfg["ca"], sslmode="verify-full", connect_timeout=8)
    try:
        return psycopg2.connect(password=cfg["passwords"]["postgres"], **params)
    except psycopg2.OperationalError:
        if not (cfg["rotate"] and cfg.get("previous_admin")):
            raise
        return psycopg2.connect(password=cfg["previous_admin"], **params)


def configure(cfg):
    from psycopg2 import sql

    db, owner, app, migrator = (cfg[k] for k in ("database", "owner", "app", "migrator"))
    changed = False
    admin = connect(cfg, "postgres")
    try:
        admin.autocommit = True
        with admin.cursor() as cur:
            if not one(cur, "SELECT EXISTS(SELECT FROM pg_database WHERE datname=%s)", (db,)):
                cur.execute(sql.SQL("CREATE DATABASE {} ENCODING 'UTF8' TEMPLATE template0").format(sql.Identifier(db)))
                changed = True
    finally:
        admin.close()
    conn = connect(cfg, db)
    try:
        with conn, conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext('kubesentinel-infrastructure'))")
            if one(cur, "SHOW server_encoding") != "UTF8":
                raise ValueError("Database encoding mismatch")
            for role in (owner, app, migrator):
                cur.execute("""SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication,
                                      rolbypassrls, rolinherit FROM pg_roles WHERE rolname=%s""", (role,))
                row = cur.fetchone()
                if row is None:
                    flags = sql.SQL("NOLOGIN") if role == owner else sql.SQL("LOGIN")
                    cur.execute(sql.SQL("CREATE ROLE {} {} NOINHERIT").format(sql.Identifier(role), flags))
                    changed = True
                elif row != (role != owner, False, False, False, False, False, False):
                    raise ValueError(f"Unexpected privileges on {role}")
                cur.execute("""SELECT parent.rolname, m.admin_option, m.inherit_option, m.set_option
                               FROM pg_auth_members m JOIN pg_roles parent ON parent.oid=m.roleid
                               JOIN pg_roles child ON child.oid=m.member WHERE child.rolname=%s""", (role,))
                memberships = cur.fetchall()
                expected = [(owner, False, False, True)] if role == migrator else []
                if memberships != expected:
                    if memberships or role != migrator:
                        raise ValueError(f"Unexpected role membership on {role}")
                    cur.execute(sql.SQL("GRANT {} TO {} WITH INHERIT FALSE").format(
                        sql.Identifier(owner), sql.Identifier(role)))
                    changed = True
            for name, password in cfg["passwords"].items():
                current = one(cur, "SELECT rolpassword FROM pg_authid WHERE rolname=%s", (name,))
                if not matches(password, current):
                    if current and not cfg["rotate"]:
                        raise ValueError(f"Credential drift on {name}; explicit rotation required")
                    cur.execute(sql.SQL("ALTER ROLE {} PASSWORD %s").format(sql.Identifier(name)), (verifier(password),))
                    changed = True
            if one(cur, "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=current_database()") != owner:
                cur.execute(sql.SQL("ALTER DATABASE {} OWNER TO {}").format(sql.Identifier(db), sql.Identifier(owner)))
                changed = True
            if one(cur, """SELECT EXISTS(SELECT FROM pg_database d,
                    aclexplode(coalesce(d.datacl,acldefault('d',d.datdba))) a
                    WHERE d.datname=current_database() AND a.grantee=0)"""):
                cur.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(db)))
                changed = True
            for role in (app, migrator):
                if not one(cur, "SELECT has_database_privilege(%s,current_database(),'CONNECT')", (role,)):
                    cur.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(db), sql.Identifier(role)))
                    changed = True
            schema_owner = one(cur, "SELECT (SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname='app')")
            if schema_owner is None:
                cur.execute(sql.SQL("CREATE SCHEMA app AUTHORIZATION {}").format(sql.Identifier(owner)))
                changed = True
            elif schema_owner != owner:
                raise ValueError("Application schema belongs to another role")
            if not one(cur, "SELECT has_schema_privilege(%s,'app','USAGE')", (app,)):
                cur.execute(sql.SQL("GRANT USAGE ON SCHEMA app TO {}").format(sql.Identifier(app)))
                changed = True
            for kind, code, permissions in (("TABLES", "r", ["SELECT", "INSERT", "UPDATE", "DELETE"]),
                                            ("SEQUENCES", "S", ["USAGE", "SELECT"])):
                cur.execute("""SELECT a.privilege_type FROM pg_default_acl d, aclexplode(d.defaclacl) a
                    WHERE d.defaclrole=%s::regrole AND d.defaclnamespace='app'::regnamespace
                    AND d.defaclobjtype=%s AND a.grantee=%s::regrole""", (owner, code, app))
                if not set(permissions).issubset({r[0] for r in cur.fetchall()}):
                    cur.execute(sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA app GRANT {} ON {} TO {}").format(
                        sql.Identifier(owner), sql.SQL(",").join(map(sql.SQL, permissions)), sql.SQL(kind), sql.Identifier(app)))
                    changed = True
            cur.execute("SELECT extversion FROM pg_extension WHERE extname='vector'")
            extension = cur.fetchone()
            if extension is None:
                cur.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
                extension = (one(cur, "SELECT extversion FROM pg_extension WHERE extname='vector'"),)
                changed = True
            if extension != (cfg["vector"],):
                raise ValueError("Existing pgvector version requires a planned extension upgrade")
            if one(cur, "SELECT has_schema_privilege(%s,'public','CREATE') OR has_schema_privilege(%s,'app','CREATE') "
                        "OR has_database_privilege(%s,current_database(),'CREATE')", (app, app, app)):
                raise ValueError("Runtime role has unexpected schema CREATE privileges")
    finally:
        conn.close()
    return changed


if __name__ == "__main__":
    print("changed" if configure(json.load(sys.stdin)) else "ok")
