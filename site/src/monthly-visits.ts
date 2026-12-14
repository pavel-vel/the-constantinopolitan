const query = `
  query MonthlyVisits($account: String!, $site: String!, $since: Time!, $until: Time!) {
    viewer {
      accounts(filter: { accountTag: $account }) {
        visits: rumPageloadEventsAdaptiveGroups(
          filter: { siteTag: $site, datetime_geq: $since, datetime_lt: $until }
          limit: 1
        ) {
          sum { visits }
        }
      }
    }
  }
`;

export async function monthlyVisits() {
  const account = import.meta.env.CLOUDFLARE_ANALYTICS_ACCOUNT_ID;
  const site = import.meta.env.CLOUDFLARE_ANALYTICS_SITE_TAG;
  const token = import.meta.env.CLOUDFLARE_ANALYTICS_API_TOKEN;
  if (!account || !site || !token) return undefined;

  const until = new Date();
  const since = new Date(until.getTime() - 30 * 24 * 60 * 60 * 1000);

  try {
    const response = await fetch("https://api.cloudflare.com/client/v4/graphql", {
      method: "POST",
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      body: JSON.stringify({ query, variables: { account, site, since: since.toISOString(), until: until.toISOString() } }),
      signal: AbortSignal.timeout(6000),
    });
    if (!response.ok) throw new Error();
    const result = await response.json();
    const groups = result.data?.viewer?.accounts?.[0]?.visits;
    if (result.errors?.length || !Array.isArray(groups)) throw new Error();
    const visits = groups.length ? groups[0]?.sum?.visits : 0;
    if (!Number.isSafeInteger(visits) || visits < 0) throw new Error();
    return visits as number;
  } catch {
    console.warn("Cloudflare Web Analytics visits could not be refreshed.");
    return undefined;
  }
}
