# ArtCoin -- Node Dockerfile
#
# coincurve (libsecp256k1 bindings) ships manylinux wheels for this base
# image's platform, so no C compiler / build-essential is needed at all --
# `pip install` pulls a prebuilt wheel. If that ever stops being true for a
# future Python/platform combo, add `build-essential libssl-dev` here.

FROM python:3.12-slim

WORKDIR /app

# Dependencies first (better layer caching -- only reinstalls on requirements.txt change)
COPY requirements.txt requirements.lock ./
RUN pip install --no-cache-dir --require-hashes -r requirements.lock

COPY . .

# Persistent state (chain data, miner wallet, SQLite DB) lives here --
# mount a volume at this path to survive container restarts/recreation.
RUN mkdir -p /app/data /app/testnet_data
VOLUME ["/app/data", "/app/testnet_data"]

# REST/Explorer port (mainnet 5000 / testnet 5001) and P2P port (+1000)
EXPOSE 5000 5001 6000 6001

# audit: do not run the node as root
RUN useradd --create-home --uid 10001 artcoin && chown -R artcoin:artcoin /app
USER artcoin

ENV PYTHONUNBUFFERED=1

# Default: run a mainnet node. Override at `docker run` time, e.g.:
#   docker run artcoin node --testnet
#   docker run artcoin node --peer some-host:5000
ENTRYPOINT ["python3", "cli.py"]
CMD ["node"]
