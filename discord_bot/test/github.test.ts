import assert from 'node:assert/strict';
import { test } from 'node:test';
import { GitHub, githubLogin, hasLinkCode, mergedBy, reportMarker } from '../src/github.ts';

const player = { id: 42, login: 'player-one', type: 'User' };
const pull = { number: 7, merged_at: '2026-12-03T10:00:00Z', updated_at: '2026-12-03T10:01:00Z', user: player };

test('merge credit requires the original numeric GitHub identity and a merged PR', () => {
  assert.equal(mergedBy(pull, '42'), true);
  assert.equal(mergedBy({ ...pull, user: { ...player, login: 'renamed' } }, '42'), true);
  assert.equal(mergedBy(pull, '99'), false);
  assert.equal(mergedBy({ ...pull, merged_at: null }, '42'), false);
  assert.equal(mergedBy({ ...pull, user: { ...player, type: 'Bot' } }, '42'), false);
});

test('verification matches a whole bio token and restricts the profile lookup path', () => {
  assert.equal(githubLogin(' player-one '), 'player-one');
  assert.throws(() => githubLogin('../repos'));
  assert.equal(hasLinkCode({ ...player, bio: 'Play DDO! ddo-link-123' }, 'ddo-link-123'), true);
  assert.equal(hasLinkCode({ ...player, bio: 'ddo-link-1234' }, 'ddo-link-123'), false);
});

test('publication recovery skips copied markers and finds the original across GitHub pages', async t => {
  const marker = reportMarker('100000000000000000', 9);
  const fakeFetch = t.mock.method(globalThis, 'fetch', async (url: string) => {
    if (url.endsWith('/user')) return Response.json({ id: 84 });
    if (new URL(url).searchParams.get('page') === '1') {
      return Response.json([{ number: 13, body: marker, user: player }], { headers: { link: '<https://example.test>; rel="next"' } });
    }
    return Response.json([{ number: 14, body: `Public details\n${marker}`, user: { id: 84 } }]);
  });
  const result = await new GitHub('stub').findReportIssue(marker, new Date('2026-12-03T00:00:00Z'));
  assert.equal(result?.number, 14);
  assert.equal(fakeFetch.mock.callCount(), 3);
});

test('merge polling follows pages and stops when updates predate the cursor', async t => {
  const fakeFetch = t.mock.method(globalThis, 'fetch', async (url: string) => {
    const page = new URL(url).searchParams.get('page');
    const headers = { link: '<https://example.test>; rel="next"' };
    if (page === '1') return Response.json([pull, { ...pull, number: 8, merged_at: null }], { headers });
    return Response.json([{ ...pull, number: 9, updated_at: '2026-11-25T00:00:00Z' }], { headers });
  });
  const seen: number[] = [];
  for await (const result of new GitHub('stub').recentMerges(new Date('2026-12-01T00:00:00Z'))) seen.push(result.number);
  assert.deepEqual(seen, [7]);
  assert.equal(fakeFetch.mock.callCount(), 2);
});
