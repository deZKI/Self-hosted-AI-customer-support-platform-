FROM python:3.11-slim

WORKDIR /app

# Chromium в стабильный путь — слой браузера кэшируется между пересборками.
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# Зеркало Debian по умолчанию — upstream; `--build-arg DEBIAN_MIRROR=...`
# нужен сетям, где proxy ломает InRelease deb.debian.org.
ARG DEBIAN_MIRROR=http://deb.debian.org

# Системные зависимости для curl_cffi и lxml.
RUN sed -i "s|http://deb.debian.org|${DEBIAN_MIRROR}|g" /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# crawl4ai использует Chromium через Playwright; --with-deps ставит shared libs.
RUN playwright install --with-deps chromium

COPY . .

EXPOSE 8001

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8001"]
