# The display firmware a luxtokens release offers, published as its own image: the app image
# copies it in from the digest its Dockerfile pins (`ARG FIRMWARE_IMAGE`). `make publish-artifact`
# runs `make firmware-release` in a clean copy of the commit, which writes the release firmware as
# d1001/<build>/ into an empty directory; this image is built over that directory alone, scanned,
# pushed as luxtokens-firmware:sha-<commit> and pinned.
FROM scratch
ARG BUILD_VERSION=unknown
ARG BUILD_TIMESTAMP=unknown
ARG BUILD_COMMIT=unknown
LABEL org.opencontainers.image.title="luxtokens-firmware" \
      org.opencontainers.image.description="luxtokens desk display firmware (D1001)" \
      org.opencontainers.image.version="${BUILD_VERSION}" \
      org.opencontainers.image.created="${BUILD_TIMESTAMP}" \
      org.opencontainers.image.revision="${BUILD_COMMIT}" \
      org.opencontainers.image.source="https://github.com/luxardolabs/luxtokens"
COPY d1001 /firmware/d1001
