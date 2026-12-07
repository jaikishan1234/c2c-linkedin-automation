"""Idempotent SQLite schema migrations preserving existing database records."""

from __future__ import annotations

from sqlalchemy import Engine, text

_LEAD_COLUMNS_MIGRATION: tuple[tuple[str, str], ...] = (
    ("role", "VARCHAR(255)"),
    ("email_sent_status", "VARCHAR(50)"),
    ("jd_keywords", "JSON"),
)


def run_migrations(target_engine: Engine) -> None:
    """Apply idempotent schema updates to existing SQLite tables inside a transaction."""
    with target_engine.begin() as conn:
        table_info = conn.execute(text("PRAGMA table_info(leads)")).fetchall()
        if not table_info:
            return

        existing_columns = {row[1] for row in table_info}
        for column_name, column_type in _LEAD_COLUMNS_MIGRATION:
            if column_name not in existing_columns:
                conn.execute(
                    text(f"ALTER TABLE leads ADD COLUMN {column_name} {column_type}")
                )

        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_leads_email_sent_status "
                "ON leads (email_sent_status)"
            )
        )
