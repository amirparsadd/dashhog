ARG DEBIAN=debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979
FROM ${DEBIAN} AS base
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

FROM base AS blood-archive
ARG TARGETARCH
RUN set -eu; \
    case "$TARGETARCH" in \
      amd64) arch=x86_64 ;; \
      arm64) arch=arm64 ;; \
      *) echo "Unsupported Blood target: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    url="https://github.com/anomalyco/blood/releases/download/v0.0.26/blood-0.0.26-linux-${arch}.tar.gz"; \
    for attempt in 1 2 3 4 5; do \
      curl -fsSL -C - --connect-timeout 20 --speed-limit 1024 --speed-time 90 -o /blood.tar.gz "$url" && exit 0; \
      sleep "$attempt"; \
    done; exit 1

FROM base AS compiler
ARG TARGETARCH
RUN apt-get update && apt-get install -y --no-install-recommends clang libc6-dev \
    && rm -rf /var/lib/apt/lists/*
RUN --mount=type=bind,from=blood-archive,source=/blood.tar.gz,target=/tmp/blood.tar.gz \
    set -eu; \
    case "$TARGETARCH" in \
      amd64) sha=48d8559540831112ae35d5699db990eec5176566eee8e3ac29505fd34e62c1e6 ;; \
      arm64) sha=5dfb7513c951b806aa32caf6c2bfedefd07e509571634624f5f27062ad219870 ;; \
      *) echo "Unsupported Blood target: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    echo "$sha  /tmp/blood.tar.gz" | sha256sum -c -; \
    mkdir /opt/blood; \
    tar -xzf /tmp/blood.tar.gz -C /opt/blood
WORKDIR /src/analytics
COPY analytics/*.blood ./
RUN BLOOD_CPU=generic /opt/blood/blood build -o /usr/local/bin/dashhog

FROM base AS runtime
COPY --chmod=0555 deploy/entrypoint.sh /usr/local/bin/dashhog-entrypoint
WORKDIR /opt/dashhog
RUN --mount=type=bind,target=/src \
    mkdir frontend && if [ -f /src/build/frontend/index.html ]; then cp -R /src/build/frontend/. frontend/; fi
COPY --from=compiler /usr/local/bin/dashhog /usr/local/bin/dashhog
ENV DASHHOG_BIND=0.0.0.0 DASHHOG_PORT=8000 \
    DASHHOG_WEB=/opt/dashhog/frontend
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS --noproxy '*' --max-time 4 "http://127.0.0.1:${DASHHOG_PORT}/_ready" || exit 1
ENTRYPOINT ["/usr/local/bin/dashhog-entrypoint"]
CMD ["start"]
