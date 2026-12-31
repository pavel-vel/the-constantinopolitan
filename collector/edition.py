"""Record the publication slot for the CMS importer, independently of story count."""
import argparse
import json
import os
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen

from .archive import DATA, write_json

WINDOW = DATA / "news-window.json"
SITE = "https://theconstantinopolitan.com"


def visits():
    # Aggregate only. A reporting outage must never hold up publication.
    if not os.getenv("CLOUDFLARE_ANALYTICS_API_TOKEN"):
        return None
    until = datetime.now(timezone.utc).replace(microsecond=0)
    # Web Analytics samples long ranges much more heavily. Add disjoint
    # 24-hour windows in small batches. Never publish a partial total.
    try:
        account = os.environ["CLOUDFLARE_ANALYTICS_ACCOUNT_ID"]
        site = os.environ["CLOUDFLARE_ANALYTICS_SITE_TAG"]
        values = []
        for offset in range(0, 30, 5):
            dates = [(until - timedelta(days=offset + i)).strftime("%Y-%m-%dT%H:%M:%SZ")
                     for i in range(6)]
            groups = "\n".join(
                f'day{i}: rumPageloadEventsAdaptiveGroups(filter: {{siteTag: $site, '
                f'datetime_geq: "{dates[i+1]}", datetime_lt: "{dates[i]}"}} '
                'limit: 1) { sum { visits } }' for i in range(5))
            query = """query Visits($account: String!, $site: String!) {
              viewer { accounts(filter: {accountTag: $account}) {
            """ + groups + " } } }"
            req = Request("https://api.cloudflare.com/client/v4/graphql",
                          data=json.dumps({"query": query, "variables": {"account": account, "site": site}}).encode(),
                          headers={"Authorization": "Bearer " + os.environ["CLOUDFLARE_ANALYTICS_API_TOKEN"],
                                   "Content-Type": "application/json"})
            with urlopen(req, timeout=8) as response:
                result = json.load(response)
            if result.get("errors"):
                raise ValueError("Analytics error")
            days = result["data"]["viewer"]["accounts"][0]
            for i in range(5):
                group = days[f"day{i}"]
                if group == []:
                    continue
                value = group[0]["sum"]["visits"]
                if type(value) is not int or value < 0:
                    raise ValueError("Invalid analytics count")
                values.append(value)
        if values:
            return sum(values)
    except (OSError, KeyError, ValueError, TypeError, IndexError):
        pass
    print("::warning::Cloudflare rolling visit count unavailable.")
    return None


def public_news():
    request = Request(SITE + "/api/news.json", headers={"User-Agent": "Constantinopolitan-Health/1.0"})
    return urlopen(request, timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["record", "check"])
    args = parser.parse_args()
    if args.action == "check":
        with public_news() as response:
            rows = json.load(response)
            if not isinstance(rows, list) or not rows or not all(r.get("id") for r in rows):
                raise SystemExit("Cannot read production News.")
        print(f"Verified {len(rows)} public stories. Rolling visits: {visits()}.")
    else:
        write_json(WINDOW, {"slot": os.environ["NEWS_SLOT"], "visits": visits()})


if __name__ == "__main__":
    main()
