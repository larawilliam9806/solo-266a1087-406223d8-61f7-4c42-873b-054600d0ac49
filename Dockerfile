FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DB_PATH=/data/devices.db

WORKDIR /srv

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY sample/legacy_devices.db /sample/legacy_devices.db
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

# The runtime volume is created and owned at container start; keep the
# image usable with arbitrary non-root UIDs.
RUN mkdir -p /data && chmod 777 /data
VOLUME ["/data"]

EXPOSE 8000
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
