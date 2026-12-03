import assert from 'node:assert/strict';
import { test } from 'node:test';
import { localRedisTarget, redisLayerFiles } from '../src/local-redis.ts';

test('only explicit plain loopback Redis connections opt in to local provisioning', () => {
  assert.deepEqual(localRedisTarget('redis://127.0.0.1:6379', ''), { host: '127.0.0.1', port: 6379 });
  assert.deepEqual(localRedisTarget('redis://localhost', ''), { host: '127.0.0.1', port: 6379 });
  assert.deepEqual(localRedisTarget('redis://[::1]:6380', ''), { host: '::1', port: 6380 });
  for (const url of [undefined, '', 'redis://cache.example:6379', 'rediss://localhost', 'redis://:secret@localhost', 'redis://localhost:0']) {
    assert.equal(localRedisTarget(url, ''), undefined);
  }
  assert.equal(localRedisTarget('redis://localhost', 'false'), undefined);
});

test('layer extraction selects only the Redis executable and direct shared library paths', () => {
  const approved = ['usr/local/bin/redis-server', './lib/ld-musl-x86_64.so.1', 'usr/lib/libssl.so.3', 'usr/local/lib/libmymodule.so'];
  const unapproved = ['/lib/libfake.so', '../lib/libfake.so', 'lib/../libfake.so', 'etc/passwd', 'usr/local/bin/docker-entrypoint.sh', 'lib/subdir/libfake.so'];
  assert.deepEqual(redisLayerFiles([...approved, ...unapproved].join('\n')), approved);
});
