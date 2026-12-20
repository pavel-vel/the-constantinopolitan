# The Constantinopolitan

*All things Byzantine, in one place.*

The Constantinopolitan brings together lectures, conferences, calls for papers, publications, and other announcements in Byzantine Studies. The static Astro magazine demo is hosted on [GitHub Pages](https://pavel-vel.github.io/the-constantinopolitan/magazine/).

## Run locally

Use Python 3.12 and Node.js 24. From the repository root, install the collector dependencies into a virtual environment and run the offline tests.

```sh
python -m venv .venv
# Activate .venv for your shell first.
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python -m collector --dry-run --strict
```

Run `python -m collector` to refresh `data/archive.json`. Run the site using the saved archive, with or without a fresh collection.

```sh
cd site
npm ci
npm run dev
npm run build
```

Astro serves the project under `/the-constantinopolitan/` locally and on GitHub Pages.

## Dark preview

The [dark preview](https://pavel-vel.github.io/the-constantinopolitan/preview/) adds a Podcasts filter and features *Byzantium & Friends*. To add a new episode to News, post its individual Spotify link in `#newsfeed` and react with ✅. The official Spotify show player loads when opened in the preview.

Edit `data/artwork.json` to change the Instagram selection. The preview chooses one public post each UTC day and loads Instagram’s own embed as it comes into view. Test new post links with Instagram oEmbed before adding them.

## Coverage

| Source | Collection channels |
| --- | --- |
| AIEB | Congress announcements on the association’s homepage. The Mailchimp archive disallows general crawlers. |
| SPBS | Society news RSS and announcements from its public Bluesky feed. |
| SRSB | The society’s events, journal, and supplement listings. Its RSS feed was empty during the audit. |
| Dumbarton Oaks | Current issue of *Dumbarton Oaks Papers*, Byzantine Greek titles in the Medieval Library catalog, and selected announcements from its public Bluesky feed. |
| Mary Jaharis Center | Links to its blog, events and news via the Center’s public Bluesky feed. Selected posts on its website can also be added by hand. |
| The Byzantine Legacy | Original Bluesky posts, with Facebook as the preferred directory link. Facebook-only posts can be added by hand. |
| Byzantine Time Traveller | Editorial records for the creator’s own product announcements and verified Spotify episode links. The History of Byzantium remains a directory recommendation. |
| Byzantine Painting | Curate original Instagram post links for News or the Magazine when a post can be verified. |

For an announcement shared exclusively on Facebook or in a newsletter, add an editorial record to `data/manual.json`. Use the organizing institution’s public URL when available, or link directly to the public announcement. Use a short description in your own words. Here is an example of a record shape.

```json
{
  "source": "srsb",
  "title": "Title from the announcement",
  "category": "lecture",
  "url": "https://example.org/lecture",
  "description": "Lecture by the announced speaker in the society’s series.",
  "published": "2026-12-10",
  "event": "2026-12-15"
}
```

The source keys live in `data/sources.json`. Use `lecture`, `conference`, `publication`, `call`, or `announcement`. The two dates are optional. Supply only the date precision the source gives. Keep descriptions factual and use the original links for full text, flyers, images, and registration details.

## Collection and troubleshooting

- Python fetches allowlisted HTTPS origins with the `ByzNews` user agent. It checks each origin’s `robots.txt`, honors crawl delays, and checks redirect destinations. An unavailable robots file caused by a server or connection error skips the channel for that run.
- Each channel in `collector/adapters.py` returns the same `Entry` fields. The archive merges canonical URLs and matching dated titles, preserves existing records after source failures, and strips common tracking parameters. Metadata includes the first date a record was collected when its original date is unavailable.
- To add a source, register its origin in `collector/transport.py`, add its metadata to `data/sources.json`, and add a route and parser in `collector/adapters.py`. Include a small offline parsing fixture or test. Check the source policies before enabling automated collection.
- GitHub Actions runs at **04:19 and 16:19 UTC**, on pushes to `main`, and on manual runs. The job tests collection, refreshes the archive, builds Astro, and publishes to Pages. It commits the archive only when its content changes. The workflow uses GitHub’s automatically issued credentials.
- In GitHub, look under **Actions → Collect and publish** for per-channel item counts and warnings. An empty parse for a normally populated website is reported as a channel failure. A Bluesky feed with accessible posts can legitimately yield no relevant announcements. Use `python -m collector --dry-run --strict` for a live check, and run the workflow manually to recover a delayed or skipped collection.

Google Cloud Scheduler triggers collection at 10:42 and 18:19 in Europe/Sofia. In Cloud Scheduler, check the last attempt for the midday or evening job. In GitHub Actions, a scheduled dispatch runs Collect and publish with **Send the real collection result to Slack** enabled. The Slack receipt includes the result even when zero links were found.

## News stories

The Magazine News page and site search use the archive from December 2026 onward. An item's publication date determines whether it predates the cutoff. Without one, the site checks the event date, then the date added. Weeks and months follow the date added. Older records stay in the collector for matching and for earlier Magazine issues.

To edit a story, find its ID in `data/archive.json` and add a single `headline` and optional `summary` under that ID in `data/news-copy.json`. Keep review notes private. The source name links to the original URL. New stories without an edit use their collected title and description, skipping duplicate or placeholder text. A normal site build picks up changes. Run `node --test site/test/news-items.test.mjs` with Node 24 to check the copy and archive rules.

## News browser alerts

Configure a dedicated OneSignal Web Push app using Custom Code and the GitHub Pages origin. Set the repository Actions variable `PUBLIC_ONESIGNAL_APP_ID` and the Actions secret `ONESIGNAL_REST_API_KEY`. The app ID is public. Keep the REST key in Actions secrets. Deploy once to serve the worker at `/the-constantinopolitan/push/OneSignalSDKWorker.js`, then opt in from News on the deployed site. The preview shows the opt-in copy without requesting a browser permission when the app ID is absent.

GitHub Actions reserves at most two alert batches per UTC day. Each run compares archive IDs before and after collection, so unchanged records and empty runs produce no alert. Alerts are sent only after Pages publishes the matching archive. If an alert request fails, rerun the workflow that day to reuse its OneSignal idempotency key.

## On this day

Create a dedicated Google Calendar under the project account. Make that calendar public with event details and use all-day events for historical anniversaries. Set anniversaries to repeat yearly as needed. Put the calendar ID in the GitHub Actions variable `ON_THIS_DAY_CALENDAR_ID` and a Google Calendar API key in the Actions secret `GOOGLE_CALENDAR_API_KEY`. Restrict the key to Google Calendar API. The build reads the calendar and News displays events for the current date in Europe/Sofia. To add a reference, select a name, place, or event in the Google Calendar description and use Insert link with an HTTPS address. Pick the most relevant article or section and link the first mention once. The links appear in News after the next site publish and open in a new tab.

Run `ON_THIS_DAY_SAMPLE=1 npm --prefix site run dev` to see a sample on the News page without connecting Google Calendar. The sample flag works only on the dev server.
