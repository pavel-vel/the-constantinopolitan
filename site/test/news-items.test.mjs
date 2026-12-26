import test from 'node:test';
import assert from 'node:assert/strict';
import { newsForSite, platformFor } from '../src/news-items.mjs';
import newsCopy from '../../data/news-copy.json' with { type: 'json' };

const story = {
  id: 'one',
  title: 'Collected headline',
  description: 'Collected description.',
  first_seen: '2026-12-10',
  source: 'library',
  url: 'https://example.org/article',
};

test('editorial text follows the ID and leaves the original and its link intact', () => {
  const edit = { headline: 'Edited title', summary: 'A new detail.' };
  const [row] = newsForSite([Object.freeze(story)], {one: edit});
  assert.deepEqual(row, { ...story, title: edit.headline, summary: edit.summary });
  assert.equal(newsForSite([], {one: edit}).length, 0);
});

test('date added controls order, including across months, without importing old back issues', () => {
  const items = [
    { ...story, first_seen: '2026-11-30' },
    { ...story, published: '2026-11' },
    { ...story, event: '2026-11-30' },
    { ...story, first_seen: '2026-12-01', published: '2026-12', id: 'start' },
    { ...story, first_seen: '2027-01-03', published: '2026-12-01', id: 'later' },
    { ...story, url: 'https://bsky.app/profile/example' },
    { ...story, id: 'no-date' },
  ];
  assert.deepEqual(newsForSite(items, {}).map(row => row.id), ['later', 'no-date', 'start']);
});

test('new items use available copy and skip generic captions or repeated titles', () => {
  assert.equal(newsForSite([story], {})[0].summary, story.description);
  const incoming = { ...story, headline: 'New headline', summary: 'New detail.' };
  const [row] = newsForSite([incoming], {});
  assert.equal(row.title, incoming.headline);
  assert.equal(row.summary, incoming.summary);
  for (const description of [undefined, ' ', story.title, 'Original Facebook post.', 'Update shared by the Mary Jaharis Center.']) {
    assert.equal(newsForSite([{ ...story, description }], {})[0].summary, undefined);
  }
});

test('new Bluesky stories carry their attribution and copy without reviving retired imports', () => {
  const post = { ...story, first_seen:'2026-12-26', published:'2026-12-26',
    description:'Original Bluesky post.', url:'https://bsky.app/profile/spbsuk.bsky.social/post/abc' };
  const old = { ...post, first_seen:'2026-12-12', published:'2026-12-11', id:'legacy' };
  const items = newsForSite([old, post], {one:{headline:'Lecture', summary:'Time and place.'}});
  assert.equal(items.length, 1);
  assert.equal(items[0].summary, 'Time and place.');
  assert.equal(platformFor(items[0].url), 'Bluesky');
  assert.equal(newsForSite([post], {})[0].summary, undefined);
});

test('the attribution platform comes from the original link', () => {
  for (const [host, expected] of [['example.org','Web'], ['www.facebook.com','Facebook'], ['www.instagram.com','Instagram'], ['open.spotify.com','Spotify'], ['instagram.com.example.org','Web']]) {
    assert.equal(platformFor(`https://${host}/post`), expected);
  }
});

test('the public copy file contains only a single headline and optional summary per ID', () => {
  for (const [id, story] of Object.entries(newsCopy)) {
    assert.match(id, /^[0-9a-f]{20}$/);
    assert.ok(story.headline?.trim());
    for (const [key, text] of Object.entries(story)) {
      assert.ok(['headline', 'summary'].includes(key));
      assert.ok(text.trim().length && text.length <= 400);
    }
  }
});
