FROM python:3.12-slim

RUN apt-get update && apt-get install -y \
    gcc \
    g++ \
    ffmpeg \
    nodejs \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

RUN pip install -U \
    discord.py \
    yt-dlp \
    PyNaCl \
    davey \
    python-dotenv \
    fastembed \
    mysql-connector-python \
    numpy \
    scikit-learn \
    aiomysql \ 
    aiohttp

WORKDIR /app

COPY . /app

RUN chmod +x /app/run.sh

CMD ["/app/run.sh"]
