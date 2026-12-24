ARG BASE_IMAGE=docker.m.daocloud.io/library/python:3.12-slim
FROM ${BASE_IMAGE}

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_INDEX_URL=${PIP_INDEX_URL} \
    TZ=Asia/Shanghai

# Configure Tsinghua Debian mirror once (fallback safely if debian.sources absent)
RUN sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/debian.sources 2>/dev/null || true

# Layer 1: ffmpeg & core system utilities (rarely changes)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    ca-certificates \
    tzdata \
    && rm -rf /var/lib/apt/lists/*

# Layer 2: Multi-weight Noto CJK fonts (independent layer — never invalidates ffmpeg!)
RUN apt-get update && apt-get install -y --no-install-recommends \
    fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

# Layer 2b: Lightweight Pango/Cairo libs for WeasyPrint continuous PDF (no Chromium!)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpango-1.0-0 \
    libpangoft2-1.0-0 \
    libharfbuzz0b \
    libgdk-pixbuf-2.0-0 \
    libcairo2 \
    libffi8 \
    shared-mime-info \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Layer 3: Install locked production dependencies strictly from uv.lock
# Cached completely whenever only src/ application code changes!
COPY pyproject.toml uv.lock README.md ./
RUN pip install --no-cache-dir "uv>=0.6,<0.10" \
    && uv export --frozen --no-dev --no-hashes --no-emit-project -o /tmp/requirements.txt \
    && pip install --no-cache-dir "hatchling>=1.25" -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt \
    && pip uninstall -y uv

# Layer 4: Copy application code & install offline without touching third-party deps
COPY src ./src
RUN pip install --no-cache-dir --no-deps --no-build-isolation .

RUN mkdir -p /app/data

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)" || exit 1

CMD ["bili-drop", "serve", "--host", "0.0.0.0", "--port", "8000"]
