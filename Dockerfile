FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && \
    groupadd -g 10001 bot && useradd -u 10001 -g bot bot && \
    mkdir -p /app/data && chown -R bot:bot /app/data
COPY vk_core.py storage.py bot.py ./
USER bot
CMD ["python", "bot.py"]
