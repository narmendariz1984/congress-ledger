# Congress Bill Ledger

Tracks mature House and Senate bills: who wrote them, who cosponsored them, who blocked them, and what passed or died. Live at **[www.floorvotes.org](https://www.floorvotes.org)**.

## How it updates

A GitHub Actions schedule (`.github/workflows/refresh.yml`) asks to run `scripts/fetch.py` twice an hour. GitHub often delays or drops scheduled runs, so the script works from time since the last good check, not the clock:

| | Session days | Recess days |
|---|---|---|
| Floor votes | Every run, 8am–11pm CT | About every 6 hours |
| Bills | About every 5 hours, 6am–11pm CT | Once a day |

It writes `site/data/ledger.json` and commits only when the data changed. Cloudflare Pages redeploys the `site/` folder on each commit.

## Where data comes from

- [Congress.gov API](https://api.congress.gov/): bill details, actions, cosponsors, House roll calls (beta, fallback only)
- [House Clerk](https://clerk.house.gov/Votes): House roll calls (XML)
- [Voteview](https://voteview.com/data): Senate roll call list (CSV). senate.gov refuses automated clients, so the script doesn't fetch it; vote rows still link to the official senate.gov pages.
- `data/curated.json`: hand-checked fields (blockers, attribution, footnotes). These always override fetched data.

Bills marked **AUTO** on the page were found by the script and haven't been reviewed yet.

## Add or correct a bill

Edit `data/curated.json`. A bill needs only its key, `congress`, `type` and `number`:

```json
"120-hr1234": { "congress": 120, "type": "hr", "number": 1234 }
```

Anything else you add (`status`, `blockers`, `fns`, ...) overrides what the script fetched.

## Vehicle bills

When a bill's number is borrowed to carry another bill's text (H.R. 2347 carrying S. 5653, say), add an entry to `data/vehicles.json`: `bill`, `carries`, `label`, `since` (the day the swap started), a `source` that says so and optional `aka` names people search for it by. The site then shows the vehicle as the bill it carries, with the old bill's details on the card, and counts only votes on the new text.

Congress.gov doesn't mark swaps. `scripts/vehicle_watch.py` reads the Senate press galleries' floor logs three times a day (`.github/workflows/vehicle-watch.yml`) and opens a `vehicle-watch` GitHub issue for each bill they call a "legislative vehicle" that the file doesn't list yet. It never edits the file or the site; close the issue if it isn't a swap.

## What to watch dates

The What to watch tab and the calendar feed at `https://floorvotes.org/watch.ics` (not linked from the page for now) both come from `meta.watch` in `data/curated.json`. Each item has an `id`, a `title`, a `what`, sources in `src` and either a `date` (YYYY-MM-DD, with optional `end` and a `time` in Eastern) or a `when` such as "Early December" if no date is set yet. Undated items show on the page but stay off the calendar until they get a date.

Edit that file on GitHub and the next refresh rebuilds the page data and `site/watch.ics`, so subscribers get the change. Keep the `id` the same when a date moves; calendars use it to update the event instead of adding a second one. Set `watchUpdated` to the day you edited.

## When a Congress ends

Bill and roll call numbers start over every two years, so the page shows one Congress at a time. The first refresh after noon Eastern on Jan 3 of an odd year moves the old one to `site/data/archive/` (`119.json`, `119-rollcalls.json`, `119-cosponsors.json`) and starts the new one empty. Nothing needs to be edited for that. The page lists past Congresses at the top and opens one with `?congress=119`; old links such as `#b-119-hr1` still work.

Bills already sent to the President can be signed after Jan 3 and law numbers come weeks later, so those archived bills are re-read about once a day until they're settled or April 1. An archive is never overwritten.

By hand each January: `meta.calendar` (both chambers' schedules and the funding date), the seat counts and the What to watch dates in `data/curated.json`.

## Secrets

The Congress.gov key lives only in **Settings → Secrets and variables → Actions** as `CONGRESS_API_KEY`. It is never written to a file or printed in logs. Don't commit keys; `.gitignore` blocks `.env` files.

## Run it yourself

```powershell
# normal (non-elevated) PowerShell, from the repo folder
$env:CONGRESS_API_KEY = Read-Host -MaskInput 'Congress API key'
$env:MODE = 'full'
python scripts/fetch.py
```

`MODE=offline` rebuilds from `data/curated.json` with no network or key.

## Tests and checks

- `node --test tests/names.test.mjs` checks bill names, measure codes and state search against real cases (nominations, war powers and rule-overturning resolutions, cut-off Senate titles), plus every title in the current data.
- `python -m unittest discover -s tests` checks the keep rule, roll call discovery and House and Senate vote parsing, with no network calls.
- `node scripts/check.mjs` checks the data itself. It runs after every refresh: warnings go to the run summary, and serious problems (no House tallies, unreadable data, too few bills) fail the run so GitHub sends a notification.

The **Tests** workflow runs all three on every code change. Naming rules live in `site/names.js`, shared by the page, the tests and the check.
