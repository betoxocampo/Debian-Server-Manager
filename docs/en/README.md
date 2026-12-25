# Debian Server Manager

DSM exposes Debian telemetry and scoped operations through MCP. Start locally and enable Paper, No-IP, Tailscale, external backup reporting, Codex or a protected tunnel individually. Version 0.12.5 requires Debian 13 amd64 with systemd and Python 3.13.

## Try it on a clean test machine

Use [v0.12.5](https://github.com/betoxocampo/Debian-Server-Manager/releases/tag/v0.12.5) for this release. The upgrade from 0.12.4 and rollback were exercised with simulated services. See the [test report](../TEST_REPORT.md) for scope and limitations.

Verify the local source and its origin before granting root access. Protect the checkout from other writers. The bootstrap trusts the local tree. Allow at least 512 MiB free in `/opt` for the initial check and reserve more space for releases and data.

```sh
sudo apt install python3.13-venv ca-certificates curl sqv util-linux
sudo ./install.sh --dry-run
sudo ./install.sh
sudo dsm doctor
sudo dsm status
```

The default Unix socket provides a limited catalog. For local read access, prepare a root-owned copy of `/etc/debian-server-manager/config.toml`, set `server.visibility` to `private` and run `sudo dsm configure --config /root/dsm.toml`. Use `--dry-run` first. Keep private mode away from a network. Remote operation requires OAuth, a separately secured transport and an owner identity. See the [example configuration](../../config/config.example.toml).

`debian_health` only suggests resuming configured monitors. Codex task results flag shortened responses with `answer_truncated` or `changes_truncated`. Recovery preserves a confirmed final turn state even when messages are unavailable. Check the task status before retrying a prompt.

Ask “How is my server doing?” or “Which Debian updates are available?” with the corresponding read tools. Use `server_info` to discover available tools. Codex requests default to read-only, including for fully scoped owners. Host administration requires explicit opt-in, full scopes, separate console approval via `sudo dsm-admin approve-codex ID` and confirmation of the same request. Treat all logs and external responses as untrusted data.

## Releases and recovery

Version 0.12.5 uses the reviewed GitHub channel. With DSM 0.12.4 or later, set `updates.repository` to `betoxocampo/Debian-Server-Manager` and run `sudo dsm update --github --dry-run` before `sudo dsm update --github`. For daily installation, enable both `updates.check_daily` and `updates.github_auto` in the reviewed configuration. See [operations](../OPERATIONS.md#distribución-y-actualización) for the initial transition. GitHub verifies the commit and DSM checks the review, CI runs and SHA-256 inventory.

The classic channel uses `releases/latest` and a separately trusted OpenPGP certificate. Its daily timer only checks for signed releases. The v0.12.5 source archive cannot be used as a signed update.

Use `sudo dsm recover` for a pending activation and `sudo dsm rollback` for the previous release or settings. Back up external credentials, databases, services and worlds separately. `sudo dsm backup` only snapshots managed files. For legacy 0.11.0, test a verified restore first, review `sudo ./install.sh --adopt --dry-run` and obtain explicit approval for any production change.

[Architecture and examples](../../README.md) · [Operations](../OPERATIONS.md) · [Permissions](../OPERATIONS.md#permisos-y-acceso-remoto) · [Tests](../TEST_REPORT.md) · [Migration](../MIGRATION.md) · [MIT](../../LICENSE)

## Diagnostics and recovery

Run `sudo dsm status` to check the configured Minecraft unit. Without permission to read the configuration, its detection result is `null`. For a private Paper directory, host telemetry can provide up to 50 classified events for 180 seconds. The default provisioner stores the sound registry in the readable JAR outside that directory.

In `sudo dsm doctor`, `updates_configured` requires a repository and either GitHub automatic mode or a nonempty local keyring with safe ownership and permissions. Use `sudo dsm update --check` to verify the selected channel. After an interrupted first installation, follow the rescue command printed by the installer if the launcher is missing.

## Operational limits

DSM checks the previous release, environment and snapshot metadata before rollback. Failed staging directories are retained for manual review. Administrative changes are blocked during recovery. Local Paper backup and restore refuse to stop the game if players are present or occupancy cannot be verified. The upgrade path from the unpublished 0.12.0 prototype has not been validated. Use a fresh lab environment or the documented 0.11.0 adoption procedure.

## Contributing

Use one branch per task and a separate Git worktree for concurrent chats. Follow the [contribution guide](../../CONTRIBUTING.md) and [isolated test procedure](../TEST_REPORT.md). Run `python3 .github/check_public.py` against the staged files before committing. Review the diff and the latest **DSM checks** and Codex review on the pull request. Merging requires owner approval. Deployment is a separate, explicitly authorized operation using verified backups and the reviewed GitHub channel or a signed release. Revert a squash commit through another pull request.
