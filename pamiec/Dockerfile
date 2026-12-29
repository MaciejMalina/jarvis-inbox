FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir aiohttp numpy pypdf

COPY . /tmp/src
RUN mkdir -p /app/pamiec /app/data \
    && if [ -d /tmp/src/pamiec ]; then cp -r /tmp/src/pamiec/. /app/pamiec/; else cp -r /tmp/src/. /app/pamiec/; fi \
    && rm -rf /tmp/src \
    && useradd --create-home --uid 10001 pamiec \
    && chown -R pamiec:pamiec /app

USER pamiec

ENV PAMIEC_DB=/app/data/pamiec.db \
    PAMIEC_PORT=8095 \
    PYTHONUNBUFFERED=1

EXPOSE 8095

CMD ["python", "-m", "pamiec.serwer"]
