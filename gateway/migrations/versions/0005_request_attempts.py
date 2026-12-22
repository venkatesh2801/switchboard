"""One row per provider call, so a failure that a retry or fallback hid still counts"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE request_attempts (
            request_id      uuid NOT NULL REFERENCES request_logs (request_id) ON DELETE CASCADE,
            attempt         smallint NOT NULL,
            created_at      timestamptz NOT NULL DEFAULT now(),
            provider        text NOT NULL,
            provider_model  text NOT NULL,
            error_code      text,
            latency_ms      integer NOT NULL,
            PRIMARY KEY (request_id, attempt)
        )
    """)
    op.execute(
        "CREATE INDEX request_attempts_provider_idx ON request_attempts (provider, created_at)"
    )
    op.execute("INSERT INTO model_prices VALUES ('fake', 'fake-flaky', '2026-01-01Z', 1.00, 2.00)")


def downgrade() -> None:
    op.execute("DELETE FROM model_prices WHERE provider_model = 'fake-flaky'")
    op.execute("DROP TABLE request_attempts")
