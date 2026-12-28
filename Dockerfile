FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1     PYTHONUNBUFFERED=1     PORT=5000

RUN apt-get update     && apt-get install -y --no-install-recommends ca-certificates     && rm -rf /var/lib/apt/lists/*

# Опционально для MAX Bot API (https://platform-api2.max.ru):
# если в логах появится ошибка SSL/TLS, скачайте корневой сертификат Минцифры
# с https://www.gosuslugi.ru/crt, положите рядом как russian_trusted_root_ca.crt
# и раскомментируйте две строки ниже:
# COPY russian_trusted_root_ca.crt /usr/local/share/ca-certificates/russian_trusted_root_ca.crt
# RUN update-ca-certificates

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .

EXPOSE 5000
CMD ["sh", "-c", "gunicorn --bind 0.0.0.0:${PORT:-5000} --workers 1 --threads 4 --timeout 45 app:app"]
