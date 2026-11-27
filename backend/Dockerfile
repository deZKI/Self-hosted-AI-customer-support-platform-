# Production-образ backend.
FROM python:3.11-slim

WORKDIR /app

# Зеркало Debian по умолчанию — upstream; `--build-arg DEBIAN_MIRROR=...`
# нужен сетям, где proxy ломает InRelease deb.debian.org.
ARG DEBIAN_MIRROR=http://deb.debian.org

# Системные зависимости.
RUN sed -i "s|http://deb.debian.org|${DEBIAN_MIRROR}|g" /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .

# Python-зависимости runtime.
RUN pip install --no-cache-dir -r requirements.txt

# Непривилегированный пользователь и каталоги данных.
RUN groupadd -r basjoo && useradd -r -g basjoo basjoo \
    && mkdir -p /app/data /app/.cache \
    && chown -R basjoo:basjoo /app/data /app/.cache

ENV HOME=/app

# Entrypoint и скрипт zero-config bootstrap.
COPY --chown=basjoo:basjoo docker-entrypoint.py env_bootstrap.py /usr/local/bin/
RUN chmod +x /usr/local/bin/docker-entrypoint.py /usr/local/bin/env_bootstrap.py

COPY --chown=basjoo:basjoo . .

EXPOSE 8000

ENTRYPOINT ["python3", "/usr/local/bin/docker-entrypoint.py"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
