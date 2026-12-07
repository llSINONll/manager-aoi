
FROM python:3.11-slim

# Install Deno for yt-dlp's YouTube JavaScript challenge solver
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

# Install FFmpeg
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PYTHONUNBUFFERED=1
ENV FFMPEG_PATH=ffmpeg

# Verify Deno is available
RUN deno --version

CMD ["python", "bot.py"]