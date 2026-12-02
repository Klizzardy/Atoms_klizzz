"""MySQL helpers: one short-lived connection per unit of work."""

from __future__ import annotations

from contextlib import contextmanager

from pathlib import Path

import pymysql
from pymysql.cursors import DictCursor

from config import Config


def ensure_job_activity_schema():
    with cursor() as cur:
        for filename in ("job_activity.sql", "job_live.sql"):
            cur.execute(Path(__file__).with_name(filename).read_text(encoding="utf-8"))


def ensure_job_control_schema():
    with cursor() as cur:
        cur.execute("SHOW COLUMNS FROM generation_jobs")
        columns = {row["Field"]: row["Type"] for row in cur.fetchall()}
        changes = []
        if "'cancelled'" not in columns["status"]:
            changes.append("MODIFY status ENUM('queued','running','succeeded','failed','cancelled') "
                           "NOT NULL DEFAULT 'queued'")
        for name, definition in (
            ("stop_requested_at", "DATETIME NULL"),
            ("replacement_prompt", "MEDIUMTEXT NULL"),
            ("replacement_base_version_id", "BIGINT UNSIGNED NULL"),
        ):
            if name not in columns:
                changes.append(f"ADD COLUMN {name} {definition}")
        if changes:
            cur.execute("ALTER TABLE generation_jobs " + ", ".join(changes))


def ensure_invite_schema():
    """Create invite_codes and add quota columns to existing tables."""
    with cursor() as cur:
        cur.execute(
            """CREATE TABLE IF NOT EXISTS invite_codes (
                 id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
                 code_hash    CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                 label        VARCHAR(100) NOT NULL,
                 daily_limit  INT NOT NULL DEFAULT 0,
                 note         VARCHAR(255) NULL,
                 revoked_at   DATETIME NULL,
                 last_used_at DATETIME NULL,
                 created_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                 PRIMARY KEY (id),
                 UNIQUE KEY uk_invite_hash (code_hash)
               ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""
        )

        cur.execute("SHOW COLUMNS FROM projects")
        project_columns = {row["Field"] for row in cur.fetchall()}
        if "invite_code_id" not in project_columns:
            cur.execute("ALTER TABLE projects ADD COLUMN invite_code_id BIGINT UNSIGNED NULL")

        cur.execute("SHOW COLUMNS FROM generation_jobs")
        job_columns = {row["Field"] for row in cur.fetchall()}
        cur.execute("SHOW INDEX FROM generation_jobs")
        indexes = {row["Key_name"] for row in cur.fetchall()}
        changes = []
        if "invite_code_id" not in job_columns:
            changes.append("ADD COLUMN invite_code_id BIGINT UNSIGNED NULL")
        if "client_ip" not in job_columns:
            changes.append("ADD COLUMN client_ip VARCHAR(45) NULL")
        if "idx_jobs_invite" not in indexes:
            changes.append("ADD KEY idx_jobs_invite (invite_code_id, created_at)")
        if "idx_jobs_ip" not in indexes:
            changes.append("ADD KEY idx_jobs_ip (client_ip, created_at)")
        if "idx_jobs_created" not in indexes:
            changes.append("ADD KEY idx_jobs_created (created_at)")
        if changes:
            cur.execute("ALTER TABLE generation_jobs " + ", ".join(changes))


def ensure_version_metadata_schema():
    with cursor() as cur:
        cur.execute("SHOW COLUMNS FROM project_versions")
        columns = {row["Field"] for row in cur.fetchall()}
        changes = [
            f"ADD COLUMN {name} {definition}"
            for name, definition in (
                ("user_note", "VARCHAR(1000) NULL"),
                ("is_favorite", "TINYINT(1) NOT NULL DEFAULT 0"),
                ("source_project_title", "VARCHAR(200) NULL"),
                ("source_version_no", "INT NULL"),
            )
            if name not in columns
        ]
        if changes:
            cur.execute("ALTER TABLE project_versions " + ", ".join(changes))


def connect(autocommit: bool = True) -> pymysql.connections.Connection:
    return pymysql.connect(
        host=Config.DB_HOST,
        port=Config.DB_PORT,
        user=Config.DB_USER,
        password=Config.DB_PASSWORD,
        database=Config.DB_NAME,
        charset=Config.DB_CHARSET,
        cursorclass=DictCursor,
        autocommit=autocommit,
        connect_timeout=10,
        read_timeout=30,
        write_timeout=30,
    )


@contextmanager
def transaction():
    conn = connect(autocommit=False)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def cursor(autocommit: bool = True):
    conn = connect(autocommit=autocommit)
    try:
        with conn.cursor() as cur:
            yield cur
        if not autocommit:
            conn.commit()
    except Exception:
        if not autocommit:
            conn.rollback()
        raise
    finally:
        conn.close()
