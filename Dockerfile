# Stage 1: Build pinned unframeo CLI from source (geprüfter Commit 4c5815e inkl. Frameo Prefix-20-Fix)
FROM golang:1.26-alpine AS unframeo-builder

RUN apk add --no-cache git ca-certificates
RUN CGO_ENABLED=0 go install github.com/borje/unframeo/cmd/unframeo@4c5815eb314e1fde80805724b7bf7db506bc24b5

# Stage 2: Minimal Python runtime
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UNFRAMEO_BIN=/usr/local/bin/unframeo \
    UNFRAMEO_CONFIG=/config/config.json \
    TEMP_PHOTO_DIR=/dev/shm/telegram-frameo

WORKDIR /app

COPY --from=unframeo-builder /go/bin/unframeo /usr/local/bin/unframeo
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ ./src/

RUN useradd --create-home --shell /usr/sbin/nologin botuser \
    && mkdir -p /config \
    && chown -R botuser:botuser /app /config

USER botuser

CMD ["python", "-m", "src.bot"]
