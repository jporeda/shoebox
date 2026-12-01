# Shoebox

A curation workbench for scanned family photo albums. It imports scans organized
one folder per physical album, pairs back scans with their fronts, and lets you
date and tag photos quickly (bulk year/event entry, undo). It then exports copies
with standard metadata that Apple Photos, Immich and Google Photos read in
chronological order.

Status: **milestones 1–3** (dating workbench, back reading, faces and people, inference and review).

## Setup

1. Install Docker Desktop. In *Settings → Resources*, give it about 8 CPUs (the face
   detector runs on CPU inside the container).
2. `cp .env.example private/.env` and set:
   - `PHOTO_ROOT`: the folder holding one subfolder per album. It's mounted
     **read-only**, so originals are never modified.
   - `BACKUP_ROOT`: the permanent layer (see below). Put it somewhere Time Machine
     or iCloud covers.
3. Optional: `cp config/config.example.toml private/config.toml` and adjust
   `back_pattern` if your back scans aren't named like `IMG_0042_back.jpg`,
   `IMG_0042-b.jpg` or `IMG_0042 reverse.jpg`.
4. `docker compose up -d --build`, then open http://localhost:8000.
5. On the **Jobs** page, click **Import**. It queues *Read backs* (OCR),
   *Estimate dates* and *Auto-rotate* to run after it.

### Using it from phones and tablets (optional)

By default only this Mac can open Shoebox. To use it from other devices on your home Wi-Fi:

1. In `private/.env`, set `SHOEBOX_BIND=0.0.0.0`, then run `docker compose up -d --build`.
2. Find this Mac's local name in *System Settings → General → Sharing* (under "Local
   hostname", e.g. `Family-Mac.local`).
3. On the phone or tablet, open **`http://Family-Mac.local:8001`**: the touch app (below). If
   macOS asks whether Docker may accept incoming connections, allow it. Many Android phones
   can't open `.local` names: use the Mac's IP address instead, e.g. `http://192.168.1.20:8001`
   (*System Settings → Wi-Fi → Details* shows it). Port 8000 is the full desktop site.
4. The Mac has to be awake, with Docker Desktop running, for other devices to reach it.
   *System Settings → Battery → Options* can keep it from sleeping on power, and Docker
   Desktop's *Start Docker Desktop when you sign in* setting brings Shoebox back after a restart.

**The touch app (port 8001)** is a separate, simpler Shoebox made for fingers, for the jobs
you'd do on the sofa. It runs alongside the desktop site on the same photos and database; nothing
detects your device, the port decides. In Safari, *Share → Add to Home Screen* makes it an app.
- **Photos:** pinch to change the size, tap a photo to open it, press and hold to select several
  (then Date… / Event… / rotate). The bar at the top shows what's filtered; tap ✕ to drop a filter.
- **A photo** opens over the screen you were on, and "‹ Back" (named: Check, To name, a person,
  Date, Photos) or a swipe down returns you exactly there: same place, same marks, same half-typed
  name. Swipe sideways for the next one, double-tap to zoom, tap to fold the panel away. Under it: **Date** (use the estimate,
  a nearby photo's date, the previous photo's, a year then a month, an exact day, or type one),
  **People** (yes / no on the app's guesses, name a face, "Ana or Ben" for twins) and **Info**
  (caption, place, the back of the photo).
- **Date:** one undated (or least sure) photo at a time; one tap dates it and the next comes up.
- **People:** *To name* (groups of faces; the name box is on top) and *Everyone* (tap a person for
  their photos).
- **Check:** the app's name guesses; tap the wrong ones, then Confirm. **Photos ›** on a group (or
  holding a face) opens its photos with that face picked out.
- After each change, **Undo** shows at the bottom for a few seconds.

Duplicates, backs, import, jobs, place names and settings are only on the desktop site. The touch app
doesn't mention them; its one link there is *Desktop site* at the bottom of the ⋯ menu, and the desktop
site's top bar has *Mobile site* back (each opens the photo you're on, if any). A face the app missed:
in a photo's **People** tab, *＋ Draw a face that wasn't found*, then drag a box around it with a finger
or Apple Pencil (double-tap to zoom in first for small faces) and name it. *Remove this box* takes a
drawn box away again. On an iPad the photo and its panel sit side by side.

