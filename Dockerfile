# autobot-flow service image: Python plus the package, nothing else.
#
# The image holds no workflow and no secrets. Add your workflow folder (autobot.yaml, the saved
# plan and your tool files) in a derived image, or mount it read-only at /workflow. Tokens come
# from the environment at run time. See docs/wiki/Deployment.md.
#
# Pin the base image by digest for repeatable builds, for example
#   docker build --build-arg PYTHON_IMAGE=python:3.12-slim@sha256:<digest> .
ARG PYTHON_IMAGE=python:3.12-slim

FROM ${PYTHON_IMAGE} AS build
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip wheel --no-cache-dir --no-deps --wheel-dir /wheels .

FROM ${PYTHON_IMAGE} AS runtime
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir /wheels/*.whl \
    && rm -rf /wheels \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin autobot \
    && mkdir /data /workflow \
    && chown autobot /data
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AUTOBOT_FLOW_HOST=0.0.0.0 \
    AUTOBOT_FLOW_PORT=8080 \
    AUTOBOT_FLOW_STATE_DIR=/data
WORKDIR /workflow
# /data is the only writable path. Keep it on a local, durable disk (not a network filesystem).
VOLUME ["/data"]
EXPOSE 8080
USER 10001
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-m", "autobot_flow", "serve", "--probe", "http://127.0.0.1:8080"]
ENTRYPOINT ["autobot-flow"]
CMD ["serve", "-c", "/workflow/autobot.yaml"]
