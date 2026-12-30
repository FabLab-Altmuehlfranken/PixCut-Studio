# Kiosk setup with Ansible

Turns a plain Debian installation into a PixCut Studio kiosk. The app itself comes from the
Debian packages (see the main README):

- adds the PixCut Studio package repository and installs `pixcut-studio-kiosk`, or `pixcut-studio` alone for a
  server without a screen
- writes `/etc/pixcut-studio/config.json` from your inventory
- lets `unattended-upgrades` install Debian security updates and new PixCut Studio releases. A running
  print always finishes before the server restarts.
- optionally: mDNS (`<hostname>.local`), a firewall, a short boot menu, the time zone, GPU firmware

Tested against Debian 13 (trixie) netinst. The packages are built for trixie only.

## 1. Install Debian

Use the netinst image and follow the normal installer. Expert mode is fine. In *Software
selection* (tasksel), untick everything except **SSH server**. No desktop is needed.

Then note the IP address, or the host name if your network resolves it.

- **If you set a root password** during the install, Debian does not install `sudo`. Set
  `ansible_become_method: su` in the inventory and run the playbook with `-K`, which asks for the
  root password.
- **If you left the root password empty,** the installer gives your user `sudo`. Use `-K` if
  `sudo` asks for a password.

The host needs internet access for the Debian mirror and the PixCut Studio repository.

## 2. On the control machine

You need Ansible (core 2.15 or newer). Nothing is built here.

```sh
cd deploy/ansible
cp inventory.example.yml inventory.yml     # set ansible_host / ansible_user
ssh-copy-id fablab@192.168.0.42            # optional, saves typing the password
ansible-playbook site.yml -K               # add -k if you log in with a password
```

The screen switches to the app at the end of the run. Plug in the printer, open the *Staff* tab
at the kiosk and choose the staff PIN. Phones and laptops reach the app at
`http://<host>:8000/` (or `http://<hostname>.local:8000/`).

Updates arrive by themselves. Run the playbook again after you change settings in the inventory.
Git ignores your inventory (`inventory*`, `host_vars/`, `group_vars/`), so keep your own backup of it.

## Settings

All variables and their defaults are in `roles/pixcut_studio_kiosk/defaults/main.yml`. The useful ones:

| variable | default | meaning |
| --- | --- | --- |
| `pixcut_studio_config` | `{}` | server config keys (see `pixcut-studio serve --print-config`), merged over the defaults: e.g. `printer_backend: simulator` for a test without a printer, `cpu_workers: 2` on a small machine |
| `pixcut_studio_auto_update` | `true` | `unattended-upgrades` installs new PixCut Studio releases |
| `pixcut_studio_deb_files` | `[]` | local `.deb` files (paths on the control machine) to install instead of the repository, e.g. for testing a build |
| `pixcut_studio_gpu_packages` | `[]` | GPU firmware, e.g. `[firmware-misc-nonfree]` for Intel (needs `non-free-firmware` in the apt sources, which the Debian 12+ installer adds) |
| `pixcut_studio_kiosk_enabled` | `true` | `false` = server only, no local display |
| `pixcut_studio_kiosk_url` | `""` | let the kiosk display open another address than the local server |
| `pixcut_studio_mdns` | `true` | `avahi` announces `<hostname>.local` |
| `pixcut_studio_unattended_upgrades` | `true` | Debian security updates install daily |
| `pixcut_studio_firewall` | `false` | nftables: only ssh, mDNS and the app port come in |
| `pixcut_studio_fast_boot` | `true` | 1 s GRUB menu, quiet kernel |
| `pixcut_studio_timezone` | `""` | e.g. `Europe/Berlin` |

## Day-to-day

- Logs: `journalctl -u pixcut-studio` (server) and `journalctl -u pixcut-studio-kiosk` (display).
- Restart the display: `systemctl restart pixcut-studio-kiosk`.
- Go back to a version: see *Rollback* in the main README.
- Coming from 0.2.0 or older (`pixcut_*` variables): rename the group and the variables in your
  inventory to `pixcut_studio_*` and run the playbook. Data and settings are taken over.
- A login prompt is still on the other consoles (Ctrl+Alt+F2), and on ssh.
- Data (images, drafts, jobs, settings) is in `/var/lib/pixcut-studio`. Back up that directory.