Browsers show "Not Secure" in the address bar because this is plain `http` on your own
network; that's expected.

**If it doesn't connect:**
- The phone must be on the same Wi-Fi as the Mac, not a guest network.
- Check Docker Desktop is running and the Mac is awake.
- If you clicked *Don't Allow* on the firewall prompt: *System Settings → Network → Firewall →
  Options*, find Docker and set it to allow incoming connections.
- "Invalid host header" means the address isn't one Shoebox answers to: use the exact
  `.local` name or the IP address. Other names (say one your router gives the Mac) can be
  added to `SHOEBOX_HOSTS` in `private/.env`.
- `SHOEBOX_BIND` only takes effect from `private/.env` followed by `docker compose up -d`.

**There is no login.** Anyone on the same Wi-Fi can view every photo and change anything,
including Restore and Export. Put guests and smart-home devices on a separate guest network,
never forward ports 8000 or 8001 on your router, and set `SHOEBOX_BIND` back to `127.0.0.1` before
taking a laptop onto someone else's Wi-Fi (a café, a hotel).

**Undo on phones and tablets.** The Undo button on each browser takes back that browser's own
edits only, so it never undoes something done on another device, and it asks first when an
undo would change more than about 20 things. A job such as *Accept guesses* is undone from the
Jobs page instead; anything another device has edited since is left alone and reported.
Restore can't be undone in one step: to go back, copy an earlier snapshot from
`BACKUP_ROOT/db/` (see "Where data lives"). Undo history belongs to one browser at one
address: the same phone opening the `.local` name and the IP address, a private window, or a
Home Screen icon each start their own history.

### Several collections (optional)

A collection is a completely separate set of photos: its own folder (with any subfolders; every
folder that holds images becomes an album), its own people, dates, faces, events, undo history,
backups and exports. Nothing carries over between collections.

1. In `private/.env`, add a slot (2 to 5) with all three lines:
   ```
   COLLECTION_2_NAME=Grandma's albums
   COLLECTION_2_PHOTOS=/Users/you/Pictures/GrandmaScans
   COLLECTION_2_BACKUP=/Users/you/Shoebox-backup-grandma
   ```
   Give each collection its own backup folder. `SHOEBOX_COLLECTION_NAME` names the first one.
2. `docker compose up -d`, then pick the collection in the top bar and run **Import** for it on
   the Jobs page.

