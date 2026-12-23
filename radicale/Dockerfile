# Radicale (CalDAV) of calendar.raoulrondinella.dev: the official image at a fixed version and digest, plus the
# authentication plugin of this repo (one app password per device) and the configuration. The data is a bind mount on
# /var/lib/radicale/collections, the keys folder on /run/calendar (keys and sharing.csv, from the stack calendar of
# ferraglia).
# To update: CHANGELOG of every version in between (https://github.com/Kozea/Radicale/blob/master/CHANGELOG.md), then
# the tag and the digest of the multi-arch index here, in a PR (the CI runs the tests against the same version from
# PyPI, requirements-dev.txt).
FROM ghcr.io/kozea/radicale:3.9.4@sha256:4a257f79ff001850d3b1e94943fc303ef22f24807e2f583289c803ca24c29cff
COPY --chown=root:root radicale/calendar_keys.py /opt/calendar/calendar_keys.py
COPY --chown=root:root radicale/config /etc/radicale/config
COPY --chown=root:root radicale/rights /etc/radicale/rights
ENV PYTHONPATH=/opt/calendar PYTHONDONTWRITEBYTECODE=1 CALENDAR_KEYS_FILE=/run/calendar/keys
USER radicale
EXPOSE 5232
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD /app/bin/python -c "import urllib.request,sys;r=urllib.request.Request('http://127.0.0.1:5232/',method='OPTIONS');sys.exit(0 if urllib.request.urlopen(r,timeout=4).status==200 else 1)"
ENTRYPOINT ["/app/bin/python", "/app/bin/radicale"]
CMD ["--config", "/etc/radicale/config"]
