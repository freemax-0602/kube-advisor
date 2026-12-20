ARG BASE_IMAGE
FROM ${BASE_IMAGE}
COPY rabbitmq.conf /etc/rabbitmq/conf.d/50-pilot.conf
COPY enabled_plugins /etc/rabbitmq/enabled_plugins
USER rabbitmq
HEALTHCHECK --interval=30s --timeout=12s --start-period=60s --retries=5 CMD ["rabbitmq-diagnostics", "-q", "check_running"]
