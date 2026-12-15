# Only the Agent Sandbox control clients need gRPC. The sandbox image stays unchanged.
FROM docker.io/library/ail-demo:dev
USER root
RUN --mount=type=bind,target=/client python -m pip install --no-index --no-deps /client/grpcio-1.83.0-*.whl /client/protobuf-7.36.2-*.whl
COPY process_pb2.py /app/ail_demo/process_pb2.py
RUN chmod 644 /app/ail_demo/process_pb2.py
USER 10001
