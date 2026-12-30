# The off-site backup of production's database (scripts/backup.sh, docs/HOSTING.md): a service of its
# own beside the database, in compose.yml's `backup` profile.
#
# The image the database service runs, to the letter: its pg_dump and its server are the database's.
FROM timescale/timescaledb:2.32.2-pg18 AS production
ARG OS_UPGRADE_DATE
RUN apk upgrade --no-cache && apk add --no-cache age aws-cli
# The database's helpers, which its own entrypoint uses and nothing here does: Go programs whose
# libraries the base image does not keep patched.
RUN rm /usr/local/bin/gosu /usr/local/bin/timescaledb-tune /usr/local/bin/timescaledb-parallel-copy
COPY --chmod=0555 scripts/backup.sh /usr/local/bin/backup.sh
# A named volume mounted here takes this owner: the image's own postgres user.
RUN mkdir -m 0700 /backups && chown postgres:postgres /backups
ARG BUILD_VERSION= BUILD_COMMIT= BUILD_TIMESTAMP=
LABEL org.opencontainers.image.version="$BUILD_VERSION" \
      org.opencontainers.image.revision="$BUILD_COMMIT" \
      org.opencontainers.image.created="$BUILD_TIMESTAMP" \
      org.opencontainers.image.source="https://github.com/luxardolabs/luxtokens" \
      org.opencontainers.image.title="luxtokens-backup"
USER postgres
ENTRYPOINT ["/usr/local/bin/backup.sh"]
CMD ["run"]
