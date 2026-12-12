FROM registry.access.redhat.com/ubi9/ubi-minimal:9.8-1782797275 AS frontend

RUN microdnf install -y --nodocs --best nodejs npm \
    && microdnf clean all

WORKDIR /build
COPY cacao_accounting/static/package.json cacao_accounting/static/package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund \
    && find node_modules -type d \( \
        -name "test" -o -name "tests" -o -name "doc" -o -name "docs" \
        -o -name "examples" -o -name "icons" -o -name "scss" -o -name "ts" \
    \) -exec rm -rf {} + \
    && find node_modules -type f \( \
        -name "*.md" -o -name "*.ts" -o -name "*.map" \
        -o -name "LICENSE" -o -name "README" -o -name "*.yml" -o -name "*.yaml" \
    \) -exec rm -f {} +

FROM registry.access.redhat.com/ubi9/ubi-minimal:9.8-1782797275 AS python-builder

RUN microdnf install -y --nodocs --best --refresh \
       python3.12 python3.12-pip python3.12-devel python3.12-cryptography \
       gcc libpq-devel \
    && microdnf clean all

WORKDIR /build
COPY requirements.txt .
# En UBI9/RHEL `pip --prefix` separa purelib (`lib/.../site-packages`) de
# platlib (`lib64/.../site-packages`): los paquetes puros van a `lib` y las
# extensiones compiladas (psycopg-c) a `lib64`. Ambos árboles se copian a la
# imagen final y ambos están en `sys.path`, por eso NO se unifican con symlink.
RUN /usr/bin/python3.12 -m pip --no-cache-dir install --prefix=/install -r requirements.txt 
# Paso de compilación explícito del driver PostgreSQL por defecto (psycopg 3).
# Se instala siempre desde el sdist de `psycopg-c` para compilar la extensión C
# contra libpq (`pg_config` viene de `libpq-devel`). Se verifica que el backend
# C queda activo: si la compilación falla o cae al backend Python/binary, el
# build falla aquí y no en runtime.
RUN /usr/bin/python3.12 -m pip --no-cache-dir install --prefix=/install \
        --no-binary psycopg-c "psycopg[c]==3.3.10" \
    && PYTHONPATH=/install/lib/python3.12/site-packages:/install/lib64/python3.12/site-packages \
       /usr/bin/python3.12 -c "from psycopg import pq; assert pq.__impl__ == 'c', pq.__impl__" \
    && find /install -type d \( \
        -name "test" -o -name "tests" -o -name "testing" \
        -o -name "benchmark" -o -name "benchmarks" -o -name "examples" \
        -o -name "__pycache__" \
    \) -exec rm -rf {} + \
    && find /install -type f \( \
        -name "*.pyc" -o -name "*.pyo" -o -name "*.pyd" -o -name "*.exe" \
        -o -name "*.md" -o -name "README*" -o -name "LICENSE*" \
        -o -name "COPYING*" -o -name "CHANGELOG*" \
    \) -exec rm -f {} +

FROM caddy:2-alpine AS caddy

FROM registry.access.redhat.com/ubi9/ubi-minimal:9.8-1782797275

RUN microdnf update -y --nodocs --best --refresh \
    && microdnf clean all

ENV TINI_VERSION=v0.19.0
ENV TINI_SUBREAPER=1
ADD https://github.com/krallin/tini/releases/download/${TINI_VERSION}/tini /usr/bin/tini
RUN chmod +x /usr/bin/tini \
    && microdnf install -y --nodocs --best --refresh \
       python3.12 python3.12-cryptography \
       libpq \
       pango libxml2 libxslt file-libs \
    && microdnf clean all

COPY --from=python-builder /install/lib/python3.12/site-packages /usr/lib/python3.12/site-packages
COPY --from=python-builder /install/lib64/python3.12/site-packages /usr/lib64/python3.12/site-packages
# Verifica en la imagen final que la extensión C compilada resuelve su backend.
RUN /usr/bin/python3.12 -c "from psycopg import pq; assert pq.__impl__ == 'c', pq.__impl__"
COPY --from=python-builder /install/bin /usr/local/bin
COPY --from=caddy /usr/bin/caddy /usr/bin/caddy

RUN useradd -r -s /bin/false -d /home/appuser -m appuser \
    && mkdir -p /config /data /etc/caddy \
    && chown -R appuser:appuser /config /data

WORKDIR /app

COPY ./cacao_accounting /app/cacao_accounting
COPY run.py /app/run.py
COPY --from=frontend /build/node_modules /app/cacao_accounting/static/node_modules
COPY docs/oci_files/Caddyfile /etc/caddy/Caddyfile
COPY docker-entry-point.sh /app/docker-entry-point.sh

# Compila los catalogos de traduccion (.mo) a partir de los .po para que la
# imagen incluya siempre las traducciones vigentes de espanol e ingles.
RUN chmod +x /app/docker-entry-point.sh \
    && pybabel compile -d /app/cacao_accounting/translations -D messages -f

USER appuser

ENV LANG=C.UTF-8
ENV LC_ALL=C.UTF-8
# Caddy (no root) escribe su configuración y certificados en estos directorios;
# son las rutas que expone la imagen oficial de Caddy.
ENV HOME=/home/appuser
ENV XDG_CONFIG_HOME=/config
ENV XDG_DATA_HOME=/data
ENV FLASK_APP="cacao_accounting"
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PYTHON_CPU_COUNT=4
ENV OCI_CONTAINER=1
ENV ENV=production
ENV FLASK_ENV=production
# Caddy y Waitress comparten el contenedor; el puerto WSGI no es público.
ENV CACAO_HOST=127.0.0.1
# Waitress recibe tráfico exclusivamente del Caddy del mismo contenedor.
ENV CACAO_TRUST_PROXY_HEADERS=true

EXPOSE 80

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD /usr/bin/caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile || exit 1

ENTRYPOINT ["/usr/bin/tini", "--", "/app/docker-entry-point.sh"]
CMD ["/bin/sh"]
