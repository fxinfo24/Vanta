# Railway Procfile - Deploy web and worker as SEPARATE services
# 
# Service 1 (Web): Use "web" command below
# Service 2 (Worker): Use "worker" command below
# Both services should point to the same GitHub repo
#
# To deploy worker:
# 1. Create new service in Railway from same repo
# 2. Set start command to: celery -A app.core.tasks worker --pool=solo --loglevel=info --queues=analysis
# 3. Ensure REDIS_URL environment variable is available
#
# Note: Using --pool=solo to avoid mmap dependency issues in containerized environments

# The app-factory target must be quoted: the shell running this line treats the
# parentheses in create_app() as a syntax error, so the process exits immediately.
# Migrations run before the web process starts (see render.yaml for why).
# If DATABASE_URL_UNPOOLED is set it serves the migration only.
web: sh -c 'if [ -n "$DATABASE_URL_UNPOOLED" ]; then DATABASE_URI=$DATABASE_URL_UNPOOLED flask db upgrade; else flask db upgrade; fi && gunicorn -b 0.0.0.0:$PORT --workers=1 --threads=4 --timeout=120 "app.web.app:create_app()"'
worker: celery -A app.core.tasks worker --pool=solo --loglevel=info --queues=analysis
