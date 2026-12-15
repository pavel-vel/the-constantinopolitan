export const externalMediaPreferenceKey = "constantinopolitan-external-media-v1";
const allowedEvent = "constantinopolitan:external-media-allowed";
type Preference = "allow" | "block";
let pagePreference: Preference | undefined;

export function externalMediaPreference(): Preference | undefined {
  if (pagePreference) return pagePreference;
  try {
    const saved = localStorage.getItem(externalMediaPreferenceKey);
    return saved === "allow" || saved === "block" ? saved : undefined;
  } catch {
    return undefined;
  }
}

export function setExternalMediaPreference(choice: Preference) {
  const prior = externalMediaPreference();
  pagePreference = choice;
  try {
    localStorage.setItem(externalMediaPreferenceKey, choice);
  } catch {
    // When storage is unavailable, the choice applies to this page only.
  }

  if (choice === "allow") window.dispatchEvent(new Event(allowedEvent));
  else if (prior === "allow") location.reload();
}

export function whenExternalMediaAllowed(load: () => void) {
  if (externalMediaPreference() === "allow") load();
  else window.addEventListener(allowedEvent, load, { once: true });
}
