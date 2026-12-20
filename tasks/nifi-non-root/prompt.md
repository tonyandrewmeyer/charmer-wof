Make this charm and its workload run without root.

- Juju must run the charm itself as a non-root user.
- The `nifi` workload container, Pebble and NiFi both, must run as the NiFi rock's non-root user: `_daemon_`, with uid and gid 584792. The rock the charm deploys (`ghcr.io/canonical/nifi-rocks/nifi:2.10`) now has that user, and it owns `/opt/nifi`, `/var/log/nifi` and `/var/lib/nifi` in the image. The charm still assumes the rock's older `ubuntu` user (uid and gid 1000).
- Nothing the charm does in the container may need root: every file and directory it creates there, and every command it runs there, must work as that user. Juju mounts the storage volumes so that the workload user can write to them.
- Keep the existing unit tests passing (update the ones that assume the old user), and add unit tests for the new behaviour.
- Run the linters and fix anything they report.

Follow the charm's existing structure and conventions. Work in this directory. Do not ask questions; make reasonable decisions and finish the task.
