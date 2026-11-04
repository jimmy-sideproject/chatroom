FROM python:3.12-alpine@sha256:e6dae589c1c05976188fd3bd019afd091445fc533ed2ea29001beddc7368a9c8

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    CHAT_DB=/data/chat.sqlite3 \
    PORT=8080

RUN addgroup -S -g 10001 chat && adduser -S -D -H -u 10001 -G chat chat
WORKDIR /app
COPY --chown=10001:10001 server.py index.html app.js styles.css favicon.svg ./
USER 10001:10001
EXPOSE 8080
CMD ["python", "server.py"]
