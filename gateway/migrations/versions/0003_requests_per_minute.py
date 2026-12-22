"""A request limit on each API key"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Null means no limit.
    op.execute("""
        ALTER TABLE api_keys
            ADD COLUMN requests_per_minute integer CHECK (requests_per_minute > 0)
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE api_keys DROP COLUMN requests_per_minute")
