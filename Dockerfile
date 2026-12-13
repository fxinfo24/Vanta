# Vanta Docker Configuration
# Multi-stage build for optimized production image

FROM python:3.11-slim as builder

WORKDIR /app

# Install build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements first for layer caching
# Copy requirements first for layer caching
COPY requirements-docker.txt ./
RUN pip install --no-cache-dir --user -r requirements-docker.txt

# Production stage
FROM python:3.11-slim

WORKDIR /app

# Copy installed packages from builder
COPY --from=builder /root/.local /root/.local
ENV PATH=/root/.local/bin:$PATH

# Install runtime dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Copy application code
COPY . .

# Create necessary directories
RUN mkdir -p data/logs data/results

# Set environment variables
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1
ENV FLASK_APP=app.web.app:create_app
ENV FLASK_ENV=production

# Expose port
EXPOSE 5000

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:5000/api/health || exit 1

# Run migrations, then gunicorn. A failed migration stops the container
# instead of serving code against an old schema. DATABASE_URL_UNPOOLED,
# when set, is used for the migration only (pooled endpoints cannot hold
# the locks DDL needs); the app keeps the pooled DATABASE_URI.
CMD ["sh", "-c", "if [ -n \"$DATABASE_URL_UNPOOLED\" ]; then DATABASE_URI=$DATABASE_URL_UNPOOLED flask db upgrade; else flask db upgrade; fi && gunicorn --bind 0.0.0.0:5000 --workers 2 --threads 4 \"app.web.app:create_app()\""]
