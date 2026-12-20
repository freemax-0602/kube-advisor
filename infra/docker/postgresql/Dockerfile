ARG BASE_IMAGE
FROM ${BASE_IMAGE}
COPY postgresql.conf pg_hba.conf /etc/postgresql/
USER postgres
HEALTHCHECK --interval=15s --timeout=5s --start-period=45s --retries=6 CMD ["pg_isready", "-h", "127.0.0.1", "-U", "postgres"]
CMD ["postgres", "-c", "config_file=/etc/postgresql/postgresql.conf"]
