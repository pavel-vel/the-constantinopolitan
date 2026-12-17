import type { ImageMetadata } from "astro";

const images = import.meta.glob<{ default: ImageMetadata }>("./card-artwork/*.jpg", { eager: true });

export function issueArtwork(post: string | undefined) {
  const shortcode = post && /^https:\/\/www\.instagram\.com\/p\/([\w-]+)\/$/.exec(post)?.[1];
  return shortcode ? images[`./card-artwork/${shortcode}.jpg`]?.default : undefined;
}
