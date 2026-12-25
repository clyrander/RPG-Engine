FROM python:3.14-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
COPY static/ ./static/
COPY templates/ ./templates/

ENV RPG_HOST=0.0.0.0
ENV RPG_PORT=8000
ENV RPG_DATA_DIR=/app/data

EXPOSE 8000
VOLUME ["/app/data"]

CMD ["python", "-m", "app"]
