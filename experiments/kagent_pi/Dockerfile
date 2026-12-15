# Assemble only the BYO runtime, from the lab's pinned Pi client image.
ARG PI_IMAGE=ail-demo:pi-opensandbox
FROM ${PI_IMAGE} AS pi
FROM ubuntu:24.04
COPY --from=pi /usr/local/bin/node /opt/pi/node
COPY --from=pi /app/node_modules /opt/pi/node_modules
COPY --from=pi /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --chmod=0755 pi-adapter /opt/pi/adapter
COPY --chmod=0644 turn.mjs checkout.json /opt/pi/
ENTRYPOINT ["/opt/pi/adapter"]
