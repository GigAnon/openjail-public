# openjail/net: the companion of a jail whose openjail.toml has a [network] table. It owns the jail's network
# namespace and holds the nftables rules that close its outbound traffic; it runs nothing but `sleep`.
# Built by `openjail build`; same Debian base as the agents' image, so it adds one small layer.
FROM debian:13-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends nftables \
    && rm -rf /var/lib/apt/lists/*
LABEL openjail.net=1
