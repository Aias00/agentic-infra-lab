ARG CLIENT_IMAGE=docker.io/library/ail-demo:dev
FROM ${CLIENT_IMAGE}
COPY node /usr/local/bin/node
COPY node_modules /app/node_modules
# Smoke-test the runtime as the unprivileged demo user.
RUN node --input-type=module -e 'import "@earendil-works/pi-agent-core"; import "@earendil-works/pi-ai/api/openai-completions"'
