# Switchboard

A self-hosted, OpenAI-compatible LLM gateway. Layer 1: one request goes through the gateway to a fake provider. There is no authentication yet, so don't deploy it.

    docker compose up --build --wait

Then, from `gateway/`:

    uv run pytest            # needs nothing running
    uv run pytest -m e2e     # needs the stack
    uv run python scripts/burst.py fake-ok 10

Model names are set in `gateway/config/models.toml`. Rebuild after changing any code or config.
