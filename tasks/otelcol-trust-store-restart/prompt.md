Fix this bug report:

> **otelcol keeps running without our CA after a container restart**
>
> We relate this charm to a CA over `receive-ca-cert`, so that otelcol trusts it when it exports over TLS. Usually that works: when the CA changes, or the workload container restarts, otelcol picks the CA up again on its own.
>
> But sometimes it doesn't. We've seen it twice. Once, the `otelcol` container was OOMKilled and restarted while the charm was blocked on a bad `global_scrape_interval` value. Another time the container restarted and the hook that ran next failed with an error part-way through, and Juju retried it. Both times the unit went active again once the config was fixed or the retried hook succeeded, but every TLS export failed with `x509: certificate signed by unknown authority`. Nothing the charm did afterwards fixed it (update-status, config changes); it took a manual `pebble restart otelcol` in the container.
>
> Expected: once the charm has rebuilt the container's trust store, the otelcol process that's running when the charm is active has loaded it, however the hook that rebuilt it ended. otelcol shouldn't be restarted when nothing has changed, though, or on its first start.

- Keep the existing unit tests passing, and add unit tests that reproduce the bug.
- Run the linters and fix anything they report.

Follow the charm's existing structure and conventions. Work in this directory. Do not ask questions; make reasonable decisions and finish the task.
