FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=5000

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p uploads/manuals reports models

EXPOSE 5000

CMD ["sh", "-c", "python init_db.py && gunicorn -w 1 --threads 8 --bind 0.0.0.0:${PORT} wsgi:app"]
