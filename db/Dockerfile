# Official Postgres image plus the latest Alpine security updates.
# checkov:skip=CKV_DOCKER_2:Healthchecks are defined in docker-compose.yml
FROM postgres:17-alpine

# The image normally starts as root and uses gosu to switch to the postgres
# user. gosu is built with an old Go version and carries known CVEs. Starting
# as postgres directly means gosu never runs, so it is removed, and the
# database container never runs as root.
RUN apk upgrade --no-cache \
 && rm -f /usr/local/bin/gosu

USER postgres
