# The Constantinopolitan

*All things Byzantine, in one place.*

The Constantinopolitan brings together lectures, conferences, calls for papers, publications, and other announcements in Byzantine Studies. [Read the magazine](https://theconstantinopolitan.com/). This repository collects and reviews News for the production site.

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

Astro serves the project under `/the-constantinopolitan/` for the legacy local demo.

## Dark preview

The [dark preview](https://pavel-vel.github.io/the-constantinopolitan/preview/) adds a Podcasts filter and features *Byzantium & Friends*. The scheduled collector sends episodes from both monitored shows to Slack for review. The official Spotify show player loads when opened in the preview.

Edit `data/artwork.json` to change the Instagram selection. The preview chooses one public post each UTC day and loads Instagram’s own embed as it comes into view. Test new post links with Instagram oEmbed before adding them.

## Coverage

| Source | Collection channels |
| --- | --- |
| AIEB | Congress announcements on the association’s homepage. The Mailchimp archive disallows general crawlers. |
| SPBS | Society news RSS plus @spbsuk.bsky.social. Prefer the society’s own article when linked. |
| SRSB | The society’s events, journal, and supplement listings. Its RSS feed was empty during the audit. |
| Dumbarton Oaks | Byzantine Studies events, current issue of *Dumbarton Oaks Papers*, Byzantine Greek titles in the Medieval Library catalog, and Byzantine topics from @dumbartonoaks.bsky.social. |
| Mary Jaharis Center | The Center’s own site links shared by @mjcbac.bsky.social, plus direct event checks and the East of Byzantium partner series. |
| Oxford Byzantine Society | Weekly Byzness bulletin. New issues with recognizable headings yield individual notices. |
| Boğaziçi University | Recent and upcoming Byzantine Studies events. |
| Leibniz ScienceCampus Mainz | News listings for Byzantine Studies. |
| The Byzantine Legacy | Original posts from @thebyzantinelegacy.bsky.social. |
| Byzantine Time Traveller | Public Facebook posts for editorial selection. Only the creator’s own product announcements are eligible. |
| Byzantium & Friends | Official Podbean RSS, including episode titles and show notes. |
| The History of Byzantium | The official Acast RSS listed on Podbean, plus public Facebook posts for review. |
| The Hidden Face of Istanbul | Public Facebook posts about the history, monuments and archaeology of Istanbul. |
| Byzantine Painting | Three latest Instagram posts per account from @byzantinepainting and @contemporarybyzantinepainting. |
| CAS Sofia | Byzantine seminars from the centre’s public Google Calendar subscription, with direct listings, iCalendar and RSS as fallbacks. |
| Institute for Byzantine Studies, Belgrade · Mount Athos Center · Orient & Méditerranée · AISEES | Institute feeds, Balkan research, seminars, fieldwork and funding. |
| National Hellenic Research Foundation · North of Byzantium · Istanbul Research Institute | Section news and events, programme listings and North of Byzantium newsletters. |
| Museum of Byzantine Culture · EKBMM · Pera Museum | Museum events, exhibitions and monument conservation. |
| The Byzantine Review · Byzantine and Modern Greek Studies · Byzantinische Zeitschrift | Book reviews, Cambridge FirstView and journal issue announcements. Crossref supplies issue metadata when necessary. |
| Independent Research | Public feeds from Liturgica Byzantino-Slavica, Among the Ruins and Βυζάντιο explained. Review Byzantine book listings and individual notices separately, with links back to the original post. |
| Medievalists.net · Anatolian Archaeology · Archaeology Magazine · Arkeofili | Byzantium features and relevant archaeological reporting. |

The CAS subscription is separate from the publication’s Events calendar. Keep `CAS_SOFIA_CALENDAR_ID` set to the imported CAS calendar and `GOOGLE_CALENDAR_API_KEY` restricted to Calendar API. The collector reads public listings only. It checks CAS event identifiers, normalises times to Sofia and uses CAS short links for consistent matching across sources. The subscription may lag the original. A matching seminar goes through regular Slack review. The collection step never writes to the website calendar.

Independent Research uses the publishers' public RSS feeds. GitHub reads them through the fixed publication reader configured by the `RESEARCH_READER` Actions secret. Local checks use the same feeds directly. The same robots rules, first-run baseline, topic checks and shared review limits apply in both cases.

For the listings in `collector/expanded.py`, the first successful scheduled read of each listing saves existing links as private fingerprints. A failed read never sets that baseline. A readable listing with no relevant items is quiet. Diagnostics do not change the baseline or the review queue. Broad feeds must match topic and region rules before drafting. The editor summarises foreign-language evidence in English in the same request and checks supporting quotes against the original. The collector treats newsletters as leads. It splits supported roundups into individual entries, checks recognised publisher links and keeps a private reference to the roundup. Recognised standalone digests and tagged repeat podcasts are skipped. Where an original book page is unavailable, the collector can use chapter titles for the same DOI, ISBN and parent title from Crossref. Unverified items need editing in Slack.

Facebook subscriptions use FetchRSS. The Actions secret `FETCHRSS_FEEDS` maps each source slug to a private HTTPS `url` and a string `page_id` from a verified Facebook author path. Keep original Facebook links enabled. Never commit subscription URLs. A free snapshot may lag a post by a day and has a limited item window. A week without requests can delete a feed. Recreate it in My Feeds and update the secret if needed.

Bluesky collection uses the public author feed. The three accounts switched from Facebook on 26 December 2026 start on that UTC date, with verified account IDs and no backlog. Original captions can support drafts. Reposts and replies are excluded. Mary Jaharis continues to supply first-party links only.

For a missing announcement on social media or in a newsletter, add an editorial record to `data/manual.json`. Use the organizing institution’s public URL when available, or link directly to the public announcement. Use a short description in your own words. Here is an example of a record shape.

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
- Google Cloud Scheduler dispatches **Collect and publish** in Europe/Sofia. The half-hour job runs at 09:30 and 18:30 and the hour job at 10:00 and 18:00. The workflow uses the dispatch time to select the phase.
- At 09:30 and 18:00, collection sends new drafts to Slack and saves the queue privately. At 10:00 and 18:30, publication reads decisions and commits only approved stories. Undecided items wait for a later sweep. The private importer waits for the matching edition before updating the CMS, production News and Events.
- The public News RSS feed follows the approved reader after each publication.
- To separate editorial review, invite the existing editorial Slack app to the workspace's own #opportunities channel. Set the Actions secret **SLACK_OPPORTUNITIES_CHANNEL_ID** to its channel ID. The same bot handles both channels. The webhook test is unrelated. Dispatch **check-channel** to confirm access without sending messages.
- The collector drafts each item once and uses the board's local classification rules to route it. Each channel has its own review thread. The private queue keeps the channel ID with the message timestamp. Earlier threads stay in #newsfeed. Both channels feed the existing approval export. Removing the optional channel setting returns fresh discoveries to #newsfeed.
- Each collection sends a short receipt to #opportunities when there is nothing to review there, including on News-only runs. The receipt flags deferred links or a sorting failure. Publication sweeps skip this step. The health totals count individual checks, grouped by source ID. The public directory can show a separate card for a social account or a manually curated podcast.
- Dispatch **sources** for live read-only diagnostics. The Actions summary shows item counts, the latest publication date when known, Facebook snapshot times, skipped posts and alternate hosts. This mode does not contact Slack, the review store or the AI editor.
- During collection, Slack receipts link to the report. The report distinguishes healthy, quiet and broken channels. Quiet means a readable channel with no eligible items, a listing unchanged for over 36 hours, or a Facebook snapshot or latest Bluesky original older than 36 hours. Only broken channels alert on failure, a change in the problem or recovery. A broken check includes an unreadable or malformed feed, incorrect author, invalid timestamp or a previously observed newest post disappearing behind older entries. An author deleting a post can also explain that last case. The collector stores the newest original timestamp and a digest of listing contents in private review storage. Read-only diagnostics do not read this history. A post never returned by the provider cannot be detected from that feed alone.
- If Slack does not confirm a review reply, the collector checks the original thread for its own matching link and draft. A matching reply keeps its existing reactions. Incomplete reads and ambiguous matches stay on hold. Only a verified absence permits a later retry, with any new draft subject to the same budget.
- Dispatch **check** for offline tests, private history validation, a read-only check of uncertain Slack deliveries and an aggregate analytics read. **Collect** sends real proposals. Manual **publish** updates the approved archive. Run the private CMS import manually for immediate delivery. Code pushes do not publish.


## News stories

The Magazine News page and site search use the archive from December 2026 onward. An item's publication date determines whether it predates the cutoff. Without one, the site checks the event date, then the date added. Weeks and months follow the date added. Older records stay in the collector for matching and for earlier Magazine issues.

To edit a story, find its ID in `data/archive.json` and add a single `headline` and optional `summary` under that ID in `data/news-copy.json`. Keep review notes private. The source name links to the original URL. New stories without an edit use their collected title and description, skipping duplicate or placeholder text. A normal site build picks up changes. Run `node --test site/test/news-items.test.mjs` with Node 24 to check the copy and archive rules.

## Automated News drafts

The existing collection runs can request one headline and one short summary per new link from GPT-5.4 mini via the OpenAI Responses API. Drafting is off by default.

1. In GitHub Actions, add a project API key as the repository secret `OPENAI_API_KEY`. Never save a key in the repository or a workflow input.
2. Run **Test News editor** to check the workflow offline. Check **Allow one billable OpenAI request** only when ready for a paid test. This validates a single published story and prints no draft in the public logs. Neither test sends Slack messages, changes the archive or publishes the site.
3. Set the repository Actions variable `OPENAI_NEWS_ENABLED` to `true` to enable drafts on real collection receipts. Remove the variable to stop new calls. Decisions on existing drafts still work. Ordinary pushes and site builds make no OpenAI requests.

Each collection normally sends up to 15 links across News and Opportunities. When the preceding collection left unsent links and more than 15 are waiting, the next batch can grow to 40. Reviews already in Slack do not increase the limit. Four of every five places go to the freshest stories by publication date (or discovery date when unavailable). Every fifth goes to the longest wait. Slack shows when each link was added and the original publication date when known. After two consecutive collections leave links undelivered, the News channel gets one warning. The warning resets when the queue clears. Links already in Slack awaiting a decision do not count.

The same ceiling applies to all OpenAI calls, including requested edits. The drafting window is 150 seconds normally and 300 seconds during catch-up. The private review store records aggregate token counts, cached inputs, model and limit for each run attempt in `news-usage.json`. Held drafts can consume tokens. Skipped calls cost nothing. Total charges depend on token usage. The editor sends up to 6,500 bytes of public evidence per story, plus the instructions and source details. It requests up to 900 output tokens with `store: false`. Longer RSS entries and captions are held in a temporary runner file. For suitable pages the collector can read the original article under its existing host and robots rules. Previously delivered links are skipped unless an approved link without copy is explicitly marked with request_edit for one follow-up in its original thread. No audio, Slack discussions or approval history go to the model.

- Review the draft against the original link in Slack. ✅ accepts the link and its exact draft at the next review. ❌ declines both. The private queue holds a fingerprint of the draft until review. Only approved copy goes into `data/news-copy.json`. Existing hand edits take precedence.
- **✏️ Needs editing** holds an automatically collected item out of publication when the source is thin, a check fails or drafting is unavailable. A ✅ on that item alone cannot publish it. To supply copy, reply in the same thread using the exact `Edit …` code from the item on line one, a headline on line two (up to 160 characters) and a summary on line three (up to 400). Use plain text without links. Add ✅ to your own reply to approve it for the next sweep. The most recent matching reply from the designated editor takes precedence. An ❌ on the collector’s item declines the story. Direct top-level links submitted by the editor follow the existing manual approval process.
- A calendar preview accompanies the draft when a source gives an upcoming event date, registration opening or deadline. The opening is the first day people can register. ✅ approves News and all previewed dates, 📰 approves News only and ❌ declines both. Use one reaction. A warning means uncertain dates need manual review. Only verified rows shown to the editor are eligible for automatic insertion in Events. Pending dates and source excerpts are excluded from the public review file.
- Podcast feeds use the News archive start date (1 December 2026). The editor receives the title, host, duration when available, and show notes. A matching book catalogue entry may supply additional context about the book. No audio is downloaded. Normal Slack approval publishes the drafted episode.
- For other shows, approve a Spotify episode link in the News channel as usual. Where public episode notes are available, a separate reply may offer copy. React to the reply with ✅ to use it or ❌ to keep the original listing.

For a local preview, run `python -m collector.news_editor 4e0a9748908c6d6e7faa` to see the request using the archived description offline. To test with a full university announcement, set `OPENAI_API_KEY` in your environment and run `python -m collector.news_editor eb475e9f733b56689c69 --live` for one billable draft in your terminal. Neither command changes files or sends messages.

## News RSS

The public reader serves [the News feed](https://theconstantinopolitan.com/news/rss.xml) from the current published stories. The collector records the publication slot and aggregate visit count in data/news-window.json. The importer takes the approval export and marker from the same commit, including on quiet days. RSS needs no delivery job or API credentials.

## On this day

Create a dedicated Google Calendar under the project account. Make that calendar public with event details and use all-day events for historical anniversaries. Set anniversaries to repeat yearly as needed. Put the calendar ID in the GitHub Actions variable `ON_THIS_DAY_CALENDAR_ID` and a Google Calendar API key in the Actions secret `GOOGLE_CALENDAR_API_KEY`. Restrict the key to Google Calendar API. The build reads the calendar and News displays events for the current date in Europe/Sofia. To add a reference, select a name, place, or event in the Google Calendar description and use Insert link with an HTTPS address. Pick the most relevant article or section and link the first mention once. The links appear in News after the next site publish and open in a new tab.

Run `ON_THIS_DAY_SAMPLE=1 npm --prefix site run dev` to see a sample on the News page without connecting Google Calendar. The sample flag works only on the dev server.
