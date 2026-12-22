"""First model prices, in US dollars per million tokens

A price change is a new row with a later effective_from. Never edit an old row.
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The fake prices are invented, and not zero, so a cost test can fail.
    # The Groq price is from https://console.groq.com/docs/model/openai/gpt-oss-20b
    # on 2026-12-22. Groq's lower price for cached input is not modelled.
    op.execute("""
        INSERT INTO model_prices VALUES
            ('fake', 'fake-ok',               '2026-01-01Z', 1.00, 2.00),
            ('fake', 'fake-slow-first-token', '2026-01-01Z', 1.00, 2.00),
            ('groq', 'openai/gpt-oss-20b',    '2026-01-01Z', 0.17, 0.36)
    """)


def downgrade() -> None:
    op.execute("DELETE FROM model_prices WHERE effective_from = '2026-01-01Z'")
