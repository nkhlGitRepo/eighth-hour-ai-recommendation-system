# Eighth Hour — AI Styling & Fit Engine

A personal-styling and fit-recommendation system for the Eighth Hour womenswear label, built as a
FastAPI backend with a static storefront front end that mirrors [eighth-hour.com](https://www.eighth-hour.com/).

The problem it solves is the one that makes online clothes shopping frustrating: *what size do I
order, and which pieces will actually suit me?* A customer completes a short guided intake — consent,
body measurements (typed, or estimated from a photo), and style preferences — and the engine turns
that into a body-shape classification, a recommended size for every product category, a ranked list
of catalog pieces chosen for that shape, and a per-garment fit assessment explaining how each size
will sit on them.

Everything runs locally. There are no paid APIs, no external calls at runtime, and no customer data
leaves the machine. Photo measurement uses a pose model that runs on your own CPU, and the uploaded
image is held in memory and discarded — never written to disk.

**Status:** 1,434 tests — 1,430 passing, 4 skipped by design (they need the real pose model, which
deadlocks under pytest; see [Testing](#testing)). The recommendation, sizing, fit-checking and
history modules are complete. Photo measurement works, anchored on the sizes a customer states — see
[Photo-based measurement](#5-photo-based-measurement-m2--providers) for the honest accuracy numbers.

---

## Contents

- [Running it](#running-it)
- [Sample inputs and outputs](#sample-inputs-and-outputs)
- [Backend features](#backend-features)
- [Frontend features](#frontend-features)
- [Connecting to the Shopify storefront](#connecting-to-the-shopify-storefront)
- [Deployment](#deployment)
- [Testing](#testing)
- [Project layout](#project-layout)

---

## Running it

### Requirements

- **Python 3.11+** (developed and tested on 3.13; the pinned dependencies are what was verified)
- **Node.js 18+** — only if you want to run the front-end integration tests; not needed to use the site
- No database server: persistence is SQLite, created automatically on first run

This repository is public. After cloning, switch on the hooks that refuse secrets, the
unreleased launch list and other private data at commit and push time
(`.githooks/check_private_data.py`):

```bash
git config core.hooksPath .githooks
```

### 1. Backend

```bash
cd backend
python3 -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

`mediapipe` is the largest dependency (~200 MB installed) and is only needed for photo measurement.
You can skip it — remove that line from `requirements.txt` before installing, and start with
`SIZING_PROVIDER=mock`. Everything else works. The app will **not** fall back on its own: selecting
photo analysis without the dependency is a startup error, not a silent downgrade, because the
alternative is customers receiving invented measurements.

Start the API:

```bash
# From backend/, with the venv active:
./run.sh                                  # or: python -m uvicorn main:app --port 8000
```

Either way you get real photo analysis — that is the default, and there is no
configuration in which a customer's photo is silently faked. Running without the
MediaPipe dependency is an explicit choice:

```bash
SIZING_PROVIDER=mock ./run.sh             # demo estimator: identical measurements
                                          # for every photo, disclosed on screen
```

The API is now on `http://localhost:8000`. FastAPI serves interactive docs at
`http://localhost:8000/docs`.

On first use with `SIZING_PROVIDER=mediapipe`, the pose model (~5.5 MB) downloads automatically to
`backend/models/`. That directory is gitignored — it's a build artifact, not source. This is the only
outbound network request the project ever makes, and it happens once.

### 2. Front end

```bash
cd Base_Website
python3 serve.py                  # http://localhost:8080
```

Use `serve.py` rather than `python3 -m http.server`. It serves the same files but sends
`Cache-Control: no-store`, which matters during development: the plain module sends no cache headers
at all, so a browser can mix a freshly-fetched script with a stale cached one and produce failures
that look like application bugs.

Open **http://localhost:8080**. Create an account, then follow **My Style** in the header.

### Is the server running your code?

**Restart the API after editing anything under `backend/`.** Python reads
`constants.py` and `products.json` once at import, so a process started before a
change keeps serving the old size chart, the old catalog and the old logic
indefinitely — with a completely healthy `/health`. This has caused two separate
false diagnoses during development, including half an hour spent investigating a
browser that showed six sizes and the wrong recommended size, against a backend
nobody had restarted.

`/health` now reports a fingerprint of what the process actually loaded — a hash
of every Python source file, plus the size chart and catalog — and one command
compares it against the working copy:

```bash
python scripts/check_running_server.py                        # exit 0 current, 1 stale, 2 nothing listening
python scripts/check_running_server.py --url http://127.0.0.1:8199
```

It also reports which sizing provider the process started with. That setting
comes from an env var rather than the source, so it can't be checked — but it is
the easiest thing to lose across a restart, and losing it silently swaps real
photo analysis for the demo estimator, which returns the **same fixed
measurements for every photo** and shows the customer a "Demo mode" warning:

```
sizing provider: MockSizingProvider  <-- demo estimator: every photo returns the same
fixed numbers. Start with SIZING_PROVIDER=mediapipe for real analysis.
```

The default is now `mediapipe` in the code itself, not just in `run.sh` — so
`python main.py`, `uvicorn main:app`, a systemd unit or a container missing the
variable all analyse photos properly. Reaching the demo estimator requires
asking for it by name. And because the provider loads its model lazily, a
machine selecting `mediapipe` without the dependency installed is caught at
startup rather than on the first customer's upload:

```
M2: SIZING_PROVIDER=mediapipe but mediapipe is not installed. Install it with:
pip install -r requirements.txt -- or run without it using SIZING_PROVIDER=mock,
the demo estimator, which returns the same fixed measurements for every photo
and says so on screen.
```

`run.sh` also refuses to start on top of a server that already holds the port,
naming the process instead of failing silently:

```
Port 8000 is already in use by pid 4879:
    ... -m uvicorn main:app --host 127.0.0.1 --port 8000

  That process will keep answering requests, running whatever code it
  started with. Check whether it is current:

      python3 scripts/check_running_server.py

  Then either leave it, or replace it:

      ./run.sh --force
```

This matters most when the server is started in the background with its output
redirected: uvicorn exits with "address already in use", but nothing reads the
log, the old process keeps answering `/health`, and every check downstream then
passes against whatever code that process was started with. `PORT` is honoured
by both the guard and the server, so they can never disagree about which port is
being checked.

```
STALE: http://127.0.0.1:8000 is not running the current source. Restart it.
   * source         serving 'a41c9e02bb7d'  source says '7913f0fe01b3'
     size_chart     serving '1b4fc0868e97'  source says '1b4fc0868e97'
```

The exit status is meaningful, so it can gate a verification run rather than
being read by eye. Running `uvicorn` with `--reload` avoids the problem during
active development; the check is what catches it when you forget.

The front end has the same failure mode for a different reason, which `serve.py`
already handles — see [Front end](#2-front-end).

### Troubleshooting a profile that seems to have vanished

If New Releases or the product page's fit-check widget insist you have no style profile when you
plainly do, open **http://localhost:8080/diagnose.html**. It reports which keys are in local storage,
whether the token is valid, what the server thinks your session is, and — the case that is easy to
miss — whether the stored session id actually *matches* the server's. A stale id from an abandoned
earlier attempt looks entirely valid and passes every presence check, while every profile endpoint
rejects it. The page changes nothing unless you press its repair button.

Note that `localhost:8080` and `127.0.0.1:8080` are separate origins with separate local storage:
logging in on one does not log you in on the other. Pick one and stay on it.

### Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `SIZING_PROVIDER` | `mediapipe` | Which sizing backend to use. `mediapipe` analyses the photo; `mock` returns the same fixed measurements for every image and tells the customer so. Both an unknown name and a selected-but-uninstalled `mediapipe` fail at startup rather than silently falling back. |
| `MEDIAPIPE_POSE_MODEL` | auto-downloaded | Path to a `.task` pose model, if you'd rather supply your own than let it fetch one. |
| `MYSTYLE_THEME_SECRET`, `MYSTYLE_SERVER_KEY` | unset (store integration off) | The Shopify store integration's secrets; see [shopify/README.md](shopify/README.md). Unset, every `/shopify/*` request is refused. Set them in the host's dashboard, never in a file here. |
| `BACKUP_DATABASE_URL` | unset (no backup) | A Postgres address to keep an encrypted copy of the database in, for hosts that wipe the disk on restart; see [backend/DATA_BACKUP.md](backend/DATA_BACKUP.md). Contains a password: set it in the host's dashboard, never in a file here. |
| `CATALOG_SYNC_TOKEN` | unset (sync off) | Secret a caller must send as the `X-Catalog-Sync-Token` header to use `POST /catalog/sync`, which replaces the whole catalog. Unset, the endpoint refuses every request (403); a missing or wrong header gets 401. Use a long random value, e.g. `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`. |

---

## Sample inputs and outputs

These are real responses from a running instance, not illustrations.

### Submitting measurements

```bash
curl -X POST http://localhost:8000/intake/confirm \
  -H 'Content-Type: application/json' \
  -d '{"session_id":"<id>","manual_overrides":{"bust":93,"waist":73,"hips":98,"height":168}}'
```

```json
{
  "status": "preferences_capture",
  "shape_profile": {
    "shape_class": "hourglass",
    "ratios": { "bust_waist": 1.27, "waist_hip": 0.74, "shoulder_hip": 1.0 },
    "size_recommendation_by_category": {
      "tops": "S", "skirts": "S", "dresses": "S",
      "trousers": "S", "vests": "S", "coOrds": "S/S"
    },
    "fit_notes": [
      "Fitted styles will emphasize your balanced proportions.",
      "Wrap dresses and belted silhouettes are made for you.",
      "Look for pieces that define the waist."
    ],
    "profile_version": "1.0.0"
  }
}
```

### Getting recommendations

```bash
curl "http://localhost:8000/recommendations/<session_id>?k=3"
```

```json
{
  "sku": "crepe-silk-vest",
  "name": "Crepe Silk Vest",
  "category": "Vests",
  "price": 225.0,
  "fit_flatterers": "emphasizes waist",
  "flatters_shapes": ["apple", "athletic", "balanced", "hourglass", "pear"],
  "silhouette_class": "fitted"
}
```

### Checking fit on a specific garment

```bash
curl -X POST http://localhost:8000/fit-check/<session_id>/crepe-silk-pleated-dress
```

```json
{
  "recommended_size": "M",
  "confidence": 1.0,
  "fit_scores": {
    "XXS": 0.22, "XS": 0.48, "S": 0.73, "M": 1.0, "L": 0.69, "XL": 0.35, "XXL": 0.06
  },
  "fit_notes": ["Size M fits perfectly."]
}
```

Note that every size is scored, not just the winner — the neighbouring sizes score highest, and the
scores fall away in both directions. That property is enforced by a test.

### Photo measurement

```bash
curl -X POST http://localhost:8000/intake/photo-measure \
  -H "Authorization: Bearer <token>" \
  -F session_id=<id> -F height_cm=180 \
  -F usual_top_size=S -F usual_bottom_size=XS \
  -F photo=@full_body_photo.jpg
```

```json
{ "measurements": { "bust": 93.8, "waist": 69.4, "hips": 95.1, "height": 180 },
  "low_confidence_fields": [] }
```

Note where those numbers land: bust 93.8 is inside S's band and hips 95.1 inside XS's, matching the
two sizes that were stated. The photo moved the estimate within each band — it did not choose the
band.

A photo with no person in it is refused rather than measured:

```json
{ "detail": "We couldn't find a person in that photo. Please upload a clear, full-body photo of yourself facing the camera." }
```

---

## Backend features

Ten numbered modules under `backend/py_src/modules/`, plus a guardrail layer that every one of them
passes through.

### 1. Guided intake orchestration (M1)

**What it does.** Walks a customer through the profile in order — consent, then measurements, then
style preferences — and remembers where they are. Close the tab and come back, and you resume at the
same step with the same answers. If a scan produces numbers the engine isn't confident about, it
routes you to check them by hand instead of quietly accepting them.

**How it works.** `IntakeOrchestrator` is a state machine over an `IntakeSession` persisted in
SQLite. Each transition validates the current status before advancing, so steps can't be skipped or
replayed out of order. Measurements arrive by two routes — a stored photo reference and a direct
byte upload — that converge on one private helper, `_apply_extracted_measurements()`, so the two
paths cannot drift apart in how they store values, compute confidence, or decide what happens next.
That helper compares each field's confidence against a threshold and forks: below it, the session is
routed to manual entry; above it, the shape profile is generated immediately. A session ID that the
backend no longer recognises (a stale bookmark, a dev database reset) is detected client-side and
recovered by restarting the flow, rather than leaving the customer retrying a call that can never
succeed.

### 2. Body shape profiling (M3)

**What it does.** Turns three measurements into a shape — hourglass, pear, apple, athletic, straight
or balanced — a recommended size in every category, and a few sentences of genuinely useful styling
advice ("wrap dresses and belted silhouettes are made for you").

**How it works.** A deterministic classifier built on FFIT for Apparel (Simmons, Istook &
Devarajan, 2004), the standard measurement-based scheme in apparel research: which of bust and hips
is fuller decides pear versus athletic (inverted triangle), and how much smaller the waist is decides
hourglass, balanced or straight; apple is a waist nearly as full as the fuller of bust and hips.
FFIT's inch thresholds are applied as proportions of the body's frame, calibrated at the chart's
middle size, so the same proportions give the same shape at XXS and XXL (`SHAPE_THRESHOLDS` in
`constants.py`). The customer is shown a sentence generated from their own numbers ("Your bust and
hips are the same, and your waist is 17 cm smaller than both…") and the comparisons in centimetres,
so the explanation can never contradict their measurements. No model, no training data, no
randomness: the same measurements always produce the same profile.

The previous rules never compared bust with hips, so a tester measuring 107/90/107 was classified
pear and told her hips were fuller than her bust. Stored profiles from older rules are rebuilt from
their measurements when loaded (`BodyShapeProfiler.refresh_if_outdated`, keyed on
`PROFILE_VERSION`), so a returning customer never keeps a label the current rules wouldn't give. Sizes come
from the shared boundary tables rather than a local formula, so the size shown here is by
construction the same size the recommendation engine filters on and the fit checker scores against.
Category sizing follows how garments are actually cut — tops and dresses from the bust, skirts and
trousers from the hips — with apple shapes sized on the waist for tops, since that's the measurement
that determines whether a top fits them.

### 3. Size chart and boundary tables (`constants.py`)

**What it does.** Defines what each size means, in centimetres. It's the single reference every other
part of the system consults, so the size you're told on your profile is the same size used to filter
your recommendations and to score how a garment will fit.

**How it works.** `SIZE_CHART_SOURCE` holds Eighth Hour's size guide as revised in October 2026 — the
measurement *range* each size is cut for, XXS through XXL — and everything else is derived from it.
(The storefront's own size drawer still showed the earlier guide when the engine switched; the two
agree again once the site is updated.)
`STANDARD_SIZE_CHART` takes each row's midpoint; the three `*_SIZE_BOUNDARIES` tables build contiguous
lookup bands by meeting adjacent sizes at the midpoint of the gap between them, opening the outermost
bands out to the supported measurement range so every body maps somewhere. Nothing else in the
codebase writes a size range down.

The published rows are narrow — the bust steps about 5.4 cm per size, against the 8 cm of the uniform
grid this replaced — so the derived bands are correspondingly tight:

| | XXS | XS | S | M | L | XL | XXL |
|---|---|---|---|---|---|---|---|
| **bust** | 70–87.6 | 87.6–92.65 | 92.65–97.75 | 97.75–102.85 | 102.85–108.55 | 108.55–113.65 | 113.65–150 |
| **waist** | 55–68.55 | 68.55–73.6 | 73.6–78.7 | 78.7–83.75 | 83.75–89.5 | 89.5–94.55 | 94.55–130 |
| **hips** | 80–92.65 | 92.65–97.75 | 97.75–102.85 | 102.85–107.9 | 107.9–113.65 | 113.65–119.95 | 119.95–160 |

XXS and XXL open out to the validator's limits rather than stopping where the chart does, so a body
outside the published range still maps to the nearest size the shop actually stocks instead of failing
to map at all.

`tests/test_size_chart_integrity.py` locks in the structural invariants: bands are contiguous with no
gaps or overlaps, every published range maps entirely to its own size, and — the one the photo
estimator depends on — **every chart value looks up to its own size**. If that last one broke, a
customer stating "M" could be recommended S even with the photo contributing nothing.

**The Size Guide page is generated, not transcribed.** `Base_Website/size-guide.html` used to carry
the same numbers typed out by hand under a comment promising they matched the engine. They stopped
matching the first time the chart was revised and nothing noticed. The three tables are now written by
`backend/scripts/render_size_guide.py` from `SIZE_CHART_SOURCE`, and `tests/test_size_guide_page.py`
fails if the page and the chart ever disagree:

```bash
python scripts/render_size_guide.py            # rewrite the page from the chart
python scripts/render_size_guide.py --check     # exit 1 if it is stale
```

**Saved profiles follow the chart by themselves.** Loading a profile whose sizes aren't what today's
chart gives recalculates it from the measurements (`BodyShapeProfiler.refresh_if_outdated`). The
script below does the same to the stored rows, for anything that reads them directly. Why it matters:
`size_recommendation_by_category` is computed once at the end of intake and then read back — `/account/profile` displays it, and
`/fit-check` passes it to M7 as `known_size`, which *forces* it as the recommended size. So a chart
revision leaves returning customers holding the old chart's answer scored against the new one: the
panel recommends S, shows XS scoring higher, and then reports that its own recommendation "runs large
in the bust". Their body hasn't changed; only the stored label is wrong. To update the rows after
an edit to `SIZE_CHART_SOURCE`:

```bash
python scripts/migrate_stored_size_profiles.py --dry-run   # report what would change
python scripts/migrate_stored_size_profiles.py             # apply
```

It recomputes each saved profile by calling M3, rather than reimplementing the mapping — a migration
whose answer differs from the engine's only replaces one wrong stored size with another.
`tests/test_stored_profile_migration.py` pins both halves of that: the result matches M3 exactly
(including apple shapes being sized on the waist, and co-ord sets staying a `"M/L"` pair), and every
other column — measurements, consent, credentials — comes out byte-identical.

**On the trade-off of a finer chart.** Narrower bands mean the size you are told is a more precise
claim, but they also leave less room for measurement error. A stated size still pins the result
exactly — see [Photo-based measurement](#5-photo-based-measurement-m2--providers) — but an unanchored
photo estimate now has roughly 5.7 cm of bust to land in rather than 8, so the same cm of error is
about a third more likely to cross a boundary. That is the chart being more precise than the
measurement, not a regression in the measurement; it is also why the photo screen recommends stating
your usual sizes.

### 4. Garment length and height advice

**What it does.** Tells you where a hem will actually fall on *you*. The
photograph shows a midi skirt at mid-calf on a 5′6″ model; at 6′2″ the same skirt
lands just below the knee, and the product page now says so.

**How it works.** The garment is a fixed number of inches; the body it hangs on
isn't. Eighth Hour's published length guide states, per class, the inches at
which a hem reaches a named landmark on their fit model — which means those
numbers *are* that model's own waist-to-knee, waist-to-calf and waist-to-floor
distances. Scaling them by (customer height ÷ model height) puts the same
landmarks on the customer while the garment stays the length it was cut, and
whichever band it now falls in is where it will sit. No new body ratios are
introduced: every distance used is one the chart already states.

`GARMENT_LENGTH_CHART_IN` holds the guide, per category, because the same class
name means different things across them — "Knee" is 21–23″ on a skirt and 38–40″
on a dress, and "Cropped" is a midriff-length top but an above-the-ankle trouser.
Each chart is used only within its own category and never compared across them:
the dress and skirt charts imply a shoulder-to-waist distance of 17″ at the knee
but 12″ at full length, so they aren't mutually consistent (different models),
though each is internally sound.

The catalog data came from the live store, which publishes it in two places
nobody would look. Length and fit are Shopify **tags**, mixed among colour and
collection tags — `"Calf"`, `"Cropped"` next to `"Fig"`, `"Best Sellers"`. The
model's height and size are prose in the description: *"Model: Lori is 5.6 ft and
wears a size XXS."* All 31 live products carry exactly one length tag, so the
coverage is complete rather than best-effort.

**One assumption, worth knowing about.** `"5.6 ft"` is read as 5 ft 6 in
(167.6 cm), not 5.6 decimal feet (170.7 cm) — a 3 cm difference. That reading is
the common convention, and it matches an independent estimate from the length
guide's own maxi rows (~162–164 cm). It is the least-grounded input in this
feature: every quoted figure scales with it, so the other reading would shift
each one by roughly 1–2 cm, occasionally enough to turn "should still sit at the
knee" into "about 2 cm higher". Both models live in one constant,
`MODEL_HEIGHTS_CM`, so confirming it with whoever writes the product copy is a
two-value edit.
`scripts/enrich_catalog_from_source.py` reads both out of a cached copy of the
store response and writes `length`, `fit`, `model_name`, `model_height_cm` and
`model_size` into `products.json`. Note that adding fields to the catalog means
adding them in **two** other places, both of which drop unlisted fields
silently: `CatalogKB._normalize_product`, which builds an explicit dict, and
`CatalogProduct` in `main.py`, which is the shape `/catalog/sync` replaces the
catalog with. `model_height_cm` was missed in the first, so the per-product fit
model looked wired up while every garment fell back to the default reference:

```bash
python scripts/enrich_catalog_from_source.py            # from the cache
python scripts/enrich_catalog_from_source.py --fetch    # refresh the cache first
```

It never touches the network without `--fetch`. Matching is by handle **and by
product name**: two live products carry a handle that disagrees with their own
title (`crepe-silk-embroidered-long-top` is titled *"Mulberry Silk Embroidered
Long Top"*), so handle-only matching missed exactly those two, treated them as
withdrawn from the store, and left them with no length — which showed up as those products
silently having no length advice while every other one did. All 29 now match.

If a product ever genuinely leaves the store its length is set to `null` rather
than left at the old `"Regular"` placeholder — `"Regular"` is a real class on the
tops chart, so leaving it would look like verified data and generate confident
advice from a value nobody set. The note stays silent instead, and
`tests/test_m7_length_notes.py` fails if any catalog product is in that state, so
it can't pass for a matching bug again.

**The advice appears on every recommendation**, not only when something is off.
It names the fit model's height so the claim is checkable, gives the movement in
centimetres, and names the destination only when that's a *different* landmark —
"about 10cm lower — closer to full length" tells a customer something, while
"about 10cm lower — below mid-calf" about a mid-calf skirt only restates itself:

```
at 152cm:  Cut to sit at mid-calf on our 168cm fit model, so at 152cm expect it
           about 7cm lower.
at 168cm:  Cut to sit at mid-calf on our 168cm fit model, and at 168cm it should
           still sit at mid-calf on you.
at 186cm:  Cut to sit at the waist on our 168cm fit model, so at 186cm expect it
           about 6cm higher — at the midriff.
```

Silence is reserved for genuine unknowns: no recorded length, no height, an
unrecognised category. Every product in the catalog now has a recorded length, so
in practice the advice appears on all of them.

An earlier version spoke only when the hem moved further than the length class's
own chart range. Those ranges run from 0.5″ to 2″, so that rule made a vest speak
up once you were 3.8cm taller than the model while a skirt waited until 12cm —
despite the skirt's hem moving *further*, being the longer garment. Whether you
got advice depended on how precisely Eighth Hour happened to write that row of
their guide. The threshold is now expressed in centimetres on the customer's own
body, which is the thing she can perceive.

### 5. Photo-based measurement (M2 + providers)

**What it does.** Upload a full-body photo, give your height and the sizes you usually wear in tops
and bottoms, and it estimates your bust, waist and hips. The sizes are required: the photo is measured
against them. The photo is analysed on your own machine and never stored.

**How it works, and what it's actually worth.** `MediaPipeSizingProvider` runs Google's BlazePose model locally and measures the **person's outline**
(its segmentation mask) at the bust, waist and hip lines, converting those widths to circumferences
the way real, measured women's do (`anthropometry.py`). Scale comes from the stated height: when the
head and feet are both in the photo, the outline from top to bottom *is* that height; in a cropped
photo it is read from the shoulder-to-ankle and shoulder-to-hip spans instead. Arms resting beside
the body are cut away at a typical arm width; rows where an arm crosses in front are skipped, and a
measurement the arms hide entirely falls back to the stated size. Photos are refused only when there
is nothing usable: no person, the head out of frame, or a pose the math can't handle.

The previous estimator measured the skeleton — shoulder and hip *joints* times fixed multipliers — so
it couldn't see the body itself: fuller figures always read small (a tester measuring 107/90/107 got
82/66/92) and every photo had the same waist-to-hip ratio, 0.717.

When a customer states their usual sizes, the chart becomes the anchor and the photo is blended in at
25%, **squashed inside the stated size's own band with tanh**. That last detail matters: a plain clip
at the band edge looks equivalent and passes the same tests, but it destroys the photo's contribution
for exactly the customers whose photo reads worst — several photos of one subject all clipped to an
identical value. tanh is monotonic, so distinct photos stay distinct, and it saturates asymptotically
so the band is approached but never crossed.

**The waist** is the *natural* waist, the narrowest part: where the measurements form asks for the
tape, and what the size chart's waist column is. With both sizes stated it comes from the anchored
bust and hips plus the photo's **waist-to-hip width ratio** — a proportion, so no scale error reaches
it (`anthropometry.waist_from_proportions`). When the arms hide the waist, it falls back to the bust
and hips alone and asks the customer to check it. Loose clothing only ever widens the waist's
outline, so the ratio is capped at the top of the range real women show.

**Where the numbers come from.** Two US Army surveys released for unlimited public use: ANSUR (1988,
2,208 women, NATICK/TR-89/044) and ANSUR II (2012, 1,986 women, NATICK/TR-15/007). They have tape
measurements but no photos, so the photos were made: a 3D body ([Anny](https://github.com/naver/anny),
Apache 2.0, body shapes CC0) was shaped to each woman's measurements, photographed by a virtual
phone, and read by this same code. No customer photo or test photo is used to set any number.

Every field the provider returns is clamped into the supported range before being stored, including
the optional ones. `shoulder` originally wasn't, which is how an out-of-range value reached the
database (see the invariant note under [Guardrails](#10-guardrails)).

**Measured, December 2026, as shipped (stated sizes required).** Mean error in cm, previous version
in brackets:

| checked on | bust | waist | hips |
|---|---|---|---|
| Virtual photos of the 1988 survey's women, natural waist (2,057 photos) | 1.5 (2.5) | 1.9 (6.5) | 1.3 (2.5) |
| BodyM set A — real silhouettes, fitted clothing, controlled (682 photos) | 2.2 (3.1) | not comparable | 1.8 (2.7) |
| BodyM set B — real silhouettes, in the wild (547 photos) | 2.5 (2.9) | not comparable | 2.2 (2.8) |

The first row's women also helped set the numbers; predicting each woman's waist from the *others*
gives the same 1.9 cm. BodyM ([Amazon](https://registry.opendata.aws/bodym/)) is used only as a
check and no number derives from it. Its waist is taped lower, near the navel, about 6 cm larger than
the natural waist, so it can't score this one: the new reading sits 4.9–5.7 cm from it by design. The
previous version was fitted to that lower waist, which is why it read 6.4 cm above the natural one.

No photo the previous version accepted is refused. Rotated, mirrored, dark, greyscale and 300 px
copies of the same photo move the result by 0.2–0.6 cm on average, cropped ones by 0.7–0.9 cm.

Limits, stated plainly: **the waist has not yet been checked on real women who were both photographed
and taped at the natural waist** — no such data set could be found that allows commercial use. On six
photos of two public figures the published waist was missed by 6.3 cm on average (11.9 before; bust
3.0 against 2.5, hips 2.4 against 3.2), though published figures are not tape measurements. Loose clothing hides the waist, which is why the photo
step asks for fitted clothing and flags the waist when it can't be seen.

The earlier, skeleton-based figures, measured
against 8 people not used in any calibration (65 Wikimedia Commons photos):

| condition | mean absolute error |
|---|---|
| chart + stated size, no photo | **3.1 cm** |
| as shipped (photo at 25%) | 4.1 cm |
| photo only | 17.3 cm |

The photo made the estimate *worse* on 16 of 19 photos, and only 29% of real photos were usable at
all (39 of 46 rejections were framing). The raw estimate varies by up to 35 cm across photos of the
same person. **All 19 recommended sizes were still correct**, because the band-holding contains the
noise. The weight is kept at 25% by explicit decision, so the on-screen claim that measurements were
estimated from your photo stays true. Treat this as a plausibility and engagement feature, not an
accuracy one.

### 6. Recommendation engine (M5 + M6)

**What it does.** Produces a ranked list of pieces suited to your shape and stated taste, and never
recommends something that isn't in stock in your size.

**How it works.** M6 is the catalog knowledge base — a structured attribute store that normalises
every product and infers silhouette, occasions and which shapes it flatters from its own attributes,
so recommendations are grounded in catalog facts rather than generated prose. M5 converts the shape
profile and preferences into a query, applies hard filters (stock, size availability, explicit
exclusions) before any scoring, then ranks what survives by shape affinity, silhouette and colour
match. Hard filters run first on purpose: a beautifully-ranked item nobody can buy is worse than no
recommendation. A `min_results` floor relaxes soft preferences rather than returning an empty page.

**Size is filtered per category**, using the same size M3 already showed the customer for that
category — skirts against her skirt size, tops against her top size. This is worth stating because it
used to send only the *tops* size and apply it to the whole catalog, which for anyone whose top and
bottom sizes differ was exactly backwards: a customer who is M on top and S below had S-only skirts
excluded as unavailable and M-only skirts recommended instead. It was invisible in production because
every product in the live catalog stocks every size, so the filter had nothing to exclude; it would
have appeared the first time something sold out.

**Colour preferences are canonicalised once, by M4**, to the catalog's own spelling. M6 filters with
an exact string comparison against `"Ebony"`, `"Sky Captain"`, so a stored `"ebony"` matches nothing —
the colour filter would then exclude the whole catalog, get relaxed away, and the customer's colour
choice would silently stop affecting anything with no error raised. M4 matches case-insensitively and
stores the catalog spelling; everything downstream uses it verbatim.

### 7. Fit checker (M7)

**What it does.** For any single garment, tells you which size to order, how confident that is, and
what to expect — "runs small in the bust" — scoring every available size rather than just naming one.

**How it works.** Each measurement is scored against the candidate size's real boundary range. Inside
the range it scores a flat 1.0 unless it sits within a cushion of an edge, where it ramps down to a
floor — so someone on the fence between two sizes sees that in the number instead of a flat 100%.
Outside the range it decays from that same floor, which is what guarantees the containing size can
never be strictly outscored. Distance is expressed in "sizes off" using a fixed cm-per-size unit
rather than as a fraction of the candidate's own reference value; the older approach divided by
whichever size was being scored, so an identical real-world miss scored better against larger sizes
purely because the denominator was bigger.

Dimensions are weighted per category, which fixed a real complaint: a skirt was advising "runs small
in the bust". Skirts and trousers score on hips, tops and vests on bust, dresses and co-ord sets on
bust with waist and hips still reported as guidance. For apple shapes the top-half categories score
on the waist instead, the same measurement M3 sizes them on (`TOP_SIZE_DIMENSION_BY_SHAPE`, shared by
both) — otherwise an apple customer was recommended one size while another showed the higher fit.

**When a piece doesn't come in her size.** The launch pieces are cut XS–L (a couple XS–M) while the
size guide runs XXS–XXL. Rather than leave an XXS or XXL customer without advice, the fit check
recommends the best-fitting size the piece does come in and says so: "Your size is XXS. This piece
comes in XS–L, so XS is the closest fit available." The response carries `customer_size` and
`closest_available`, and the product page labels the size "Closest Available Size". The same answer
reaches recommendation cards (M5 calls M7's `size_advice`, the sizing half of the fit check, and adds
the line as `size_note`) and New Releases (`availability.size_note`). When too few pieces come in her
size and M6 relaxes the size filter, pieces in her size still rank first.

### 8. New releases feed (M9)

**What it does.** Shows newly launched pieces filtered to the customer's stored profile, so a launch
email isn't a catalog dump.

**How it works.** Filters the catalog by launch date within a configurable window, then scores each
item against the saved profile, keeping only those above a match threshold. The window is measured
back from today while anything has launched within it, and otherwise from the latest launch — so the
latest drop stays "new" between collections. Measured only from today, the feed decayed by itself a
month after the last launch, falling back to a single item from the whole catalog. Size inference uses the
same shared boundary tables as everything else, so the feed can't disagree with the profile page
about what size someone is.

### 9. History and the learning loop (M8 + M10)

**What it does.** Remembers every fit check and lets customers say whether a garment actually fitted,
building a picture of where the sizing advice is right and where it drifts.

**How it works.** M8 persists fit assessments per user, session and product. M10 aggregates that
feedback into per-user and per-product trends — systematic "runs small" signals surface as patterns
rather than one-off complaints. Feedback is stored, aggregated and exposed via `/trends/{user_id}`
and `/feedback/summary/{user_id}`; it does not silently mutate the sizing tables.

### 10. Guardrails

**What it does.** Authentication, consent enforcement, input validation and audit logging — applied
consistently rather than per-endpoint.

**How it works.** Each guardrail is a separate module under `py_src/guardrails/`:

- **`auth_manager`** — bcrypt password hashing, bearer session tokens, login-attempt throttling.
- **`access_control`** — ownership checks, so one account cannot read or modify another's session.
- **`consent_tracker`** — GDPR/BIPA-oriented consent records, with withdrawal supported. The
  photo-measurement endpoint hard-gates on `has_photo_consent()`.
- **`input_validation`** — range and type validation on every measurement.
- **`injection_defense`** — sanitisation of free-text input.
- **`image_validation`** — the upload surface. A MIME allowlist *plus* magic-byte sniffing, because
  the declared content type is attacker-controlled and never trusted alone. Handles the HEIC/MP4
  problem specifically: both are ISO-BMFF containers, so accepting iPhone photos must not wave
  through video. 10 MB cap enforced before bytes go anywhere.
- **`audit_logger`** — structured audit events. Photo scans log byte size and content type only,
  never image data.

**One invariant worth calling out**, because breaking it produced a genuinely confusing bug: the
write-side validator (`InputValidator`) and the read-side one (`utils.sizing.validate_measurements`,
used by M7 and M9) must agree. They didn't. `shoulder` was unchecked on write but required to be
30–60 cm on read, so a session could be stored happily and then be permanently unreadable by the fit
checker and the new-releases feed — which answered 400 while the recommendation engine, which
doesn't validate shoulder, carried on working. The asymmetry made it look like a bug in those two
features rather than in the data. Both validators now derive their ranges from
`constants.MEASUREMENT_RANGES`, so anything accepted on write is by construction readable afterwards,
and `tests/test_validator_agreement.py` asserts that as a general property across every field rather
than testing shoulder specifically.

### 11. Persistence

**What it does.** Keeps accounts, sessions, consent records and history across restarts.

**How it works.** SQLite via `SessionRepository` and `UserRepository`, created on first run. No
migration tooling — the schema is created idempotently at startup. On a host that wipes the disk
(Render's free plan), an encrypted copy in a free Postgres database brings everything back after each
restart: [backend/DATA_BACKUP.md](backend/DATA_BACKUP.md).

> **Note:** `backend/intake_sessions.db` is currently tracked in git and contains password hashes and
> auth tokens. It should be untracked (`git rm --cached backend/intake_sessions.db` plus a
> `.gitignore` entry) before this is deployed anywhere real.

---

## Frontend features

This section covers only how the backend capabilities above are surfaced in the UI. The storefront
design itself (layout, typography, product pages) is a separate concern and isn't documented here.

### 1. The intake flow

**What it does.** A five-step guided flow — consent, measurements, shape profile, style preferences,
done — with a progress indicator, and it survives a page reload.

**How it works.** `frontend/pages/intake-flow.js` is a single class mirroring M1's state machine.
Each screen is a `.intake-screen` div toggled by `goToStep()`; step state and answers persist to
`localStorage` and are restored on load. Photo measurement is deliberately an *alternate view of
step 2* rather than a sixth step — the progress bar still reads "Measurements", because photo
measurement is that step, done differently. After a scan the customer lands back on step 2 with the
fields pre-filled and an explanatory note, so they see and can correct the numbers before continuing;
pressing Continue re-submits whatever is in the fields, so an edit is honoured rather than
overwritten.

### 2. Photo upload

**What it does.** Upload a photo, see a preview, add your height and your usual sizes (required),
and get measurements back — with a legal notice shown before any upload control is usable. A framing
guide of silhouettes sits above the tips: one correct pose, two mistakes that stop a photo being
measured (turned sideways, too close), and two that are accepted but may be less accurate (hands on
hips, loose clothing) — clothing shown as a fitted-vs-loose pair, since it is the biggest factor.

**How it works.** The privacy notice is rendered from `GET /intake/photo-disclosure` rather than
hardcoded, so it always describes what the *configured provider* actually does with the image; the
upload controls stay hidden until it loads, so a body photo is never collected under a notice that
couldn't be displayed. The Scan button unlocks only when file, valid height, both usual sizes
and an explicit acknowledgment are all present. Upload guidance sits *above* the file picker rather than below it,
ordered by the failure reasons actually measured across 65 photographs — framing first, because that
alone accounted for 39 of 46 rejections. An `AbortController` timeout prevents a hung request leaving
the customer watching a spinner forever.

### 3. Error handling

**What it does.** Every failure produces one clear panel with two ways forward — try another photo,
or type measurements in — never a dead end, and never raw server text.

**How it works.** All failures funnel through `showPhotoError()`, which renders a fixed
customer-facing message and logs the technical reason to the console. Server error strings and
internal details cannot reach the page.

**One caveat worth reading.** That single-panel design initially swallowed a failure it had no
business claiming: when the session was missing, the scan aborted *before sending anything* and the
customer was told their photo wasn't framed correctly. The photo was fine. Errors that funnel into
one message must be errors of one kind, so a missing session is now caught when the photo screen
opens — before the customer picks a file — and reported honestly instead. It deliberately does not
quietly create a session and re-record consent on the customer's behalf.

### 4. Auth and conditional navigation

**What it does.** The person icon in the header goes to login when logged out, and becomes an account
menu when logged in. Profile-dependent links appear only once there's a profile to link to.

**How it works.** `js/site-chrome.js` renders the shared header and footer once for all pages;
`auth-nav-link.js` swaps the person icon between a plain link and a menu trigger based on the stored
token. `recommendations-nav-link.js` reveals **My Recommendations** only when a completed style
profile exists, and `style-profile-link.js` relabels **My Style** to **Update Style** using the same
completion signal — so the two links can never disagree about whether you have a profile.

### 5. Recommendations, new releases and fit checking

**What it does.** Recommendations and new releases render as product cards with real photography;
product pages show a size recommendation drawn from your profile.

**How it works.** All three read from the API and reuse the storefront's own `.product-card` markup,
so a recommended item looks like any other product rather than a bolted-on widget. Each card carries
one extra line explaining *why* it was picked. The fit-checker widget on the product page calls
`/fit-check/{session}/{sku}` and pre-selects the recommended size.

Both pages repair a stale session rather than reporting it as an absent profile. If the API rejects
the stored session id, they re-resolve it from `/account/profile` and retry once. This matters
because the failure is silent and misleading: an id left over from an abandoned attempt looks
perfectly valid, so every "do we have a session?" check passes, and then the profile endpoints answer
400 — leaving New Releases telling a customer with a complete profile to go and complete one, and the
fit-check widget (which fails silently by design) simply never appearing.

### 6. Colour-aware product imagery

**What it does.** Every colour a garment comes in has its own photographs, so clicking a swatch shows
the garment in that colour. And if you picked colour preferences in your style profile, you see the
garment in one of those colours *throughout* — on the recommendation and new-release thumbnails, on
the style profile's completion screen, in the collection grid, and on the product page you open from
them. The card and the page it leads to always agree.

**How it works.** Shopify associates each product photo with the colour variant it depicts: an image
tagged with variant ids opens a colour group, and untagged images following it belong to that group.
`data.js` stores the result as `imagesByColor`, 203 photographs covering 75 of the catalog's 76
colourways (one variant has no photography on the real site either, and falls back to the default
set). `productImage()` takes an optional colour, and the product page rebuilds its gallery whenever
the selection changes — sizing the thumbnail strip to however many photographs that colour actually
has, rather than a fixed count.

The swatch colours themselves are the brand's own values, read from eighth-hour.com. They are
Pantone-style marketing names ("Fudge", "Sky Captain") that can't be inferred from the words; an
earlier hand-written map covered 3 of the 17 and invented eight that don't exist, so every product
rendered its variants as the same fallback grey. `colorHex()` now warns on an unmapped name instead
of silently returning that grey.

**Choosing which colour to show.** `preferredColorFor()` intersects the customer's `preferred_colors`
with the product's colours; where several match, the product's own first matching colour wins. That is
deliberately independent of the order the preference checkboxes were ticked in — they are a set, not a
ranking — so a given product always resolves the same way. No preferences, or no overlap, falls back
to the product's first colour, exactly as it does for a visitor with no profile.

`productImage()` applies that rule **by default** when no colour is passed, which is what keeps every
thumbnail across the site consistent with the product page without each of the eight call sites
needing to know preferences exist — threading a colour through each of them by hand is exactly how
they would drift apart. The single deliberate exception is the cart, which passes the colour that was
actually added: that is a record of a decision, not a suggestion.

---

## Connecting to the Shopify storefront

**Status (October 2026): built, in an unpublished copy of the eighth-hour.com
theme — see [shopify/README.md](shopify/README.md).** It takes steps 1, 3 and 5
below, with two differences: the theme signs the Shopify customer's id instead
of an App Proxy (so there is no app to install), and the shopper's browser sends
the store's products with each request instead of a catalog sync. The rest of
this section is the reasoning, and the App Proxy upgrade path.

This is the path from the local demo to the real eighth-hour.com. The short
version: **nothing in this repo runs on Shopify.** Shopify serves Liquid templates
and JavaScript; it does not execute Python. So the engine stays where it is, on
your own host, and the theme calls it over HTTP. `Base_Website/` is a stand-in for
the real storefront and is not deployed — the parts of it worth porting are the
API call sequences, which are listed below.

Two things are true and worth knowing before starting:

- **Recommendation generation makes zero database queries.** It is a pure function
  of (stored profile, in-memory catalog), measured at ~1,475 req/s for this
  catalog. Throughput will not be your problem.
- **The engine currently believes every product is in stock in every size.** On a
  live store that is false for about 13% of size/colour combinations, concentrated
  at XXS/XS/XL/XXL. Fixing this is the highest-value item on the list, and it is
  first for that reason.

### 1. Feed it real inventory

`CatalogKB._normalize_product` hardcodes `in_stock: True` and
`sizes_in_stock: {size: True}`. Every filter that asks "can she buy this?" — including
the per-category size filter — reads those fields, so today they are correct logic
over fabricated data.

Shopify already publishes what is needed. In the products payload each variant
carries `available`, with `option1` = colour and `option2` = size:

```json
{ "title": "Forest Night / XXS", "option1": "Forest Night",
  "option2": "XXS", "available": false, "price": "320.00" }
```

Build `sizes_in_stock` from the variants a size actually appears in, rather than
from the product's size list. A size with no available variant is not a size she
can buy, and the recommender should not offer it.

Inventory is also the most volatile field on a store, so a one-off import goes
stale within hours. Subscribe to the `products/update` and
`inventory_levels/update` webhooks and rebuild the affected entries, or re-import
on a short interval. Whichever you choose, note the caveat in step 4 about
running more than one process.

### 2. Let Shopify own identity

The backend currently has its own `users` table, its own bcrypt hashing and its
own bearer tokens (`/auth/register`, `/auth/login`, `/auth/me`). On a Shopify
store that is a second, competing account system — customers already have one.

Retire it in favour of Shopify's customer, and key the stored profile on the
Shopify `customer_id` instead of the local `user_id`. Two useful consequences:

- Every measurement of the login path in this repo becomes irrelevant. bcrypt was
  the single worst bottleneck (one login collapsed browsing throughput 65×), and
  it leaves with the auth code.
- Since the engine needs no database to compute, storing the profile in Shopify
  **customer metafields** rather than SQLite would make the service genuinely
  stateless — any number of identical instances behind a load balancer, no shared
  storage. That is nearly free to design in now and expensive to retrofit.

Authenticate requests by verifying the signature Shopify attaches to
[App Proxy](https://shopify.dev/docs/apps/build/online-store/display-dynamic-data)
requests, rather than by issuing your own tokens. A proxied request arrives with
the customer's id (`logged_in_customer_id`) and a `signature` you check against
your app's shared secret — check the current Shopify docs for the exact scheme
before implementing, as the details are theirs to change, not ours.

### 3. Port the call sequences, not the pages

The theme replaces `Base_Website/`, but the order of calls is the part that took
work to get right. Each step below is one request; the `session_id` returned by
the first is the key every later call needs.

**Building a style profile** (the quiz):

```
POST /intake/session                       -> { session_id }
POST /intake/consent                       { session_id, photo_consent, measurement_consent }
POST /intake/confirm                       { session_id, manual_overrides: { bust, waist, hips, height } }
POST /intake/preferences                   { session_id, preferred_colors, preferred_silhouettes, occasions }
```

`/intake/confirm` returns the shape profile, including
`size_recommendation_by_category` — the size to show per category. Consent is
recorded twice on purpose: `/intake/consent` for the session and `/consent` for
the customer, and the second is what every later guardrail checks.

**Photo measurement instead of typing** (replaces `/intake/confirm`):

```
GET  /intake/photo-disclosure              -> what to tell the customer, per active provider
POST /intake/photo-measure                 multipart: session_id, height_cm, photo,
                                           optional usual_top_size / usual_bottom_size
```

Render the notice from `/intake/photo-disclosure` rather than writing it into the
theme. It reports what the server actually does with the image, so the notice
can never drift from the behaviour it describes.

**Showing recommendations, new releases and fit advice:**

```
GET  /recommendations/{session_id}?k=10&user_id={id}
GET  /new-releases/{session_id}?user_id={id}
POST /fit-check/{session_id}/{product_sku}   -> recommended_size, fit_scores, fit_notes
POST /feedback/fit                            { user_id, fit_check_id, product_sku, feedback_type }
```

`/fit-check` is the one to call from a product page. It returns a score for every
size the product stocks plus the notes shown under "Fit Recommendation" — the
size guidance, and the length advice ("expect it about 6cm higher"). `product_sku`
is the product's slug/handle, so Shopify's handle can be passed straight through
if the catalog is imported with handles as slugs.

**Resuming:** `POST /intake/resume` returns a partially-completed session, which
is what lets a customer close the tab mid-quiz and come back.

### 4. One process, or fix the shared state first

`catalog` is module-level state that `/catalog/sync` mutates in place. With a
single process that is fine. Run two and a sync updates **one** of them, leaving
the other serving a stale catalog indefinitely, with no error and no way to tell
which one answered. The same applies to a rolling deploy.

So either run exactly one process, or move the catalog behind something shared
(rebuild from Shopify on boot plus webhooks per instance, or a shared cache)
before scaling out. `python3 scripts/check_running_server.py` reports the
fingerprint of the catalog and source a process actually loaded, which is how you
confirm instances agree.

### 5. Lock down the edges

- `allow_origins=["*"]` in `main.py` must become the shop's domain. It is
  currently open so the local demo can call the API from any port.
- Serve over HTTPS. Measurements are personal data and photo-derived
  measurements are the sensitive kind.
- If you route through an App Proxy, check Shopify's current request size and
  timeout limits before sending a multi-megabyte photo through it. The simpler
  option is to post the image **directly** to your API with CORS restricted to the
  shop domain, and use the proxy only for the light JSON calls.
- The photo path never writes the image to disk and should stay that way; only
  the derived measurements are stored.

### 6. Metafields for the data that is currently scraped

Garment length, fit and the fit model's height are read out of Shopify **tags**
and **description prose** (`scripts/enrich_catalog_from_source.py`). It works, and
it is the only reason height advice exists — but it broke once already, when two
products had a handle that disagreed with their own title. As proper metafields
(`length`, `fit`, `model_height_cm`) they become structured data instead of parsed
English, and the enrichment step disappears.

### What does not carry over

The disclosure screen and its acknowledgment checkbox live in
`Base_Website/frontend/pages/intake-flow.html` and would need rebuilding in the
theme — the *content* comes from the API, but the markup does not. Same for the
colour swatches in the quiz, which read `colorHex()` from `js/data.js`; on Shopify
the swatch should come from the variant's own colour rather than a hand-kept map.

### Order I would do it in

1. Real inventory (step 1) — without it the engine recommends things that cannot be bought.
2. Shopify identity + profile storage (step 2) — everything else depends on how a customer is identified.
3. Port the quiz and the product-page fit widget (step 3).
4. CORS, HTTPS, and the photo upload route (step 5).
5. Metafields (step 6) and multi-instance (step 4) when traffic or editing pain justifies them.

---

## Deployment

Nothing here is deployed. This section is a checklist of what must change first — every item below
was verified against the current code, not assumed.

### Blockers

**1. The API URL is hardcoded in nine places.** Every front-end file contains
`const API_BASE = 'http://localhost:8000'` (also `AUTH_API_BASE` and `PRODUCT_API_BASE`). Replace
these with a single shared value — e.g. a `js/config.js` loaded first that sets
`window.API_BASE`, or a build-time substitution:

```bash
grep -rn "localhost:8000" Base_Website/ --include=*.js     # find all of them
```

**2. CORS currently accepts any origin with credentials.** `main.py` has
`allow_origins=[..., "*"]` together with `allow_credentials=True`. Verified behaviour:

```
$ curl -i -X OPTIONS http://localhost:8000/intake/session -H "Origin: https://evil.example.com" ...
access-control-allow-origin: https://evil.example.com
access-control-allow-credentials: true
```

The API echoes back whatever origin asks. That is fine for a local-only tool, and the practical risk
today is limited because auth tokens live in `localStorage` (which a cross-origin page cannot read)
rather than in cookies — but it must be locked to the real domain before deploying, and it becomes an
outright vulnerability the moment anything moves to cookie auth:

```python
allow_origins=["https://yourdomain.com"],   # no wildcard alongside credentials
```

**3. The SQLite database is tracked in git and contains password hashes and auth tokens.**

```bash
git rm --cached backend/intake_sessions.db
echo "backend/intake_sessions.db" >> .gitignore
```

Rotate any credentials that were ever committed. This also removes a real operational hazard: a
`git checkout` of that file while the server is running wipes the live auth tables.

**4. The database path is relative.** Both repositories default to `"intake_sessions.db"`, resolved
against the process working directory — so the app silently uses a different database depending on
where it was started. Make it an absolute path or an environment variable before running under a
process manager.

### Serving it

The back end is a standard ASGI app:

```bash
pip install gunicorn
gunicorn main:app -k uvicorn.workers.UvicornWorker -w 4 -b 127.0.0.1:8000
```

Put nginx (or your platform's load balancer) in front to terminate TLS and serve `Base_Website/` as
static files. TLS is not optional here: the app transmits body measurements and, on the photo route,
a full-body photograph.

**Worker count and the pose model.** If you deploy with `SIZING_PROVIDER=mediapipe`, each worker
loads its own copy of the model (~200 MB RAM) on first use. Four workers is roughly 800 MB before any
traffic. Size the instance accordingly and keep the worker count low. Bake the model into the image at build
time rather than letting the first request download it.

### Configuration to set

| Variable | Why |
|---|---|
| `SIZING_PROVIDER` | `mock` in production means fabricated measurements. Set it deliberately. |
| `MEDIAPIPE_POSE_MODEL` | Point at a model baked into the image so there is no first-request download. |

### Before you take real customers' photos

The photo route handles biometric-adjacent data, and the compliance posture is only as good as the
statements attached to it:

- The wording throughout — the consent screen, the privacy notice, the FAQ retention policy — was
  written to be *accurate to what the code does*, not to be legally sufficient. **Have a lawyer review
  it.** Requirements differ by jurisdiction (Illinois BIPA, Texas CUBI, GDPR Art. 9, CCPA/CPRA).
- BIPA specifically requires a publicly available written retention and destruction policy. There is
  one in the FAQ; confirm it still says what you actually do whenever photo handling changes.
- There is a known unresolved issue: step 1 requires photo consent *and* measurement consent together
  to proceed. Someone who only wants to type their measurements is still made to consent to photo
  processing. That is bundled consent, which is the pattern GDPR's "freely given" requirement targets.
  Unbundling it means changing a backend guardrail and its test — a deliberate decision, flagged here
  rather than quietly fixed.
- There is currently no "delete my measurements" control in the UI. `ConsentTracker.withdraw_consent()`
  exists in the backend but nothing calls it. Since photos are never retained, the only stored
  derivative is the measurements themselves — but a withdrawal path should exist before launch.

---

## Testing

```bash
cd backend
source venv/bin/activate
python -m pytest tests/ -q                    # all 1,434
python -m pytest tests/test_m7_fit_checker.py -q
```

The front end has an end-to-end suite that drives a running API over HTTP the way the storefront
does — creating throwaway accounts, completing intake, scanning a real catalog photo, and checking
that the API accepts exactly the measurement limits the form advertises. Start the API first and
confirm it's current (see [above](#is-the-server-running-your-code)):

```bash
node frontend/tests/integration.test.js       # Base_Website/frontend/tests/ on main
API_BASE=http://localhost:8199 node frontend/tests/integration.test.js
```

Four tests skip by default: they need the real MediaPipe model, which deadlocks inside pytest (it
works standalone). They're covered instead by a script you can run directly:

```bash
python scripts/verify_pose_provider.py                        # rejection checks
python scripts/verify_pose_provider.py photo.jpg 172          # measure a real photo
python scripts/verify_pose_provider.py --diagnose photo.jpg 172   # landmark-level diagnostics
```

Notable suites: `test_validator_agreement.py` (the write-side and read-side measurement validators
must agree — see the invariant note under [Guardrails](#10-guardrails)),
`test_size_chart_integrity.py` (structural invariants of the size chart),
`test_size_guide_page.py` (the published Size Guide page must still match the chart the engine sizes
on — a cross-boundary check nothing else would catch),
`test_stored_profile_migration.py` (the saved-profile migration agrees with M3 and touches nothing
else),
`test_per_category_size_filter.py` (recommendations are filtered by the size the customer wears in
*that* category, and colour preferences survive any casing),
`test_sizing_provider_contract.py` (the contract every sizing provider must meet, including
declaring how it handles images), `test_image_validation.py` (the upload surface, including the
HEIC-vs-MP4 container case), and `test_mediapipe_provider.py` and `test_anthropometry.py` (pose validation, outline
measurement and the stated-size round-trip, driven by synthetic landmarks and masks so they need no
model or photograph), `test_body_shape_classification.py` (every shape's definition holds across
the whole measurement range, and the explanation never contradicts the numbers), and
`test_preference_options.py` (every occasion the form offers is accepted and matches a product).

---

## Project layout

```
backend/
  main.py                     FastAPI app; all HTTP endpoints
  products.json               Catalog, loaded at startup
  catalog_source.json         Cached copy of the live store's products.json.
                              Source for garment length, fit and fit-model
                              height -- refreshed only on demand, never per run.
  run.sh                      Start the API (defaults to real photo analysis)
  py_src/
    constants.py              Size chart, boundary tables, garment length
                              chart, tunables
    modules/                  M1-M10
    guardrails/               auth, consent, validation, audit, image checks
    providers/                sizing providers + anthropometry math
    persistence/              SQLite repositories, and the copy that outlives a restart
    utils/                    shared sizing, math, errors, logging
  scripts/
    check_running_server.py   Is the API running this working copy?
    render_size_guide.py      Rewrite the Size Guide page from the size chart
    enrich_catalog_from_source.py  Pull length/fit/model data out of the cache
    migrate_stored_size_profiles.py  Recompute saved sizes after a chart change
    verify_pose_provider.py   Exercise the pose model outside pytest
  tests/                      1,415 tests
Base_Website/
  serve.py                    no-cache dev server
  diagnose.html               session troubleshooting page
  index.html, collection.html, product.html, size-guide.html, about.html, ...
  js/                         storefront + shared chrome
    data.js                   catalog, per-colour images, brand colour values
    site-chrome.js            shared header/footer + session reconciliation
    placeholder.js            colour-aware image resolution
  frontend/pages/             intake flow, recommendations, new releases, account, auth
  images/products/            203 photographs, keyed by product and colourway
  images/brand/               logo, hero and banner assets
```
