FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.lock /app/requirements.lock
RUN python3 -m pip install --no-cache-dir -r /app/requirements.lock
COPY . /app
RUN chmod 755 /app/run.sh && chmod -R a+rX /app
USER 65534:65534
CMD ["/app/run.sh", "--help"]
