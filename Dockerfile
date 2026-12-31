FROM python:3.12-slim

WORKDIR /app

# Install system dependencies
RUN apt-get update && \
    apt-get install -y --no-install-recommends curl && \
    rm -rf /var/lib/apt/lists/*

# Install UV for better package management
RUN pip install uv

# Copy all necessary files for package installation
COPY pyproject.toml uv.lock ./
COPY ai_tools_website ./ai_tools_website/

# Install dependencies
RUN uv sync --frozen --no-dev
# `uv run` must use what is installed here, not download development tools at start.
ENV UV_NO_SYNC=1

# Create logs directory for pipeline status
RUN mkdir -p logs

# Use shell form to allow environment variable expansion
CMD uv run uvicorn "ai_tools_website.v1.web:app" --host "0.0.0.0" --port "$WEB_PORT" 
