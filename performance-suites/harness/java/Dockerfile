# Debian bookworm with the Temurin 21 JRE, the same base OS family as the other server SDK harnesses.
FROM eclipse-temurin:21-jre AS jre

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates procps \
    && rm -rf /var/lib/apt/lists/*
ENV JAVA_HOME=/opt/java/openjdk
ENV PATH="${JAVA_HOME}/bin:${PATH}"
COPY --from=jre /opt/java/openjdk /opt/java/openjdk
COPY target/ffe-perf.jar /app/ffe-perf.jar
ENV PERF_SUITES_DIR=/perf-suites
WORKDIR /app
