# 108 Wren Street

A Flask/Jinja2 single-page film experience with SQLite-backed memory, RSVP, and collaborator forms.

## Source guide

- `app.py` — Flask routes, SQLite access, JSON validation, gallery path checks, and press-kit data helpers.
- `schema.sql` — database tables, constraints, indexes, and the default screening seed records.
- `templates/base.html` — shared document shell, navigation, external animation libraries, and global scripts.
- `templates/index.html` — narrative page sections, memory-wall form, dialogs, and collaboration form.
- `templates/press-kit.html` — press hero, still gallery, dossier, trailer, screenings, crew, and archive.
- `static/js/main.js` — browser behavior, API calls, native dialogs, pointer interactions, GSAP, and Web Audio.
- `static/css/style.css` — design tokens, responsive layouts, narrative sections, dialogs, and motion preferences.

## Run locally

Requires Python 3.11 or newer.

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python app.py
```

Open <http://127.0.0.1:5000>. The SQLite database is initialized from `schema.sql` when the Flask app starts. Existing databases are migrated to allow the `FAMILY` memory category without removing saved memories, and three clearly attributed starter memories are inserted only if they are missing. Memory submissions are limited to five per client address per hour; the limiter is process-local and resets when the app restarts. Set `DATABASE_PATH` to use a different database file.

The opening appointment scene pushes in as you scroll, and section content reveals from the direction of travel, then recedes when you scroll back. On desktop, the memory-vault artifacts use Lenis and GSAP ScrollTrigger for a pinned 3D depth sequence. If Lenis is unavailable, the vault uses native scrolling; mobile, reduced-motion, and no-GSAP environments keep all artifact cards in a readable vertical layout.

## Deploy on Render

1. Push this repository to GitHub.
2. In Render, choose **New → Blueprint**, connect the repository, and apply the settings in `render.yaml`.
3. Wait for the build and deploy to finish, then open the service's `onrender.com` URL. Future pushes to the connected branch deploy automatically.

The included Blueprint uses Render's free web-service plan, which has an ephemeral filesystem. This app stores memories, RSVPs, and collaboration submissions in SQLite, so those records can be lost when the service restarts or redeploys. For persistent submissions, use a paid web service with a persistent disk mounted at `/var/data` and set `DATABASE_PATH=/var/data/database.db` in the service's environment. Render charges for paid services and disks; review current pricing before enabling them.

## Routes

- `/`, `/oak-tree`, `/collaborate` — the narrative experience and deep links.
- `/press` and `/press-kit` — standalone press kit, production stills gallery, and screening details. `/epk` redirects to the screening section.
- `GET /api/memories?category=ALL|LOVE|LOSS|MEMORY|PEOPLE|FAMILY` and `POST /api/memories`
- `POST /api/rsvp`
- `POST /api/collaborate`

Screening and still metadata are stored in SQLite. Add approved still records to `gallery_assets` and place their image and high-resolution files under `static/`; only published records are shown. The still category must be `clinic`, `memories`, or `behind-the-scenes`, and asset paths are relative to `static/`. Screening records are seeded from `schema.sql` and can be maintained in the `screenings` table. Add trailer chapter names and times to `trailer_chapters` to show seekable markers when the trailer is available.

The press page enables downloads when `static/downloads/press-kit.zip` and `static/downloads/one-sheet.pdf` are present. Add the approved trailer at `static/videos/official-trailer.mp4` to enable its player. These controls remain unavailable until the approved files are added. Screening RSVPs download an `.ics` calendar event after the RSVP succeeds.
