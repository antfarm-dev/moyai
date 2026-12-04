# Build with the Moyai checkout as the build context.
FROM python:3.13-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90
RUN pip install --no-cache-dir pydantic-ai-slim==2.55.0 httpx==0.28.1 \
    && useradd --uid 10001 --create-home driver \
    && mkdir -p /opt/driver/moyai \
    && touch /opt/driver/moyai/__init__.py
WORKDIR /opt/driver
COPY native/src/moyai/substrate_control.py /opt/driver/moyai/substrate_control.py
COPY native/src/moyai/substrate_workspace.py /opt/driver/moyai/substrate_workspace.py
COPY integration/substrate_poc/live_isolation.py /opt/driver/live_isolation.py
COPY integration/substrate_poc/cleanup.py /opt/driver/cleanup.py
USER 10001:10001
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["python", "/opt/driver/live_isolation.py"]
