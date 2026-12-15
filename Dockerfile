FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai

WORKDIR /app

# 安装 Node.js（供 yt-dlp 解析部分受保护流媒体 JS 挑战）与时区支持
RUN apt-get update && \
    apt-get install -y --no-install-recommends nodejs ca-certificates tzdata && \
    rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -U pip && \
    pip install --no-cache-dir -r requirements.txt

COPY monitor.py manage.py notifier.py summarizer.py config.example.json ./

CMD ["python", "monitor.py"]
