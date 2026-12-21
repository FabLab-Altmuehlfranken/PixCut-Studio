# PixCut Studio

A Linux sticker studio for the **Liene PixCut S1** photo/sticker printer with built-in cutter,
made for a shared kiosk (e.g. at a FabLab): several people lay out sticker sheets at the same
time — at the kiosk or from their own phone or laptop — and staff approve every print before it
runs. Prints run one at a time, in order.

The USB protocol code (`src/pixcut/printer/`) is taken from the MIT-licensed
reference implementation (`src/pixcut/printer/LICENSE.reference`) by Dan Browder / Art Hax LLC; see
`docs/pixcut-usb-protocol.md`. Everything else is new.

> **Status:** everything is covered by automated tests against a simulated printer. Printing and
> cutting on real hardware have **not** been tried with this code base yet. Before the first real
> print, check the knife pressure in *Staff → Settings* on a test sheet.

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
- Staff settings: knife pressure, perforated "pop-out" cuts (cuts through the backing),
  sheet-edge margin, bleed, defaults, approval requirement, PIN.

## Security model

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
  **both** a connection from an *admin host* (default: only `127.0.0.1`/`::1`, i.e. the kiosk
  itself) **and** the staff PIN. The client address is taken from the TCP connection only;
  `X-Forwarded-For` is ignored, so do not put the server behind a reverse proxy on the same
  machine unless you change `admin_hosts` accordingly.
- The PIN is stored as a PBKDF2 hash. Logins are rate-limited and locked after repeated failures.
  Sessions are in memory (`HttpOnly`, `SameSite=Strict` cookies) and end on restart.
- On the first visit to the *Staff* tab at the kiosk, you choose the PIN.
- SVG files are rendered with resvg; entity declarations and external references are
  rejected/stripped.

## Kiosk installation

PixCut Studio ships as two Debian packages (Debian 13 "trixie", amd64), published to the
Forgejo package registry by CI ([`.woodpecker/package.yml`](.woodpecker/package.yml)):

- **`pixcut`**: the server, with its own Python environment in `/opt/pixcut/venv`.
  - Creates the `pixcut` user, `/var/lib/pixcut` (data) and `/etc/pixcut/config.json` (settings;
    created once, never overwritten by updates).
  - Runs `pixcut.service`.
  - Adds the printer's udev rule and mounts USB sticks read-only under `/media/usb-<device>`.
- **`pixcut-kiosk`**: the full-screen display.
  - Runs Chromium in the `cage` Wayland compositor on tty1, so no desktop environment is needed.
    The browser restarts by itself if it crashes.
  - Removes the login prompt from tty1. Removing the package gives it back.

On a plain Debian netinst install (only "SSH server" selected), as root:

```sh
apt install curl
mkdir -p /etc/apt/keyrings
curl -fsSL https://git.lewd.wtf/api/packages/ciapa/debian/repository.key -o /etc/apt/keyrings/pixcut.asc
printf 'Types: deb\nURIs: https://git.lewd.wtf/api/packages/ciapa/debian\nSuites: trixie\nComponents: main\nSigned-By: /etc/apt/keyrings/pixcut.asc\n' \
  > /etc/apt/sources.list.d/pixcut.sources
apt update && apt install pixcut-kiosk      # or just "pixcut" for a server without a screen
```

Or let [`deploy/ansible/`](deploy/ansible/README.md) do that. It also sets up automatic
updates, mDNS, a firewall, the time zone and GPU firmware.

- **Updates:** a new release installs like any Debian update (`apt upgrade`, or
  `unattended-upgrades` once it is told to trust the repository; the playbook does that).
- **Running prints:** the server never stops in the middle of a print. An update, reboot or
  `systemctl stop` waits for the running sheet to finish, for up to `shutdown_print_wait_s`
  (15 min).
- **Rollback:** `apt install pixcut=<version> pixcut-kiosk=<version>`.
- **Releases:** only a `vX.Y.Z` tag publishes packages. Pushes and pull requests build them
  in CI but publish nothing.

**Building the packages by hand** (as CI does; needs Node.js and podman or docker):

