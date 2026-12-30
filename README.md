# PixCut Studio

A Linux sticker studio for the **Liene PixCut S1** and **Cricut StickerPix Print+Cut** photo/sticker
printers with built-in cutter, made for a shared kiosk (e.g. at a FabLab): several people lay out
sticker sheets at the same time — at the kiosk or from their own phone or laptop — and staff
approve every print before it runs (configurable). Several printers can share the queue.

The USB protocol code (`src/pixcut_studio/printer/`) is taken from the MIT-licensed
reference implementation (`src/pixcut_studio/printer/LICENSE.reference`) by Dan Browder / Art Hax LLC; see
`docs/pixcut-usb-protocol.md`. Everything else is new.

> **Status:** printing and cutting are validated on real printers; automated tests run against a
> simulated one. With a new kind of sticker material, set its knife pressure in *Staff → Printers* and
> try it on a test sheet first.

## Features

**Images**
- Upload PNG, JPEG, WebP, GIF, BMP, TIFF and **SVG** from the browser (drag & drop or button),
  or import them from a **USB stick** at the kiosk.
- Library with folders, search, rename, move, duplicate, download and delete (with a warning
  when a draft still uses the image). Identical uploads are de-duplicated.
- **Background removal** per image: automatic (uses transparency, or removes a plain border
  colour), *transparency*, *keep all*, or a **magic wand** with tolerance, edge softness,
  "connected only", and click-to-remove / click-to-keep points, all with a live preview.

**Cutlines**
- Smooth die-cut style outlines by default: round, never wavy, and never closer to the artwork
  than the chosen border. Presets *Tight / Smooth / Very smooth*, plus sliders for border,
  rounding and smoothing.
- **Merging** (per image, on by default): parts of an image closer than *merge gap* (e.g. the
  letters of a word) become one sticker, joined by smooth bridges if needed.
- Other shapes: convex hull, rounded rectangle, circle, photo frame (with corner radius), no cut.
  Staff choose the default shape for new images.
- Optional coloured border (e.g. white) printed around the artwork.
- **SVG cutlines:** an SVG's own cut layer is used as the cutline when present — any element
  whose id/class/layer name contains *cut*, *contour* or *outline* (e.g. `CutContour`), or a
  stroke of `#ff00ff`. A separate cutline SVG can also be attached to a raster image.

**Sheet layout**
- Place, drag, scale (any size, aspect locked), rotate (15° snap, Shift for free), flip, lock,
  duplicate, undo/redo, zoom and pan. Numeric position, size and rotation in the inspector.
- Live checks: **overlapping or too-close cutlines are warned about**, stickers outside the cut
  area are errors.
- **Auto-arrange** for densest packing (no rotation, 90° steps, or 15° steps), and
  **Fill sheet** with as many copies as fit (round-robin over the selected images).
- Sticker sheet 4×7" (print + cut) and photo paper 4×6" (print only), print preview with
  cutlines.

**Drafts**
- Every sheet is saved automatically as a draft (with conflict detection when two people edit
  the same draft). Drafts can be opened, copied, deleted, and **exported/imported** as a
  `.pixcut` file containing the images and their settings.

**Languages**
- English and German, switched in the top bar. The choice is remembered per browser; the first
  visit follows the browser's language.

**Print queue and approval**
- Anybody can send a sheet to the printer. A job then waits for staff approval (configurable).
- Staff see the print image, the cut paths **re-drawn from the actual cut file**, and the job's
  check report, then approve or reject with a reason. Failed jobs can be retried.
- Every cut file is validated against a strict whitelist before approval *and* again right
  before printing: only known commands, knife pressure within limits, all points inside the
  sheet margin, path/point/length limits. Uploaded or crafted files cannot inject printer
  commands.
- The submitter sees a notification in the UI when the job is approved, rejected, printed or failed.
- Staff settings: knife pressure limit, perforated "pop-out" cuts (cuts through the backing),
  sheet-edge margin, bleed, defaults (sticker size, gap, cutline shape), approval, visibility,
  staff access, PIN.

**Several printers**
- Plug any number of printers into the kiosk by USB; each appears by itself. They share one queue
  and print at the same time. Staff set each one up in *Staff → Printers*:
  - **Priority:** a job goes to the ready printer with the highest number. If that one is busy,
    switched off or has other paper, the job goes to the next one. Printers with the same priority
    take turns.
  - **Loaded paper:** a printer only gets jobs for its paper. The PixCut S1 does not reliably report
    what is loaded, so choose it here and change it when you load another paper. *Detect
    automatically* uses what the printer reports, and sends every job if it reports nothing usable.
  - **Loaded material:** a printer only gets sheets made for this material.
  - **Takes jobs:** untick it to pause a printer, e.g. to change the ribbon.
