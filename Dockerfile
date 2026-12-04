FROM debian:bookworm-slim AS sip-builder

ARG PJPROJECT_VERSION=2.18
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential ca-certificates curl libssl-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build/pjproject
RUN curl -fsSL "https://codeload.github.com/pjsip/pjproject/tar.gz/refs/tags/${PJPROJECT_VERSION}" \
    -o /build/pjproject-source.tar.gz \
    && tar -xzf /build/pjproject-source.tar.gz --strip-components=1 \
    && ./configure --disable-video --disable-sound --disable-pjsua2 \
    && make dep \
    && make -j"$(nproc)" \
    && install -m 0755 pjsip-apps/bin/pjsua-* /usr/local/bin/pjsua

FROM python:3.14-slim-bookworm AS python-builder

WORKDIR /app
ARG WITH_STT=0
RUN pip install --no-cache-dir pdm==2.29.7
COPY pyproject.toml pdm.lock README.md LICENSE ./
RUN set -- -G metrics; \
    if [ "$WITH_STT" = 1 ]; then set -- "$@" -G stt; fi; \
    PDM_CHECK_UPDATE=false pdm install --check --prod "$@" --no-self

FROM python:3.14-slim-bookworm

ARG WITH_STT=0
RUN set -- libssl3 libstdc++6; \
    if [ "$WITH_STT" = 1 ]; then set -- "$@" libatomic1; fi; \
    apt-get update \
    && apt-get install -y --no-install-recommends "$@" \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=sip-builder /usr/local/bin/pjsua /usr/local/bin/pjsua
COPY --from=sip-builder /build/pjproject-source.tar.gz /usr/share/sip-ivr-tester/pjproject-source.tar.gz
COPY --from=python-builder /app/.venv /app/.venv
COPY LICENSE /usr/share/sip-ivr-tester/LICENSE
COPY scripts/ ./scripts/
RUN mkdir -p /app/recordings && chown 10001:10001 /app/recordings
ENV PATH="/app/.venv/bin:${PATH}" HOME=/tmp PYTHONUNBUFFERED=1
USER 10001:10001
ENTRYPOINT ["python"]
CMD ["scripts/sip_probe.py", "--help"]
