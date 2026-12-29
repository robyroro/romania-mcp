FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 ROMANIA_MCP_CONTAINER=1 \
    ROMANIA_MCP_DATA_PATH=/data/data.sqlite3 ROMANIA_MCP_CACHE_PATH=/data/cache.sqlite3
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 romania && install -d -o romania -g romania /data
COPY pyproject.toml README.md LICENSE ./
COPY src/ ./src/
RUN pip install --no-cache-dir .
USER romania
VOLUME /data
EXPOSE 8000 8765
CMD ["romania-mcp-server","--http"]
