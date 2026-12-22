"""A monthly budget on each API key, and prices for every fake model"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Null means no budget. Zero means the key can't spend anything.
    op.execute("ALTER TABLE api_keys ADD COLUMN budget_usd numeric(12, 6) CHECK (budget_usd >= 0)")
    op.execute("""
        CREATE TABLE budget_months (
            api_key_id  bigint NOT NULL REFERENCES api_keys (id),
            month       date NOT NULL,
            spent_usd   numeric(14, 8) NOT NULL DEFAULT 0,
            held_usd    numeric(14, 8) NOT NULL DEFAULT 0,
            PRIMARY KEY (api_key_id, month)
        )
    """)
    # A key with a budget can only use models that have a price, failing ones included.
    op.execute("""
        INSERT INTO model_prices VALUES
            ('fake', 'fake-429',      '2026-01-01Z', 1.00, 2.00),
            ('fake', 'fake-500',      '2026-01-01Z', 1.00, 2.00),
            ('fake', 'fake-not-json', '2026-01-01Z', 1.00, 2.00),
            ('fake', 'fake-timeout',  '2026-01-01Z', 1.00, 2.00),
            ('fake_down', 'fake-ok',  '2026-01-01Z', 1.00, 2.00)
    """)


def downgrade() -> None:
    op.execute("""
        DELETE FROM model_prices
        WHERE provider = 'fake_down' OR provider_model IN
            ('fake-429', 'fake-500', 'fake-not-json', 'fake-timeout')
    """)
    op.execute("DROP TABLE budget_months")
    op.execute("ALTER TABLE api_keys DROP COLUMN budget_usd")
