FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt psycopg2-binary==2.9.10
COPY . .
EXPOSE 8080
# --preload: the app (and its database set-up / migrations) loads once before the workers start
CMD exec gunicorn --preload -w 2 --threads 4 --timeout 60 -b 0.0.0.0:${PORT:-8080} app:app
