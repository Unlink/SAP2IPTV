FROM python:3.13-slim-bookworm AS udpxy-build
ARG UDPXY_REV=31d4bcfabaade59d3efdee015df7979febf76bae
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN curl --fail --location --retry 3 --output /udpxy-source.tar.gz \
        "https://codeload.github.com/pcherenkov/udpxy/tar.gz/${UDPXY_REV}" \
    && tar -xzf /udpxy-source.tar.gz --strip-components=1 \
    && make -C chipmunk NO_UDPXREC=yes ALL_CFLAGS="-Wall -Wextra" COPT="-O2 -DNDEBUG" all \
    && strip chipmunk/udpxy

FROM python:3.13-slim-bookworm AS app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN groupadd --gid 10001 sap2iptv \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin sap2iptv \
    && install -d -o 10001 -g 10001 -m 0750 /data \
    && install -o 10001 -g 10001 -m 0640 /dev/null /data/.keep
COPY --from=udpxy-build /src/chipmunk/udpxy /usr/local/bin/udpxy
COPY --from=udpxy-build /udpxy-source.tar.gz /usr/local/share/doc/udpxy/source.tar.gz
COPY sap2iptv/ sap2iptv/
USER 10001:10001

FROM app AS test
COPY tests/ tests/
RUN python -m unittest discover -s tests -v

FROM app AS runtime
HEALTHCHECK --interval=20s --timeout=4s --start-period=10s --retries=3 \
    CMD ["python", "-m", "sap2iptv", "--healthcheck"]
CMD ["python", "-m", "sap2iptv"]
