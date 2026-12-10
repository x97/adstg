FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml README.md ./
COPY app ./app
COPY scripts ./scripts
COPY content/clone ./content/clone
RUN pip install --upgrade pip && pip install .

EXPOSE 8090

ENV CHANNEL_TOOL_HOST=0.0.0.0

CMD ["python", "-m", "app.channel_tool"]
