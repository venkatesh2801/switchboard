FROM python:3.13-slim
RUN pip install --no-cache-dir "uv>=0.9,<1"
WORKDIR /srv
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-cache
COPY alembic.ini ./
COPY migrations ./migrations
COPY config ./config
COPY app ./app
ENV PATH="/srv/.venv/bin:$PATH"
USER nobody
# Bring the database up to date, then start. exec lets uvicorn receive the stop signal.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000"]