The picker only shows with two or more collections; it's remembered per browser. Keep a slot's
number once it has data (each slot's database lives under `collections/c<n>` in the data volume).
Restoring from a snapshot or `truth.json` works per collection, from that collection's backup
folder. On the command line, `shoebox run <job> --collection c2` targets one.

## Personal data

Anything that identifies your family stays out of git:

- **`private/`** holds your settings (`.env`, `config.toml`) and `denylist.txt`.
  Git ignores everything in it except its README, and the Docker build skips it.
- Scans, the database and backups live outside the repository (`PHOTO_ROOT`, the
  Docker volume, `BACKUP_ROOT`). `.gitignore` also blocks image, sidecar and
  database files anywhere in the tree.
- A pre-commit hook refuses commits that add those files or contain any word
  listed in `private/denylist.txt` (family names, places, real paths). Turn it
  on once per clone:
  ```bash
  git config core.hooksPath .githooks
  ```

## Using it

- **Grid:** narrow it down with **Filter** (any combination of albums, years, people and events). Click to select, Shift-click for a range, ⌘-click to
  add. Press `Y` (or use the bar at the bottom) and type a date:
  `1987`, `1987-06`, `1987-06-14`, `1980s`, `1985-1988`, `~1987`.
  Pick an event type. A year plus a fixed-date holiday becomes that day
  ("1985" + Christmas → 1985-12-25), and a dated event instance dates any
  undated photo you later tag with it.

  On a phone or tablet: tap to open, press and hold to select. Pinch the grid with two
  fingers, as in the Photos app: spread them for fewer, bigger photos (down to one across),
  pinch them together for more, smaller ones. Each device remembers the size you chose.
- **Estimated dates** (amber, shown as `≈1978-10` with a confidence). The app
  combines several kinds of evidence, and photo detail's *Why* line shows which
  ones it used:
  1. the photo's own back (printed lab date read by local OCR, or a date you typed);
  2. the nearest dated loose back within 3 files;
  3. **album neighbours**, interpolated between the nearest dated photos before and
     after it in the same album. Measured on a real collection: exact year 92% of the
     time, within one year 96%. Dates you confirm anchor it fully; OCR-read back
     dates anchor it at 70% weight;
  4. **people nearby**: dated photos within 15 files in the same album that show the same
     people. Both only count dates you set and names you gave or confirmed; closer photos and
     more people in common weigh more;
  5. years in the file name (`Album3_1984_1986_0161` → ≈1984-1986).

  How old a face *looks* doesn't date photos: even a good face-age model is only right to within
  an age group (see *Face ages* below). Dating uses birth years, so set them on people's pages
  where you know them.
- **Face ages:** each face gets an age group (0–2, 3–9, 10–19, … 70+) from a model trained on
  the FairFace dataset; on faces with a known age it put 83% in the right group. It's used to keep
  young children's names as suggestions rather than applied automatically. After upgrading,
  the worker re-estimates every face once (about 0.2 s per face).

  When pieces of evidence agree, confidence goes up; disagreements are shown
  ("… but file name says 1990"). Estimates never overwrite a date you entered and
  are never used as evidence for other estimates. *Accept* confirms an estimate,
  which then anchors its neighbours. **Order → Least sure** is the review queue.
  Inference re-runs on its own after your edits.
- **Backs page** (two tabs). *Loose* shows each back with no front of its own,
  next to the fronts it dates. *Paired* shows each back next to its own photo.
  OCR reads stamps that are faint, rotated, upside down or mirrored, plus
  dot-matrix lab lines. It only uses a reading automatically when the reading has
  a 4-digit year, or several passes agree within 1940–2015, and it fits the
  album's filename years. Other readings appear as chips you can click. Type the
  date (`1978-10`) and press Enter to save and move on, or click *No date*.
  Handwriting is left to you.
- **People:** faces are found after auto-rotate (about 0.25 s per photo on
  CPU). *People → To name* groups faces that look alike, oldest photo first.
  Click any face that doesn't belong, then type a name and press Enter, or click
  the suggestion chip once you've named that person before. Young siblings can
  share a group, so check the row before naming it. *Ignore* is for strangers and
  background faces. Children usually split into several groups by age; give each
  group the same name. A person's page shows their faces in date order, so one
  that doesn't belong stands out; that page is also where you set a birth year
  and merge duplicates. In photo detail, click a face box to name it, or use
  *＋ Draw face* for a face the detector missed.
- **Pets:** everyone you name counts as a person until you switch them to *Pet* on their
  page. Pets are exported under `Pets|Name` keywords and as "Pet" regions (not as people in
  the image), and their birth year isn't used to date photos. The face detector only finds
  human faces, so draw boxes around pets by hand.
- **Twins (one of two, not sure which):** name the face, then *Or…* and the other name.
  It shows as "Ana or Ben" on both people's pages and in the filters, and is exported
  as one name, "Ana or Ben", never as either alone. It doesn't teach the name matcher or
  date photos by who's in them. When you find out, pick *It's Ana* / *It's Ben*
  (or *Not Ana* on Ana's page, which leaves Ben), or *Neither*. Once Ana and Ben share a face,
  "Ana or Ben" is offered wherever Ana is: next to the app's guess, on a face named Ana, as a
  group's suggestion, under *Check* ("Confirm as Ana or Ben") and in the name box. Name
  suggestions do the same: when the face model can't tell Ana from Ben, it suggests
  "Ana or Ben?" (never applied by itself). One person can't be in a photo twice, so once
  Ana is confirmed on one face, another face there that's "Ana or Ben" becomes Ben (in the
  same Undo step), and suggestions on that photo say "Ben?". Likewise, when the app found
  both twins in a photo and you set one face to "Ana or Ben", the face it took for the other
  twin becomes "Ana or Ben" too; confirming either face later settles the other. And in a
  photo with just two faces that both look like Ana or Ben, both are suggested as "Ana or Ben?"
  (unless one is clearly Ana and the other clearly Ben). How close the twins' match scores
  must be for "Ana or Ben?" is on the **Settings** page (default 10 points; each collection
  has its own).
- **Name suggestions:** once you've named people, unnamed faces are compared
  with the faces you named or confirmed, weighted toward photos from the same
  era. When the app is very sure, it names the face itself; these show as
  "Name?" with a dashed box. Otherwise it suggests a name, and children under 6
  (by their birth year) are only ever suggested. Answer them under *People → Check* (click the
  wrong ones, then Confirm) or with Yes/No on a face box. "Not them" is
  remembered. Automatic names are never exported until you confirm them. The
  Jobs page can revert the names one run gave automatically; those faces then
  only get suggestions.
- **Measure accuracy** (Jobs) hides 20% of your confirmed dates and names,
  predicts them, and reports how close the app gets. It needs at least 5
  confirmed dates and 10 named faces.
- `R` / `Shift+R` rotates. `⌘Z` (or the Undo button) undoes the last action,
  including a bulk one, a drawn or deleted face box, and a person added by
  naming. If everything an action changed has been changed again since, Undo
  says so; press it again to skip that action.
- Double-click a photo to see the front and back side by side; `←` `→` move
  through the album.
- Possible duplicates (rescans) are flagged **D**. Tags are shared across a
  duplicate group, and *Keep this one* picks which file is exported.
- **Export** writes a copy of every photo: dated ones (confirmed or estimated) to
  `BACKUP_ROOT/export/<year>/`, and photos with no date at all to `BACKUP_ROOT/export/undated/`.
  Undated copies get no invented date (they keep whatever dates the scan file carries, often the
  scan date) and the keyword `date:unknown`, so you can find them in your photo app.

## Where data lives

| Layer | Location | Contents |
|---|---|---|
| Live | Docker volume `shoebox-data` | SQLite DB, thumbnails |
| Permanent | `BACKUP_ROOT/db/` | `VACUUM INTO` snapshots after jobs, at most one every 30 minutes (*Settings*; a manual Backup and Restore always take one), kept as the newest 10, then one per hour, day, week and month going back a year; and before schema upgrades (never deleted automatically) |
| Permanent | `BACKUP_ROOT/truth/truth.json` | Everything you entered, keyed by file hash, written after every job; `history/` keeps older versions |
| Permanent | `BACKUP_ROOT/manifest-sha256.txt` | Checksums of every original |
| Output | `BACKUP_ROOT/export/` | Copies of every photo with embedded metadata (undated ones in `undated/`) |
| Output | `BACKUP_ROOT/sidecars/` | `file.jpg.xmp` sidecars mirroring the photo tree |

- `docker compose down -v` **deletes the live volume**, and so does Docker
  Desktop's *Clean / Purge data*. To rebuild: start the stack, run **Import**,
  wait for it to finish, then click **Restore from truth.json** on the Jobs page. Until you
  restore, the new empty database leaves `truth.json` alone. Restore reads
  `truth.json`, or the newest copy in `truth/history/` that has entries, and
  stops with an error if nothing in it matches your imported scans. To start
  over on purpose instead, move `truth.json` out of the way first.
- Or copy a snapshot from `BACKUP_ROOT/db/` into the volume as `shoebox.db`
  (with the stack stopped) to get back the whole database as it was then.
- Verify originals without the app:
  ```bash
  cd "$PHOTO_ROOT" && shasum -a 256 -c "$BACKUP_ROOT/manifest-sha256.txt"
  ```
  The app also re-checks them weekly and before every export, and won't export a
  changed original.
- **The DB backups are not a backup of your scans.** Keep the originals under
  their own 3-2-1 backup.

## Viewing the exports

- **Apple Photos / Google Photos:** import the `export/` folder. Dates, ordering
  within a day, the caption, map location (and keywords in Apple Photos) carry over. Neither
  app imports face names from metadata, so people's names are also keywords, and the caption
  lists who is where. Each exported caption reads, one item per line:
  ```
  Wellfleet, Massachusetts, United States      (the place)
  Cape Cod                                      (the event)
  First day at the beach                        (the caption typed in Shoebox)
  Mom - 271, 510 px                             (each named face: its centre, from the top-left)
  ```
- **Map location:** a photo with a city is placed at the city's centre (anything with "Disney"
  in the place goes to Cinderella Castle at Walt Disney World). Cities come from an offline list
  of the world's towns built into the Docker image ([GeoNames](https://www.geonames.org/),
  CC-BY 4.0); nothing is looked up online. A city that can't be pinned down gets no location: a
  misspelt name, or several towns of that name with no state set (Springfield). The Export job
  lists those so you can fix them.