```sh
(cd frontend && npm ci && npm run build)
mkdir -p dist
podman run --rm -v "$PWD:/src:ro,Z" -v "$PWD/dist:/out:Z" docker.io/library/debian:trixie \
  sh -c 'cp -a /src /build && /build/packaging/debian/build.sh 0.2.0 /out'
```

Hardware: an x86 mini-PC (e.g. Dell OptiPlex) is the intended kiosk. A 1 GiB Raspberry Pi can
run the server (`cpu_workers: 2`), but has no package yet (amd64 only) and is tight for Chromium.

Useful config keys (`pixcut serve --print-config` prints all of them):

| key | meaning |
| --- | --- |
| `host`, `port` | bind address; `0.0.0.0` lets other devices on the LAN in |
| `admin_hosts` | addresses/CIDRs that may log in as staff (default: kiosk only) |
| `printer_backend` | `usb` or `simulator` (`simulator_print_s`: how long a simulated print takes) |
| `shutdown_print_wait_s` | on stop/update/reboot, how long a running print may finish first (default 900 s; the systemd unit allows 17 min) |
| `removable_roots`, `removable_require_mount` | where USB sticks show up |
| `max_upload_mb` | per-file upload limit |
| `cpu_workers` | how many heavy computations (cutlines, previews, auto-arrange, print rendering) run at once; the rest wait in line, first come first served. Default: CPU cores − 1, so one core stays free for the kiosk browser. Use `2` on a 1 GiB Pi to also cap memory use |
| `run_log_dir` | write USB protocol logs of every print here (debugging) |
| `source_url` | shown under *About* (click the app name). If you run a changed version for others, the AGPL requires this to point at your version's source code |

## Command line

```sh
pixcut serve [--config FILE] [--host H] [--port P] [--data-dir D] [--simulate] [--admin-host ADDR]
pixcut printer {scan,probe,query,send,job,convert} ...   # low-level tools from the reference
```

## Development

The repository lives in a synced folder, so keep the virtualenv and `node_modules` outside it:

```sh
python3.12 -m venv /tmp/pixcut-dev/venv
/tmp/pixcut-dev/venv/bin/pip install -e '.[dev]'
/tmp/pixcut-dev/venv/bin/python -m pytest -q tests

cd frontend
mkdir -p /tmp/pixcut-dev/fe && cp package*.json /tmp/pixcut-dev/fe/ && (cd /tmp/pixcut-dev/fe && npm ci)
ln -s /tmp/pixcut-dev/fe/node_modules node_modules
npm run check
npm run build          # writes src/pixcut/server/static/ (needed before `pip install`)
npm run dev            # Vite dev server on :5173, proxies /api to :8000

/tmp/pixcut-dev/venv/bin/pixcut serve --simulate --data-dir /tmp/pixcut-dev/data
```

### Layout

```
src/pixcut/
  printer/     USB transport, framing, job orchestration (from the reference), backends
  geometry/    media, image loading + background removal, cutlines, SVG import, PLT encode/validate, nesting
  sheet.py     sheet checks, rendering of print JPEG + cut file
  arrange.py   auto-arrange / fill
  library.py   image library + processing caches     drafts.py  drafts, export/import
  jobs.py      approval queue + single print worker  db.py      SQLite
  server/      FastAPI app, staff auth               cli.py     `pixcut` command
  access.py    who may see/change what               cpu.py     shared CPU limit (slots, parallel map)
frontend/      Svelte 5 + TypeScript UI (src/lib/i18n.svelte.ts: languages; de.ts, de.server.json: German texts)
deploy/        systemd units, kiosk launcher, udev rules, example config, ansible/
packaging/     Debian packages (build.sh, version.sh, publish.sh)
.woodpecker/   CI: tests, packages, publishing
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

The printer protocol code in `src/pixcut/printer/` comes from the reference implementation by Dan
Browder / Art Hax LLC and stays under the MIT license
([`src/pixcut/printer/LICENSE.reference`](src/pixcut/printer/LICENSE.reference)). It is used in
this AGPL program as the MIT license allows.
