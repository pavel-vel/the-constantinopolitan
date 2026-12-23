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
| SPBS | Society news RSS and public Facebook announcements for review. |
| SRSB | The society’s events, journal, and supplement listings. Its RSS feed was empty during the audit. |
| Dumbarton Oaks | Current issue of *Dumbarton Oaks Papers*, Byzantine Greek titles in the Medieval Library catalog, and selected announcements from its public Bluesky feed. |
| Mary Jaharis Center | Links to its blog, events and news via the Center’s public Bluesky feed. Selected posts on its website can also be added by hand. |
| The Byzantine Legacy | Public Facebook posts for review. |
| Byzantine Time Traveller | Public Facebook posts for editorial selection. Only the creator’s own product announcements are eligible. |
| The History of Byzantium | Public Facebook posts for review. Spotify episodes are selected by hand. |
| The Hidden Face of Istanbul | Public Facebook posts about the history, monuments and archaeology of Istanbul. |
| Byzantine Painting | Curate original Instagram post links for News or the Magazine when a post can be verified. |

Facebook subscriptions use FetchRSS. The collection step reads the GitHub Actions secret `FETCHRSS_FEEDS`, a JSON object keyed by source slug. Each value has a private `url` (the HTTPS .rss subscription) and a string `page_id` (the numeric author path from a verified Facebook post). Leave the option to replace post URLs with external links off. Unconfigured or unrecognised pages log a channel warning and do not prevent other sources from running. On the free plan, a week without requests can delete a feed. Recreate it in My Feeds and replace its entry in the secret. Never commit the subscription URLs.

For a missing announcement on Facebook or in a newsletter, add an editorial record to `data/manual.json`. Use the organizing institution’s public URL when available, or link directly to the public announcement. Use a short description in your own words. Here is an example of a record shape.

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
- GitHub Actions runs on pushes to `main` and workflow dispatches from Cloud Scheduler or a maintainer. The job tests collection, refreshes the archive, builds Astro, and publishes to Pages. It commits the archive only when its content changes. The workflow uses GitHub’s automatically issued credentials.
- In GitHub, look under **Actions → Collect and publish** for per-channel item counts and warnings. An empty parse for a normally populated website is reported as a channel failure. A Bluesky feed with accessible posts can legitimately yield no relevant announcements. Use `python -m collector --dry-run --strict` for a live check, and run the workflow manually to recover a delayed or skipped collection.

Google Cloud Scheduler triggers collection at 10:42 and 18:19 in Europe/Sofia. In Cloud Scheduler, check the last attempt for the midday or evening job. In GitHub Actions, a scheduled dispatch runs Collect and publish with **Send the real collection result to Slack** enabled. The Slack receipt includes the result even when zero links were found.

## News stories

The Magazine News page and site search use the archive from December 2026 onward. An item's publication date determines whether it predates the cutoff. Without one, the site checks the event date, then the date added. Weeks and months follow the date added. Older records stay in the collector for matching and for earlier Magazine issues.

To edit a story, find its ID in `data/archive.json` and add a single `headline` and optional `summary` under that ID in `data/news-copy.json`. Keep review notes private. The source name links to the original URL. New stories without an edit use their collected title and description, skipping duplicate or placeholder text. A normal site build picks up changes. Run `node --test site/test/news-items.test.mjs` with Node 24 to check the copy and archive rules.

## Automated News drafts

The existing collection runs can request one headline and one short summary per new link from GPT-5.4 mini via the OpenAI Responses API. Drafting is off by default.

1. In GitHub Actions, add a project API key as the repository secret `OPENAI_API_KEY`. Never save a key in the repository or a workflow input.
2. Run **Test News editor** to check the workflow offline. Check **Allow one billable OpenAI request** only when ready for a paid test. This validates a single published story and prints no draft in the public logs. Neither test sends Slack messages, changes the archive or publishes the site.
3. Set the repository Actions variable `OPENAI_NEWS_ENABLED` to `true` to enable drafts on real collection receipts. Remove the variable to stop new calls. Decisions on existing drafts still work. Ordinary pushes and site builds make no OpenAI requests.

Each collection receipt can make up to five OpenAI calls. Total charges depend on token usage. The editor sends up to 6,500 bytes of public evidence per story, plus the instructions and source details. It requests up to 900 output tokens with `store: false`. Longer RSS entries and captions are held in a temporary runner file. For suitable pages the collector can read the original article under its existing host and robots rules. Previously delivered links are skipped unless an approved link without copy is explicitly marked with request_edit for one follow-up in its original thread. No audio, Slack discussions or approval history go to the model.

- Review the draft against the original link in Slack. ✅ accepts the link and its exact draft at the next review. ❌ declines both. The public queue holds a fingerprint of the draft until review. Only approved copy goes into `data/news-copy.json`. An existing hand edit wins.
- **No draft** means the original link can still be approved. This happens for thin evidence, failed validation or service errors. Overflow waits for a later collection. An excerpt check and a check for unsupported numbers help catch errors. The editor still needs to check the facts.
- A calendar preview accompanies the draft when the source explicitly dates an upcoming event or deadline. ✅ approves both, 📰 approves News only and ❌ declines both. Use one reaction. A warning means uncertain dates need manual review. Only verified rows shown to the editor are eligible for automatic insertion in Events. Pending dates and source excerpts are excluded from the public review file.
- For Spotify, approve an episode link in the News channel as usual. Where public episode notes are available, a separate reply may offer copy. React to the reply with ✅ to use it or ❌ to keep the original listing.

For a local preview, run `python -m collector.news_editor 4e0a9748908c6d6e7faa` to see the request using the archived description offline. To test with a full university announcement, set `OPENAI_API_KEY` in your environment and run `python -m collector.news_editor eb475e9f733b56689c69 --live` for one billable draft in your terminal. Neither command changes files or sends messages.

## News browser alerts

Configure a dedicated OneSignal Web Push app using Custom Code and the GitHub Pages origin. Set the repository Actions variable `PUBLIC_ONESIGNAL_APP_ID` and the Actions secret `ONESIGNAL_REST_API_KEY`. The app ID is public. Keep the REST key in Actions secrets. Deploy once to serve the worker at `/the-constantinopolitan/push/OneSignalSDKWorker.js`, then opt in from News on the deployed site. The preview shows the opt-in copy without requesting a browser permission when the app ID is absent.

GitHub Actions reserves at most two alert batches per UTC day. Each run compares archive IDs before and after collection, so unchanged records and empty runs produce no alert. Alerts are sent only after Pages publishes the matching archive. If an alert request fails, rerun the workflow that day to reuse its OneSignal idempotency key.

## On this day

Create a dedicated Google Calendar under the project account. Make that calendar public with event details and use all-day events for historical anniversaries. Set anniversaries to repeat yearly as needed. Put the calendar ID in the GitHub Actions variable `ON_THIS_DAY_CALENDAR_ID` and a Google Calendar API key in the Actions secret `GOOGLE_CALENDAR_API_KEY`. Restrict the key to Google Calendar API. The build reads the calendar and News displays events for the current date in Europe/Sofia. To add a reference, select a name, place, or event in the Google Calendar description and use Insert link with an HTTPS address. Pick the most relevant article or section and link the first mention once. The links appear in News after the next site publish and open in a new tab.

Run `ON_THIS_DAY_SAMPLE=1 npm --prefix site run dev` to see a sample on the News page without connecting Google Calendar. The sample flag works only on the dev server.
