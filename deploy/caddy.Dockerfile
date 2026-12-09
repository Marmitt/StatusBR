# Official Caddy image plus the latest Alpine security updates.
# Caddy faces the internet, so it gets patched first.
# checkov:skip=CKV_DOCKER_2:Healthchecks are defined in docker-compose.yml
FROM caddy:2-alpine
RUN apk upgrade --no-cache \
 && addgroup -S caddy \
 && adduser -S -D -H -G caddy caddy \
 && chown -R caddy:caddy /data /config

# Caddy is the only container reachable from the internet, so it runs without
# root. Ports 80/443 are allowed by a sysctl in docker-compose.prod.yml.
USER caddy
