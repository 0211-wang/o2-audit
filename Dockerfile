FROM python:3.11-slim

ARG INSTALL_OCR=true

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp

WORKDIR /app

COPY requirements.lock requirements-ocr.lock /app/
RUN python3 -m pip install --no-cache-dir -r /app/requirements.lock && \
    if [ "$INSTALL_OCR" = "true" ]; then \
      apt-get update && \
      (apt-get install -y --no-install-recommends libgl1 libglib2.0-0t64 libgomp1 libxcb1 || \
       apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 libxcb1) && \
      rm -rf /var/lib/apt/lists/* && \
      python3 -m pip install --no-cache-dir -r /app/requirements-ocr.lock; \
    fi

COPY . /app
RUN chmod 755 /app/run.sh && chmod -R a+rX /app
USER 65534:65534
ENTRYPOINT ["/app/run.sh"]
CMD ["--help"]
