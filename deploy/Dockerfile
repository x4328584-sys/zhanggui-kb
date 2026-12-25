FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MINERU_HOME=/models \
    MINERU_MODEL_SMALL_BACKEND=onnx

RUN sed -i 's|http://deb.debian.org/debian|https://mirrors.cloud.tencent.com/debian|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir --index-url https://mirrors.cloud.tencent.com/pypi/simple "mineru==4.0.11"
# Keep the 4.0.x parser's private_ranges API compatible.
RUN pip install --no-cache-dir --index-url https://mirrors.cloud.tencent.com/pypi/simple "docvortex==0.5.16" && python -c "import docvortex.image"

WORKDIR /app
EXPOSE 8000
CMD ["mineru-kit", "api-server", "--host", "0.0.0.0", "--port", "8000", "--tier", "basic", "--concurrency", "1", "--upload-dir", "/data/uploads"]
