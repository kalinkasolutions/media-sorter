FROM python:3.13-slim

# ffprobe: a .replace only goes ahead when the new video is about as long as the old one
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY media_sorter.py /app/media_sorter.py

ARG VERSION=dev
ENV VERSION=$VERSION \
    PYTHONUNBUFFERED=1 \
    DOWNLOADS=/downloads \
    MOVIES=/movies \
    SERIES=/series \
    GAMES=/games

EXPOSE 14141

CMD ["python", "/app/media_sorter.py"]
