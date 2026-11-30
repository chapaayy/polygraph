FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp TMPDIR=/tmp
WORKDIR /app
COPY backend/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r /tmp/requirements.txt && rm /tmp/requirements.txt && groupadd -g 10001 polygraph && useradd -u 10001 -g 10001 -M -s /usr/sbin/nologin polygraph
COPY backend /app/backend
USER 10001:10001
CMD ["uvicorn","backend.app.main:app","--host","0.0.0.0","--port","8000","--workers","1","--no-access-log","--limit-concurrency","32","--timeout-keep-alive","5"]
