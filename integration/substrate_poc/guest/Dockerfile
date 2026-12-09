FROM python:3.13-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90
COPY requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r /tmp/requirements.lock \
    && useradd --uid 10001 --create-home workspace \
    && mkdir -p /workspace /var/lib/moyai/jobs \
    && chown -R workspace:workspace /var/lib/moyai /workspace
WORKDIR /opt/guest
COPY auth.py server.py workspace.py main.py ./
USER 10001:10001
ENV PYTHONUNBUFFERED=1
EXPOSE 80
ENTRYPOINT ["python", "/opt/guest/main.py"]
