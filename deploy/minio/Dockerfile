ARG GO_IMAGE=mirror.ccs.tencentyun.com/library/golang:1.27.2-bookworm
ARG PYTHON_IMAGE=python:3.12-slim-bookworm
FROM ${GO_IMAGE} AS builder
ARG MINIO_COMMIT=7aac2a2c5b7c882e68c1ce017d8256be2feea27f
ENV CGO_ENABLED=0 GOMAXPROCS=2 GOMEMLIMIT=2GiB GOTOOLCHAIN=local
ENV GOPROXY=https://goproxy.cn,https://proxy.golang.org,direct
RUN go install -p 2 -trimpath -ldflags="-s -w" github.com/minio/minio@${MINIO_COMMIT}
RUN cp "$(go list -m -f '{{.Dir}}' github.com/minio/minio@${MINIO_COMMIT})/LICENSE" /LICENSE.minio

FROM ${PYTHON_IMAGE}
LABEL org.opencontainers.image.source="https://github.com/minio/minio"
LABEL org.opencontainers.image.revision="7aac2a2c5b7c882e68c1ce017d8256be2feea27f"
RUN python -m pip install --no-cache-dir --index-url https://mirrors.cloud.tencent.com/pypi/simple minio==7.2.20
COPY --from=builder /go/bin/minio /usr/local/bin/minio
COPY --from=builder /LICENSE.minio /usr/share/licenses/minio/LICENSE
RUN mkdir -p /data && chown 10001:10001 /data
USER 10001:10001
EXPOSE 9000 9001
ENTRYPOINT ["/usr/local/bin/minio"]
CMD ["server", "/data", "--console-address", ":9001"]
