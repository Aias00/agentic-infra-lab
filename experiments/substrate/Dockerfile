FROM docker.io/library/ail-demo:dev
COPY workload.py /opt/ail/compare.py
USER 10001:10001
ENTRYPOINT ["/usr/local/bin/python3", "-B", "/opt/ail/compare.py"]
