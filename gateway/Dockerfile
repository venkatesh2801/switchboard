# Build it from the top folder of the repository, because it also needs the dashboard.
FROM node:22-alpine AS dashboard
WORKDIR /srv
COPY dashboard/package.json dashboard/package-lock.json ./
RUN npm ci
COPY dashboard ./
RUN npm run build

FROM python:3.13-slim
RUN pip install --no-cache-dir "uv>=0.9,<1"
WORKDIR /srv
COPY gateway/pyproject.toml gateway/uv.lock ./
RUN uv sync --locked --no-dev --no-cache
COPY gateway/alembic.ini ./
COPY gateway/migrations ./migrations
COPY gateway/config ./config
COPY gateway/app ./app
COPY --from=dashboard /srv/dist ./dashboard/dist
ENV PATH="/srv/.venv/bin:$PATH"
USER nobody
# Bring the database up to date, then start. exec lets uvicorn receive the stop signal.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
