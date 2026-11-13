# Proxmox worker setup

The managed profile identifies the Proxmox host and worker. The current profile targets `user@server`, container **102**, user `photo-triage`, application directory `/opt/photo-tirage`, and working root `/srv/photos`. The expected LAN address is `192.0.2.10`; reserve it for MAC `BC:24:11:48:AF:CF` if clients depend on that address.

The guide's **Manage the installation → Recreate remote worker** action requires the ID to be free and never destroys an existing container. It checks available resources before creating an unprivileged Debian 13 LXC using `local:vztmpl/debian-13-standard_13.1-2_amd64.tar.zst`, **4 CPUs**, **12 GiB RAM**, 1 GiB swap, a 1 TiB `vmdata` disk, nesting and keyctl, and DHCP on `vmbr0` with the configured MAC. It installs Docker and Compose, deploys the Python application, and restores selected published years after checking the archive and pending transactions. Copies include `.deleted/` and XMP sidecars and are verified before publication. Restored year stacks remain stopped.

The worker runs the shared review independently of the laptop. Its Immich listener is available on the LAN; a detached systemd service controls the temporary synchronization pause and restart. The default new-database credentials are `admin@local` / `admin`. Change the password in Immich and update `/opt/photo-tirage/.photo-triage.toml` on the worker to match; protect the file with mode `600`. The password is shared by participants using that account.

Run ordinary review operations from the workstation using `./photo-triage`. Keep the workstation archive, private profile and state directory available during recovery. A failed creation leaves the container for inspection; it must be removed separately before retrying. Existing Proxmox containers and storage are not part of the replacement action.

See [Phone sources and synchronization](phone-sync.md) for the profile and recovery workflow. Immich cookies are shared across ports on a single hostname; use separate browser profiles when reviewing different years simultaneously.