- **Immich:** add `export/` as an external library; named faces are written as MWG regions
  (with `PersonInImage` and `People|Name` keywords), which Immich reads. Alternatively, keep the
  originals as the library and copy the sidecars next to them:
  ```bash
  rsync -a --include='*/' --include='*.xmp' --exclude='*' "$BACKUP_ROOT/sidecars/" "$PHOTO_ROOT/"
  ```
  (This writes into your photo folder, so only do it if you want that.)
- Year-only dates are written as July 1 (decades as Jan 1), and the true precision
  is kept in `XMP-photoshop:DateCreated` (e.g. `1987`). Photos from the same date
  get consecutive seconds from 09:00:00, so apps keep album order. Ranges and
  decades also get the keyword `date:estimated`.
- **Only dates a person set or accepted are exported.** Estimates, dates from the back or an
  event, and the scanner's own dates (when each print was scanned) are never written: those
  photos go to `export/undated/` with the keyword `date:unknown` and the impossible date
  **1 January 1900**, so Apple Photos (which always shows some date) keeps them together at the
  start of the library instead of on the day they were scanned or exported. Accept an estimate in
  the app to export it with its real date.

## Development

```bash
# tests (run in the container; exiftool and the face models live there)
docker build -t shoebox:latest . && docker run --rm -v "$PWD/backend":/app/backend -v "$PWD/tests":/app/tests shoebox:latest python -m pytest -q

# schema change: edit models.py, then
docker run --rm -v "$PWD":/app -w /app -e SHOEBOX_DATA_DIR=/tmp/d shoebox:latest alembic revision --autogenerate -m "describe change"

# API types for the UI after changing api.py
docker run --rm shoebox:latest python -m shoebox.cli openapi > openapi.json && (cd frontend && npm run types)

# regenerating the Python lock: requirements.txt pins every package with hashes (dependencies
# plus the faces and dev extras, Python 3.12, linux amd64 and arm64). Run after editing
# pyproject.toml. It keeps the versions already pinned; add --upgrade-package NAME to bump one.
docker run --rm -v "$PWD":/src -w /src python:3.12 bash -c '
  pip install -q --root-user-action=ignore uv==0.13.6
  lock() { uv pip compile pyproject.toml --extra faces --extra dev --python-version 3.12 --generate-hashes \
    --custom-compile-command "see README.md, Development: regenerating the Python lock" --quiet "$@"; }
  lock --python-platform x86_64-manylinux_2_36 -o requirements.txt
  cp requirements.txt /tmp/arm.txt && lock --python-platform aarch64-manylinux_2_36 -o /tmp/arm.txt
  cmp requirements.txt /tmp/arm.txt && echo "same lock on amd64 and arm64"'
```

