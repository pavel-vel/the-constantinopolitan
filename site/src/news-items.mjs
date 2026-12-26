const firstMonth = "2026-12";
const placeholders = new Set([
  "Original Facebook post.",
  "Original Bluesky post.",
  "Update shared by the Mary Jaharis Center.",
  "Event from the Byzantine Studies Research Center at Boğaziçi University.",
  "News from Leibniz ScienceCampus Byzantium in Mainz and Frankfurt.",
]);

export function platformFor(url) {
  const host = new URL(url).hostname;
  const matches = domain => host === domain || host.endsWith(`.${domain}`);
  if (matches("bsky.app") || matches("bsky.social")) return "Bluesky";
  if (matches("facebook.com") || host === "fb.watch" || host === "fb.com") return "Facebook";
  if (matches("instagram.com")) return "Instagram";
  if (matches("x.com") || matches("twitter.com") || host === "t.co") return "X";
  if (matches("spotify.com")) return "Spotify";
  return "Web";
}

export function newsForSite(items, copy) {
  // Many back issues were first imported in December. Keep them out of the
  // new archive, then group the remaining stories by the date readers see.
  return items.filter(item => item.first_seen >= firstMonth
    && (item.published || item.event || item.first_seen) >= firstMonth
    // Keep retired imports out of the archive when resuming Bluesky collection.
    && (item.first_seen >= "2026-12-26" || platformFor(item.url) !== "Bluesky"))
    .map(item => {
      const edit = copy[item.id];
      const title = edit?.headline?.trim() || item.headline?.trim() || item.title;
      const summary = edit?.summary?.trim() || item.summary?.trim() || item.description?.trim();
      return {
        ...item,
        title,
        summary: summary && !placeholders.has(summary) && summary !== title ? summary : undefined,
      };
    })
    .sort((a, b) => b.first_seen.localeCompare(a.first_seen)
      || Number(Boolean(b.summary)) - Number(Boolean(a.summary))
      || (b.published || b.first_seen).localeCompare(a.published || a.first_seen));
}
