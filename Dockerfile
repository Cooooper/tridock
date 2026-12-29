FROM ubuntu:24.04

LABEL org.opencontainers.image.source="https://github.com/Cooooper/tridock" \
      org.opencontainers.image.description="TriDock pure-Linux mobile build, signing and delivery toolchain" \
      org.opencontainers.image.licenses="Apache-2.0"

ENV DEBIAN_FRONTEND=noninteractive \
    TRIDOCK_HOME=/var/cache/tridock

RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl git unzip tar pigz xz-utils \
    python3 openssl openjdk-17-jdk-headless \
    clang lld llvm \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/tridock
COPY . /opt/tridock
RUN chmod +x /opt/tridock/tridock && ln -sf /opt/tridock/tridock /usr/local/bin/tridock

WORKDIR /workspace
ENTRYPOINT []
CMD ["tridock", "--help"]