CI (`.github/workflows/ci.yml`) runs the frontend type check and the test suite on every push and pull request to `main`; it builds the image but never pushes it.

Test images are synthetic, and test file names are made up. Never commit real
family photos, names or paths.

The server answers to `localhost` / `127.0.0.1`; with `SHOEBOX_BIND=0.0.0.0` it also answers
to `.local` names, private IP addresses and any names in `SHOEBOX_HOSTS`, but never to other
names, so a page using DNS rebinding still gets nothing. It only accepts changes
(anything but GET) that carry the `X-Shoebox: 1` header, which the UI sends. A web
page open in another tab can't add that header, so it can't drive the app. As a second
layer, a change whose `Origin` header names any other page (another site, another local
port, or `null`) is refused. The UI's own origin (on an allowed name) and the Vite dev servers on ports 5173 (desktop,
`npm run dev`) and 5174 (touch app, `npm run dev:touch`) are allowed, and so are clients that send no `Origin` at all (scripts, curl).

## Licensing note

The InsightFace `buffalo_l` models baked into the image are licensed for
**non-commercial use only**. That's fine for personal use, but don't push this
image to a public registry.

The face-age model is
[dima806/fairface_age_image_detection](https://huggingface.co/dima806/fairface_age_image_detection)
(Apache-2.0), trained on the [FairFace](https://github.com/dchen236/FairFace) dataset (CC BY 4.0), in
the ONNX export by [onnx-community](https://huggingface.co/onnx-community/fairface_age_image_detection-ONNX).
The Dockerfile downloads it at a pinned revision and checks its SHA-256 (about 340 MB).
