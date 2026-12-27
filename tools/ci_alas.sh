#!/bin/sh
# Verify a clean, offline boot and reuse the same data after replacing the container.
set -eu
image=${1:?expected ALAS image}
name="sg-alas-check-$$"
volume="$name-data"

# Only the disposable container and its own volume are removed.
cleanup() {
    docker rm -f "$name" >/dev/null 2>&1 || :
    docker volume rm "$volume" >/dev/null
}

# The WebUI must start without GitHub, a live emulator, or external services.
boot() {
    docker run -d --pull never --network none --name "$name" -v "$volume:/data" "$image" >/dev/null
    for i in $(seq 1 60); do
        if docker exec "$name" curl -fsS -o /dev/null http://127.0.0.1:22267/ 2>/dev/null; then
            return 0
        fi
        sleep 1
    done
    docker logs "$name"
    return 1
}

docker volume create "$volume" >/dev/null
trap cleanup EXIT
boot
docker exec "$name" sh -ec '
    grep -q "redroid:5555" config/alas.json
    grep -q "Run: null" config/deploy.yaml
    sed -i "s/redroid:5555/other:5555/" config/alas.json
    sed -i "s/Password: null/Password: 001234/" config/deploy.yaml
'
docker rm -f "$name" >/dev/null
boot
docker exec "$name" sh -ec '
    grep -q "other:5555" config/alas.json
    grep -q "Password: 001234" config/deploy.yaml
'
