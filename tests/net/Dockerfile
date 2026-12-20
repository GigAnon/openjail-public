# Image for tests/net/probe.sh: the tools the network filter would need (nft, a listener for logged packets) and
# what the probe uses to make and observe traffic. Built on a host with network access; `probe.sh export` and
# `probe.sh import` carry it to one without.
FROM debian:13-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends nftables tcpdump python3 iproute2 \
    && rm -rf /var/lib/apt/lists/*
