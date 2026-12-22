"""API keys, model prices and request logs"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE api_keys (
            id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            name        text NOT NULL,
            key_prefix  text NOT NULL UNIQUE,
            key_hash    bytea NOT NULL,
            created_at  timestamptz NOT NULL DEFAULT now(),
            revoked_at  timestamptz
        )
    """)
    op.execute("""
        CREATE TABLE model_prices (
            provider             text NOT NULL,
            provider_model       text NOT NULL,
            effective_from       timestamptz NOT NULL,
            input_usd_per_mtok   numeric(12, 6) NOT NULL CHECK (input_usd_per_mtok >= 0),
            output_usd_per_mtok  numeric(12, 6) NOT NULL CHECK (output_usd_per_mtok >= 0),
            PRIMARY KEY (provider, provider_model, effective_from)
        )
    """)
    op.execute("""
        CREATE TABLE request_logs (
            id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            request_id         uuid NOT NULL UNIQUE,
            created_at         timestamptz NOT NULL DEFAULT now(),
            api_key_id         bigint REFERENCES api_keys (id),
            requested_model    text,
            provider           text,
            provider_model     text,
            status_code        smallint NOT NULL,
            error_code         text,
            prompt_tokens      integer,
            completion_tokens  integer,
            cost_usd           numeric(14, 8),
            latency_ms         integer NOT NULL,
            cache_hit          boolean NOT NULL DEFAULT false,
            retry_count        smallint NOT NULL DEFAULT 0,
            fell_back          boolean NOT NULL DEFAULT false
        )
    """)
    op.execute("CREATE INDEX request_logs_created_idx ON request_logs (created_at)")
    op.execute("CREATE INDEX request_logs_key_created_idx ON request_logs (api_key_id, created_at)")


def downgrade() -> None:
    op.execute("DROP TABLE request_logs")
    op.execute("DROP TABLE model_prices")
    op.execute("DROP TABLE api_keys")
