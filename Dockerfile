FROM python:3.13-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py http_app.py directory_index.py ./

ARG MCP_REVISION=unknown
ENV MCP_REVISION=${MCP_REVISION}
USER 65532:65532
EXPOSE 8080
CMD ["python", "-m", "uvicorn", "http_app:app", "--host", "0.0.0.0", "--port", "8080", "--limit-concurrency", "64"]
