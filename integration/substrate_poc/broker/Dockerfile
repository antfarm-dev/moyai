FROM python:3.13-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90
RUN pip install --no-cache-dir fastapi==0.143.0 uvicorn==0.54.0 grpclib==0.4.9 \
    protobuf==6.33.6 httpx==0.28.1 cryptography==50.0.2 \
    && useradd --uid 10001 --create-home broker
WORKDIR /opt/broker
COPY ateapi_pb2.py bootstrap.py guest_client.py main.py policy.py service.py upstream.py ./
USER 10001:10001
ENV PYTHONUNBUFFERED=1
EXPOSE 8443
ENTRYPOINT ["python", "/opt/broker/main.py"]
