"""A price for the fake model that repeats what it gets"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("INSERT INTO model_prices VALUES ('fake', 'fake-echo', '2026-01-01Z', 1.00, 2.00)")


def downgrade() -> None:
    op.execute("DELETE FROM model_prices WHERE provider_model = 'fake-echo'")
