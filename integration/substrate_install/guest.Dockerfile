# A coding workspace, not the trusted Moyai application. No host credentials.
FROM python:3.13-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl git openssh-client ripgrep tar unzip \
    && rm -rf /var/lib/apt/lists/*
COPY integration/substrate_poc/guest/requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r /tmp/requirements.lock \
    && useradd --uid 10001 --create-home workspace \
    && mkdir -p /workspace /var/lib/moyai/jobs \
    && chown -R workspace:workspace /var/lib/moyai /workspace
WORKDIR /opt/guest
COPY integration/substrate_poc/guest/auth.py integration/substrate_poc/guest/server.py \
     integration/substrate_poc/guest/workspace.py integration/substrate_poc/guest/main.py ./
USER 10001:10001
ENV PYTHONUNBUFFERED=1
EXPOSE 80
ENTRYPOINT ["python", "/opt/guest/main.py"]
