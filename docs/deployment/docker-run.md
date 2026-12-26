# Standalone gateway with docker run

[Deployment guide](guide.md) · [简体中文](docker-run.zh.md)

If the Compose plugin is unavailable, build and run the Go gateway directly from the source root. Use [Compose](guide.md#docker-compose) for the full project to manage service dependencies and the shared token volume.

```sh
docker build -t scrcpygate:local .
docker run -d --name scrcpygate --restart unless-stopped \
  --cap-drop ALL --security-opt no-new-privileges:true \
  -p 127.0.0.1:5000:5000 -v scrcpygate-standalone:/app/data \
  -e SCRCPYGATE_COMPOSE_DEFAULTS=true -e SCRCPYGATE_WS_ONLY=true \
  scrcpygate:local
docker logs --tail 20 scrcpygate
docker exec scrcpygate cat /app/data/initial_admin_password.txt
```

Wait for the container to become healthy, then open [the login page](http://127.0.0.1:5000) as `admin` and change the password. Follow [Connect a device](guide.md#connect-a-device). The gateway runs as the `app` user.

For external access add `-e PUBLIC_BASE_URL=https://gate.example.com` with your own URL before the image name. See the [proxy example](guide.md#security-model).

Before upgrading, stop the container and back up the `scrcpygate-standalone` volume and external keys. Rebuild the image, remove the stopped container with `docker rm scrcpygate`, then repeat the run command with the same volume and settings. Restore the previous image and matching snapshot for rollback.
