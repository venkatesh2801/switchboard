"""How long a streamed reply took to start, and prices for the new fake models"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Null for a reply that was not streamed, or that never started.
    op.execute("ALTER TABLE request_logs ADD COLUMN first_token_ms integer")
    op.execute("""
        INSERT INTO model_prices VALUES
            ('fake', 'fake-midstream-error', '2026-01-01Z', 1.00, 2.00),
            ('fake', 'fake-midstream-cut',   '2026-01-01Z', 1.00, 2.00)
    """)


def downgrade() -> None:
    op.execute("""
        DELETE FROM model_prices
        WHERE provider_model IN ('fake-midstream-error', 'fake-midstream-cut')
    """)
    op.execute("ALTER TABLE request_logs DROP COLUMN first_token_ms")
