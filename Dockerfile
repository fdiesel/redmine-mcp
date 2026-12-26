FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SERVER_HOST=0.0.0.0 \
    SERVER_PORT=8000 \
    FASTMCP_HOME=/app/data/fastmcp \
    ATTACHMENTS_DIR=/app/data/attachments \
    REDMINE_MCP_EXTENSIONS=redmine_mcp_compact

WORKDIR /app
COPY constraints.txt pyproject.toml README.md LICENSE ./
COPY src/ ./src/
RUN pip install --no-cache-dir -c constraints.txt . \
    && useradd --uid 1000 --create-home appuser \
    && mkdir -p /app/data /app/logs \
    && chown -R appuser:appuser /app/data /app/logs

USER appuser
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD python -c "import os,urllib.request as u; u.urlopen(f'http://127.0.0.1:{os.environ[\"SERVER_PORT\"]}/health', timeout=8)"
CMD ["redmine-mcp-server"]
