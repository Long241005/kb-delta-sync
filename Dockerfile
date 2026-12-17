FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --uid 10001 --create-home syncuser \
    && install -d -o syncuser -g syncuser /app/data

COPY main.py scrape.py upload.py ask.py system_prompt.txt article_ids.json ./
USER syncuser
CMD ["python", "main.py"]
