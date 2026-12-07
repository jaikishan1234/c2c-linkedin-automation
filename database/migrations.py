"""Idempotent SQLite schema migrations preserving existing database records."""

from __future__ import annotations

from sqlalchemy import Engine, text

_LEAD_COLUMNS_MIGRATION: tuple[tuple[str, str], ...] = (
    ("role", "VARCHAR(255)"),
    ("email_sent_status", "VARCHAR(50)"),
    ("jd_keywords", "JSON"),
)

_OUTREACH_COLUMNS_MIGRATION: tuple[tuple[str, str], ...] = (
    ("followup_status", "VARCHAR(50)"),
    ("followup_reserved_at", "DATETIME"),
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
                "UPDATE leads SET email_sent_status = 'pending' "
                "WHERE email_sent_status IS NULL"
            )
        )

        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_leads_email_sent_status "
                "ON leads (email_sent_status)"
            )
        )

        outreach_info = conn.execute(text("PRAGMA table_info(outreach_history)")).fetchall()
        if outreach_info:
            existing_outreach_columns = {row[1] for row in outreach_info}
            for column_name, column_type in _OUTREACH_COLUMNS_MIGRATION:
                if column_name not in existing_outreach_columns:
                    conn.execute(
                        text(
                            f"ALTER TABLE outreach_history ADD COLUMN {column_name} {column_type}"
                        )
                    )

            conn.execute(text("DROP INDEX IF EXISTS uq_outreach_sent_candidate_email"))
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_outreach_sent_candidate_email "
                    "ON outreach_history (candidate_id, recruiter_email) "
                    "WHERE candidate_id IS NOT NULL "
                    "AND email_sent_status IN ('sending', 'sent', 'uncertain')"
                )
            )
