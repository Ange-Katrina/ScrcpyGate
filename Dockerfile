ARG PYTHON_IMAGE=python:3.12-alpine
FROM --platform=$BUILDPLATFORM golang:1.27-alpine AS rtc-build
ARG TARGETARCH
WORKDIR /src/rtc
COPY rtc/go.mod rtc/go.sum ./
RUN go mod download
COPY rtc/*.go rtc/build.sh ./
RUN sh build.sh "$TARGETARCH"
RUN set -eu; \
    mkdir /licenses; \
    cp "$(go env GOROOT)/LICENSE" /licenses/Go; \
    CGO_ENABLED=0 GOOS=linux GOARCH="$TARGETARCH" go list -mod=readonly -deps \
      -f '{{with .Module}}{{if not .Main}}{{.Dir}}{{end}}{{end}}' . > /tmp/modules; \
    modcache=$(go env GOMODCACHE); \
    sort -u /tmp/modules | while read -r dir; do \
      [ -n "$dir" ] || continue; \
      name=$(echo "${dir#"$modcache"/}" | tr / _); \
      cp "$dir/LICENSE" "/licenses/$name"; \
    done

# Generate the public companion on the build host. This command imports only the Go standard library.
WORKDIR /src/server
COPY server/go.mod server/go.sum ./
COPY server/cmd/alas-package/ cmd/alas-package/
COPY server/internal/alas/package.go internal/alas/
COPY server/internal/alas/bundle/ internal/alas/bundle/
RUN GOPROXY=off go run ./cmd/alas-package > /src/alas-runtime.zip

FROM rtc-build AS go-build
RUN go mod download && go mod verify
COPY server/cmd/scrcpygate/ cmd/scrcpygate/
COPY server/internal/ internal/
RUN set -eu; \
    export CGO_ENABLED=0 GOOS=linux GOARCH="$TARGETARCH"; \
    go build -mod=readonly -trimpath -ldflags="-s -w" -o /src/scrcpygate ./cmd/scrcpygate; \
    go list -mod=readonly -deps -f '{{with .Module}}{{if not .Main}}{{.Dir}}{{end}}{{end}}' ./cmd/scrcpygate > /tmp/go-modules; \
    modcache=$(go env GOMODCACHE); \
    mkdir /go-licenses; \
    sort -u /tmp/go-modules | while read -r dir; do \
      [ -n "$dir" ] || continue; \
      name=$(echo "${dir#"$modcache"/}" | tr / _); \
      mkdir "/go-licenses/$name"; \
      cp "$dir"/LICENSE* "/go-licenses/$name/"; \
    done

FROM ${PYTHON_IMAGE} AS gateway
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    WEB_SCRCPY_INTERNAL_BIND=0.0.0.0 \
    WEB_SCRCPY_DATA_DIR=/app/data \
    HOME=/app/data
RUN apk add --no-cache android-tools libstdc++ curl && \
    addgroup -S app && adduser -S -G app app && mkdir /app/data /app/link && chown app:app /app/data /app/link
COPY workers/onepush/requirements.txt workers/onepush/
RUN python -m pip install --no-cache-dir -r workers/onepush/requirements.txt
COPY --from=go-build /src/scrcpygate /app/bin/scrcpygate
COPY --from=go-build /go-licenses/ /app/licenses/server/
COPY --from=rtc-build /src/build/rtc/ /app/bin/
COPY --from=rtc-build /licenses/ /app/licenses/rtc/
COPY --from=rtc-build /src/alas-runtime.zip /app/build/alas-runtime.zip
COPY app/version.py app/__init__.py app/alas_network.py app/alas_response.py app/
COPY app/codec/codec-probe.jar app/codec/
COPY server/cmd/scrcpygate/cli.py app/cli.py
COPY workers/onepush/ workers/onepush/
COPY static/ static/
COPY LICENSE THIRD_PARTY.md VERSION scrcpy-server scrcpy-server-auto-5.1 ./
ARG SCRCPYGATE_VERSION
RUN python -c 'import os; from pathlib import Path; from app.version import validate_version; p = Path("VERSION"); p.write_text(validate_version(os.environ.get("SCRCPYGATE_VERSION") or p.read_text().strip()) + "\n")'
USER app
EXPOSE 5000/tcp 5001/udp
HEALTHCHECK --interval=10s --timeout=5s --start-period=10s --retries=3 \
  CMD ["/app/bin/scrcpygate", "healthcheck"]
ENTRYPOINT ["/app/bin/scrcpygate"]
CMD ["serve"]
