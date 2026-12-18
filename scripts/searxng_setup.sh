#!/usr/bin/env bash
# Sets up SearXNG, a free search engine that runs on this computer, so Vulcan can read web
# search results (the websearch skill). It runs in Docker, starts again with the computer, and
# listens only on 127.0.0.1:8888 (nothing else on the network can reach it).
#
#   bash scripts/searxng_setup.sh          set up or update it, and start it
#   bash scripts/searxng_setup.sh stop     stop it (searches open in the browser again)
#   bash scripts/searxng_setup.sh remove   stop it and delete the container
#
# Needs Docker. On Ubuntu: sudo apt install docker.io, then
# sudo usermod -aG docker "$USER" and log out and back in (or run this script with sudo).
set -euo pipefail

NAME=vulcan-searxng
IMAGE=docker.io/searxng/searxng:latest
PORT="${VULCAN_SEARXNG_PORT:-8888}"
CONFIG_DIR="${VULCAN_SEARXNG_DIR:-$HOME/.vulcan/searxng}"

if ! command -v docker >/dev/null 2>&1; then
    echo "Docker isn't installed. On Ubuntu: sudo apt install docker.io" >&2
    exit 1
fi
if ! docker info >/dev/null 2>&1; then
    echo "Can't use Docker as $USER. Run: sudo usermod -aG docker \"$USER\", log out and" >&2
    echo "back in, then run this again (or run it with sudo)." >&2
    exit 1
fi

case "${1:-setup}" in
    stop)
        docker stop "$NAME"
        exit 0
        ;;
    remove)
        docker rm -f "$NAME"
        echo "Removed. Its settings stay in $CONFIG_DIR."
        exit 0
        ;;
    setup) ;;
    *)
        echo "Usage: $0 [setup|stop|remove]" >&2
        exit 2
        ;;
esac

mkdir -p "$CONFIG_DIR"
SETTINGS="$CONFIG_DIR/settings.yml"
if [ ! -f "$SETTINGS" ]; then
    # Only what Vulcan needs differs from SearXNG's defaults: a secret key of its own, and the
    # JSON answers Vulcan reads (off by default).
    SECRET="$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
    cat >"$SETTINGS" <<YAML
# SearXNG settings for Vulcan (written by scripts/searxng_setup.sh). Everything not set here
# is SearXNG's default. Keep json in formats: Vulcan reads its results as JSON.
use_default_settings: true
server:
  secret_key: "$SECRET"
  limiter: false
  image_proxy: false
search:
  safe_search: 1
  formats:
    - html
    - json
YAML
    echo "Wrote $SETTINGS"
fi

docker pull "$IMAGE"
docker rm -f "$NAME" >/dev/null 2>&1 || true
# GRANIAN_HOST: listen on IPv4 inside the container (its default, "::", fails where IPv6 is
# off). Only 127.0.0.1 on this computer can reach it either way.
docker run -d --name "$NAME" --restart unless-stopped \
    -p "127.0.0.1:$PORT:8080" \
    -e GRANIAN_HOST=0.0.0.0 \
    -v "$CONFIG_DIR:/etc/searxng" \
    "$IMAGE" >/dev/null

echo -n "Waiting for SearXNG"
for _ in $(seq 1 30); do
    if curl -fsS "http://127.0.0.1:$PORT/search?q=vulcan&format=json" >/dev/null 2>&1; then
        echo
        echo "SearXNG is running at http://127.0.0.1:$PORT"
        if [ "$PORT" != 8888 ]; then
            echo "Set HUD Settings > System > SearXNG address to http://127.0.0.1:$PORT"
        fi
        echo "Switch on websearch in the HUD toolbox, then say: search the web for <words>"
        exit 0
    fi
    echo -n "."
    sleep 1
done
echo
echo "SearXNG didn't answer within 30 s. See: docker logs $NAME" >&2
exit 1
