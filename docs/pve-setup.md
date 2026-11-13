# Proxmox photo-triage setup

Use this file as context in a later prompt to extend this installation. Never put
passwords, API tokens, or secret-file contents in this document or the manifest.

The managed two-phone workflow is described in [the operating guide](phone-sync.md).
The 2023 selection and its source hashes are recorded in
[`pve-trial-manifest.json`](pve-trial-manifest.json).

## Deployment configuration

The previous LXC 102 was removed after publication of the 2026 review. The
workstation profile retains its original account and storage paths. To create a
replacement, follow the [worker recovery procedure](phone-sync.md#replacing-the-worker).

| Item | Configuration |
| --- | --- |
| Proxmox | `user@server`, `192.168.1.8`, PVE `9.2.21`, kernel `7.0.14-24-pve` |
| Host hardware | Intel i5-7400T, 4 cores, approximately 23 GiB RAM |
| New LXC | **102**, hostname `photo-tirage`, unprivileged Debian 13 |
| Template | `local:vztmpl/debian-13-standard_13.1-2_amd64.tar.zst` |
| Replacement resources | 4 CPU cores, 12 GiB RAM, 1 GiB swap |
| Root disk | `vmdata:vm-102-disk-0`, **1,000 GiB**, thin-provisioned ext4 |
| Additional mounts | None: OS, Docker, media and checkpoints share the root disk |
| LXC features | `nesting=1,keyctl=1` |
| Network | DHCP on `vmbr0`, firewall flag enabled |
| MAC / IPv4 | `BC:24:11:48:AF:CF` / `192.0.2.10` |
| Service account | `photo-tirage`, UID/GID 1000, member of `docker` |
| Repository | `/opt/photo-tirage` |
| Media | `/srv/photos/2023` and `/srv/photos/2026` |
| Runtime data | `/opt/photo-tirage/stacks/<year>` |
| Checkpoints | `/opt/photo-tirage/snapshots/<year>` |
| Private settings | `/opt/photo-tirage/.photo-triage.conf`, owner `photo-tirage`, mode `600` |
| Immich | Pinned to `v3.3.5` |
| Docker Engine / Compose | `29.9.2` / `v5.6.1`, official Docker Debian repository |
| Year URLs | <http://192.0.2.10:2023> and <http://192.0.2.10:2026> |
| Shared login | `admin@local` / `admin` for a new database unless configured otherwise |

The IPv4 address is a DHCP lease. Reserve it on the router using the MAC above
before relying on it permanently. If it changes, update `PHOTO_TRIAGE_WEB_HOST`
in the private settings and this document. The listener uses `0.0.0.0` and the
year number as its port; internal automation still connects to localhost.

Photo Triage Docker stacks use `restart: "no"`; start a year manually after an
LXC, host, or Docker restart.

**Browser session limitation:** cookies are shared across ports on the same IP.
Logging into 2026 in the same browser profile replaces the 2023 login cookie.
For simultaneous review, use separate browser profiles/browsers, or one normal
session and one private session. Switching years in one profile may require
logging in again. Separate devices are unaffected. Per-year DNS hostnames are a
possible future improvement; they have not been configured here.

### Existing resources preserved

- **LXC 100 (`immich`)**: unprivileged Debian, 4 cores, 12,000 MiB RAM, 512 MiB
  swap, 20 GiB root disk, and `vmdata:vm-100-disk-1` (1,000 GiB) at `/srv/immich`.
  Its containers, mounts, configuration, and data must remain untouched.
  Its LAN address is `192.168.1.20`; `/api/server/ping` on port 2283 returned
  `pong` after this deployment. The SHA-256 of `pct config 100` was unchanged:
  `3b353e08f90a2e8ded1b0977b92e6563bbaada92ad40c2b6db0f21a3e9aa4aa4`.
- **LXC 101 (`testvm`)**: stopped; not reused or changed.
- The active `vmdata` pool is on the 4 TB Samsung 870 QVO SSD. It had about
  3.0 TiB physically free before this deployment. The new thin disk consumes
  physical blocks as written; its size is not a reservation of 1,000 GiB.
- The 512 GB NVMe has an empty approximately 349 GiB thin pool, but `local-lvm`
  is disabled. It was not enabled or used for this deployment.
- The 2 TB WD SSD `/dev/sdb1` contains existing `vzdump` and `snaps` directories.
  It is unmounted, configured at `/mnt/backup` with `noauto`, and has about
  416 GiB available after filesystem reservations. It was not mounted or changed.
- The `/var/lib/vmdata` fstab entry also has `noauto`. Do not mount the
  `/dev/vmdata/vmdata` thin-pool device as an ordinary filesystem.

## Management and credentials

From the workstation:

```sh
ssh -F /dev/null user@server
```

The local `-F /dev/null` bypasses a permissions problem in the workstation's
system SSH configuration. Proxmox authentication is available in the workstation's
`~/.pve-pw`; never copy its contents into a prompt, this repository or the LXC.

On Proxmox, enter the service account in LXC 102:

```sh
pct enter 102
su - photo-tirage
cd /opt/photo-tirage
```

To retrieve the browser password privately from that terminal:

```sh
source .photo-triage.conf
printf '%s\n' "$PHOTO_TRIAGE_ADMIN_PASSWORD"
```

The launcher loads `.photo-triage.conf` automatically. It is trusted shell
configuration and ignored by Git. Updating that file alone does not change an
existing Immich account: change the password in **both** year instances and
update the file to match. All reviewers share decisions and administrative access.

Run managed operations from the workstation, using the commands in the
[phone sync guide](phone-sync.md#normal-operation). The worker refuses direct
Start and Finish commands for managed years. Read-only worker inspection is
available from Proxmox:

```sh
pct exec 102 -- runuser -l photo-tirage -c '/opt/photo-tirage/photo-triage.sh status 2026'
```

Use a login invocation (`runuser -l`) so commands do not inherit inaccessible
`/root` as their working directory.

## Managed two-phone rollout

On November 5, 2026, the validated managed-source coordinator was deployed to
`/opt/photo-tirage` in LXC 102 and enabled on the workstation. The workstation's
private `.photo-triage-sync.json` names the User1 and User2 Samsung folders,
publishes to `/srv/media/sync`, and stores durable state under
`/srv/media/photo-tirage/source-sync`. Its private `.photo-triage.conf` selects
that profile. ExifTool 13.25 is installed unprivileged under the checkout's ignored
`.local-tools/exiftool/` directory; no system package was installed.

The 2026 working copy was published to the shared archive and its rejected
files were preserved under `2026/.deleted/`. The worker was stopped after
publication and subsequently removed. Recreate it from the archive and
preserved sync state before starting another review.

The workstation profile uses `UTC` for timestamp year boundaries.
See [Managed phone imports](phone-sync.md) for commands, conflict handling and
recovery.

## Backups and resource checks

No external backup schedule has been created. All checkpoints share the same
root disk and physical SSD as the originals. The workstation still holds an
independent source copy. Arrange and test off-host backups before expanding usage;
check the existing backup disk's contents and capacity before using it.

Useful resource checks on Proxmox:

```sh
pct config 102
pct exec 102 -- df -hT /
pct exec 102 -- free -h
pct exec 102 -- docker stats --no-stream
pvesm status
lvs -o lv_name,lv_size,data_percent,metadata_percent vmdata
pct status 100
```

Docker inside LXC remains an advanced deployment; Immich recommends a VM if
compatibility issues arise. Avoid simultaneous heavy imports on both year stacks
because this host has four CPU cores shared with the existing service.

References: [Docker on Debian](https://docs.docker.com/engine/install/debian/),
[Immich requirements](https://docs.immich.app/install/requirements/).