- A job that no printer can take waits, says why, and lets the jobs behind it pass. It prints as soon
  as a suitable printer is ready.
- Printers are recognised by their USB serial number. One without a serial number is recognised by
  the USB port, so keep it on the same port, or it counts as a new printer.

**Materials**
- People choose the material first in the sheet settings. The job goes to a printer that has it loaded,
  or waits until staff load it.
- Each material has a knife pressure for the kiss cut and one for the perforation, set in *Staff →
  Printers*. Built in are *Vinyl (standard)* (42, the official app's value for the regular sheets) and
  *Thin vinyl (Oracal 651)* (35, a starting point to test). Staff can change and reset these, and add
  their own.
- *Always offer* lets people choose a material that is not loaded; otherwise it only shows up while a
  printer has it.
- The pressure is filled in when the print starts, so a change also applies to jobs already waiting.

## Access and visibility settings

Staff change these in *Staff → Settings*; they apply at once. The defaults are the strictest
choice for a public space, except that the kiosk itself is trusted.

| setting | choices (default first) |
| --- | --- |
| Staff must approve | every job · only jobs from other devices · nothing |
| New images are visible to | everyone if added at the kiosk, else only their browser · everyone · only their browser |
| Drafts are visible to | the browser that made them · everyone, who can also change and delete them |
| Names and previews in the print queue | submitter and staff · everyone (notes and rejection reasons stay private) |
| Kiosk shows everyone's private things without a staff login | on · off (then only while staff are logged in there) |
| Staff can log in from | the kiosk · the kiosk and listed addresses/networks · any device |
| Staff logout without activity | 3 minutes (1–60) |
| Default cutline shape | follow artwork · convex hull · rounded rectangle · circle · image frame · don't cut |

- Image visibility and the default cutline shape apply to images added from then on. Existing
  images keep what they have.
- The first PIN is always chosen at the kiosk, and USB import stays there.
- Choosing a wider staff access does not make those devices a kiosk: they need the PIN for
  everything. `admin_hosts` in the config file does make a device a kiosk, without a PIN for
  images and drafts, so use it only for the kiosk machine itself.

## Security model

This describes the default settings; see above for what staff can change.

- The server listens on the LAN so phones and laptops can prepare sheets. Anyone who can reach
  it can upload images, prepare drafts and submit jobs. There are no user accounts.
- **Ownership is per browser, not per name.** Each browser gets a random secret key in an
  `HttpOnly` cookie, and that key owns its uploads, drafts and jobs. The display name is
  generated at random on the first visit, can be changed any time, and is only a label:
  typing someone else's name gives no access to their things.
- **Private and shared images.** Images uploaded from another device are private to that
  browser. Images uploaded at the kiosk (an *admin host*, see below) or imported from USB are
  shared with everyone. Shared images can only be changed at the kiosk; others get "make my
  own copy". At the kiosk, any image can be shared or made private again.
- **Drafts** are visible only to the browser that made them. The kiosk sees all drafts.
- **Names stay with staff.** Other devices never see another browser's name, images, drafts,
  job names, notes or previews. The queue shows other people's jobs only as "Someone else's
  sheet", so you can still see your place in line. Asset and draft ids from other browsers
  answer 404, as if they did not exist. Clearing the browser's cookies loses access to its
  private images and drafts; export a draft to move it to another device.
- **Staff functions** (approve/reject/delete jobs, settings, USB import, raw job files) need
  **both** a connection from an allowed device (default: only an *admin host*, `127.0.0.1`/`::1`,
  i.e. the kiosk itself) **and** the staff PIN. The connection is plain HTTP, so a PIN entered on
  another device can be read on the network: allow that only on a trusted one, with a long PIN.
  The client address is taken from the TCP connection only; `X-Forwarded-For` is ignored, so do not put the server behind a reverse proxy on the same
  machine unless you change `admin_hosts` accordingly.
- The PIN is stored as a PBKDF2 hash. Logins are rate-limited and locked after repeated failures
  (counted together for all devices other than the kiosk).
  Sessions are in memory (`HttpOnly`, `SameSite=Strict` cookies) and end on restart.
- On the first visit to the *Staff* tab at the kiosk, you choose the PIN.
- SVG files are rendered with resvg; entity declarations and external references are
  rejected/stripped.

## Kiosk installation

PixCut Studio ships as two Debian packages (Debian 13 "trixie", amd64), attached to each
[GitHub release](https://github.com/FabLab-Altmuehlfranken/PixCut-Studio/releases) by CI
([`.github/workflows/ci.yml`](.github/workflows/ci.yml)). The files of the latest release are also
a signed apt repository:

- **`pixcut-studio`**: the server, with its own Python environment in `/opt/pixcut-studio/venv`.
  - Creates the `pixcut-studio` user, `/var/lib/pixcut-studio` (data) and `/etc/pixcut-studio/config.json` (settings;
    created once, never overwritten by updates).
  - Runs `pixcut-studio.service`.
  - Adds the printer's udev rule and mounts USB sticks read-only under `/media/usb-<device>`.
- **`pixcut-studio-kiosk`**: the full-screen display.
  - Runs Chromium in the `cage` Wayland compositor on tty1, so no desktop environment is needed.
    The browser restarts by itself if it crashes.
  - Removes the login prompt from tty1. Removing the package gives it back.

On a plain Debian netinst install (only "SSH server" selected), as root:

```sh
apt install curl
mkdir -p /etc/apt/keyrings
curl -fsSL https://github.com/FabLab-Altmuehlfranken/PixCut-Studio/releases/latest/download/pixcut-studio.asc \
  -o /etc/apt/keyrings/pixcut-studio.asc
printf 'Types: deb\nURIs: https://github.com/FabLab-Altmuehlfranken/PixCut-Studio/releases/latest/download\nSuites: ./\nSigned-By: /etc/apt/keyrings/pixcut-studio.asc\n' \
  > /etc/apt/sources.list.d/pixcut-studio.sources
apt update && apt install pixcut-studio-kiosk      # or just "pixcut-studio" for a server without a screen
```

Or let [`deploy/ansible/`](deploy/ansible/README.md) do that. It also sets up automatic
updates, mDNS, a firewall, the time zone and GPU firmware.

- **Updates:** a new release installs like any Debian update (`apt upgrade`, or
  `unattended-upgrades` once it is told to trust the repository; the playbook does that).
- **Running prints:** the server never stops in the middle of a print. An update, reboot or
  `systemctl stop` waits for the running sheet to finish, for up to `shutdown_print_wait_s`
  (15 min).
- **Rollback:** the apt repository only offers the latest release. Download the older `.deb` files
  from the releases page and run `apt install --allow-downgrades ./pixcut-studio*.deb`.

**Upgrading from 0.2.0 or older** (packages `pixcut` and `pixcut-kiosk`, from the old repository):
add the new repository as above, delete `/etc/apt/sources.list.d/pixcut.sources`, and install
`pixcut-studio-kiosk` (or `pixcut-studio`). It replaces the old packages and takes over
`/etc/pixcut/config.json` and the data in `/var/lib/pixcut`. The Ansible playbook does all of it;
its inventory group is now `pixcut_studio_kiosks` and its variables start with `pixcut_studio_`.
Renamed along with them: the command (`pixcut-studio`), the services, the system users, and
`PIXCUT_URL` (`PIXCUT_STUDIO_URL`). The `.pixcut` draft files stay compatible.

### Releases

Only a `vX.Y.Z` tag publishes. Pushes to `main` and pull requests build the packages in CI and keep
them as a workflow artifact. Before a release, set the version in `pyproject.toml`,
`src/pixcut_studio/__init__.py` and `frontend/package.json`.

The release job signs the apt repository with the secret `APT_SIGNING_KEY` of the GitHub environment
`release`, and fails without it. To create the key once (keep a backup: kiosks only trust this key):

```sh
export GNUPGHOME=$(mktemp -d)
gpg --batch --passphrase '' --quick-gen-key 'PixCut Studio packages' ed25519 sign never
gpg --armor --export-secret-keys      # paste into Settings → Environments → release → Environment secrets
```

To keep the key away from branches and pull requests:

- Store it only as a *secret* of the environment, not as a variable or a repository secret.
- In the environment, allow only tags matching `v*` to deploy, and require a reviewer.
- Add a tag ruleset for `v*` that lets only repository admins create, update or delete those tags.

**Building the packages by hand** (as CI does; needs Node.js and podman or docker):

```sh
(cd frontend && npm ci && npm run build)
mkdir -p dist
podman run --rm -v "$PWD:/src:ro,Z" -v "$PWD/dist:/out:Z" docker.io/library/debian:trixie \
  sh -c 'cp -a /src /build && /build/packaging/debian/build.sh 0.3.0 /out'
```

Hardware: an x86 mini-PC (e.g. Dell OptiPlex) is the intended kiosk. A 1 GiB Raspberry Pi can
run the server (`cpu_workers: 2`), but has no package yet (amd64 only) and is tight for Chromium.

Useful config keys (`pixcut-studio serve --print-config` prints all of them):

| key | meaning |
| --- | --- |
| `host`, `port` | bind address; `0.0.0.0` lets other devices on the LAN in |
| `admin_hosts` | addresses/CIDRs that count as the kiosk (default: the machine itself). For staff logins from more devices use the *Staff access* setting instead |
| `printer_backend` | `usb` or `simulator` (`simulator_print_s`: how long a simulated print takes; `simulator_printers`: how many there are) |
| `shutdown_print_wait_s` | on stop/update/reboot, how long a running print may finish first (default 900 s; the systemd unit allows 17 min) |
| `removable_roots`, `removable_require_mount` | where USB sticks show up |
| `max_upload_mb` | per-file upload limit |
| `cpu_workers` | how many heavy computations (cutlines, previews, auto-arrange, print rendering) run at once; the rest wait in line, first come first served. Default: CPU cores − 1, so one core stays free for the kiosk browser. Use `2` on a 1 GiB Pi to also cap memory use |
| `run_log_dir` | write USB protocol logs of every print here (debugging) |
| `source_url` | shown under *About* (click the app name). If you run a changed version for others, the AGPL requires this to point at your version's source code |

## Command line

```sh
pixcut-studio serve [--config FILE] [--host H] [--port P] [--data-dir D] [--simulate] [--admin-host ADDR]
pixcut-studio printer {scan,probe,query,send,job,convert} ...   # low-level tools from the reference
```

## Development

The repository lives in a synced folder, so keep the virtualenv and `node_modules` outside it:

```sh
python3.12 -m venv /tmp/pixcut-studio-dev/venv
/tmp/pixcut-studio-dev/venv/bin/pip install -e '.[dev]'
/tmp/pixcut-studio-dev/venv/bin/python -m pytest -q tests

cd frontend
mkdir -p /tmp/pixcut-studio-dev/fe && cp package*.json /tmp/pixcut-studio-dev/fe/ && (cd /tmp/pixcut-studio-dev/fe && npm ci)
ln -s /tmp/pixcut-studio-dev/fe/node_modules node_modules
npm run check
npm run build          # writes src/pixcut_studio/server/static/ (needed before `pip install`)
npm run dev            # Vite dev server on :5173, proxies /api to :8000

/tmp/pixcut-studio-dev/venv/bin/pixcut-studio serve --simulate --data-dir /tmp/pixcut-studio-dev/data
```

### Layout

```
src/pixcut_studio/
  printer/     USB transport, framing, job orchestration (from the reference), backends, printer pool
  geometry/    media, image loading + background removal, cutlines, SVG import, PLT encode/validate, nesting
  sheet.py     sheet checks, rendering of print JPEG + cut file
  arrange.py   auto-arrange / fill
  library.py   image library + processing caches     drafts.py  drafts, export/import
  jobs.py      approval queue, one print per printer db.py      SQLite
  server/      FastAPI app, staff auth               cli.py     `pixcut-studio` command
  access.py    who may see/change what               cpu.py     shared CPU limit (slots, parallel map)
frontend/      Svelte 5 + TypeScript UI (src/lib/i18n.svelte.ts: languages; de.ts, de.server.json: German texts)
deploy/        systemd units, kiosk launcher, udev rules, example config, ansible/
packaging/     Debian packages (build.sh, version.sh) and the apt repository (apt-repo.sh)
.github/       CI: tests, packages, releases
```

## License

PixCut Studio is free software under the **GNU Affero General Public License v3.0 or later**
([`LICENSE`](LICENSE)).

In short:
- You may use, study, change and share it, also commercially.
- If you give copies to others, or **let people use a changed version over a network** (e.g. a
  kiosk or web service built on it), you must offer them the complete source code of that
  version under the same license.
  The app shows where its source is under *About* (click the app name); set `source_url` to your
  own repository when you run a changed version.
- Products and services built on it must therefore give their improvements back. Keeping them
  closed needs a separate license from the copyright holders.

The printer protocol code in `src/pixcut_studio/printer/` comes from the reference implementation by Dan
Browder / Art Hax LLC and stays under the MIT license
([`src/pixcut_studio/printer/LICENSE.reference`](src/pixcut_studio/printer/LICENSE.reference)). It is used in
this AGPL program as the MIT license allows.
