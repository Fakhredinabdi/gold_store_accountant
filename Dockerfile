FROM python:3.12.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 STATIC_ROOT=/srv/static MEDIA_ROOT=/srv/photos
WORKDIR /app

COPY requirements.txt .
RUN apt-get update && apt-get install -y --no-install-recommends libfribidi0 \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir -r requirements.txt \
    && useradd --uid 10001 --create-home shop \
    && mkdir -p /srv/static /srv/photos \
    && chown shop:shop /srv/static /srv/photos

RUN install -d -o shop -g shop /srv/run
COPY --chown=shop:shop manage.py /app/
COPY --chown=shop:shop ganjineh /app/ganjineh
COPY --chown=shop:shop shop /app/shop
COPY --chown=shop:shop accounting /app/accounting
COPY --chown=shop:shop templates /app/templates
COPY --chown=shop:shop static /app/static
COPY --chown=shop:shop demo /app/demo
COPY --chown=shop:shop deploy/entrypoint.sh /app/entrypoint.sh

USER shop
CMD ["/app/entrypoint.sh"]
