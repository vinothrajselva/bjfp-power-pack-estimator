FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8
# India time for every datetime.now() (Cloud Run is UTC). POSIX form needs no tzdata.
ENV TZ=IST-5:30
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Cloud Run sets PORT (8080). --preload runs the startup (create tables / seed) once, not per worker.
CMD exec gunicorn --bind 0.0.0.0:${PORT:-8080} --workers 2 --threads 4 --timeout 120 --preload main:app
