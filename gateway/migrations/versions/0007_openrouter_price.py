"""The price of the free OpenRouter model, so keys with a budget can use it"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Free on https://openrouter.ai/nvidia/nemotron-3.5-lightning:free, checked 2026-12-22.
    op.execute("""
        INSERT INTO model_prices VALUES
            ('openrouter', 'nvidia/nemotron-3.5-lightning:free', '2026-01-01Z', 0, 0)
    """)


def downgrade() -> None:
    op.execute("DELETE FROM model_prices WHERE provider = 'openrouter'")
