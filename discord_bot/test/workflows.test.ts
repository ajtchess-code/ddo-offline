import assert from 'node:assert/strict';
import { createHmac } from 'node:crypto';
import { test } from 'node:test';
import { duplicateSuggestions, redact } from '../src/case-rules.ts';
import { validWebhook } from '../src/webhook-signature.ts';

test('duplicate suggestions recognize symptoms and location across different phrasing',()=>{
  const cases=[{title:'Launcher freezes loading Korthos crypt'},{title:'Launcher settings dialog stays open'},{title:'Combat spell selection broken'}];
  assert.equal(duplicateSuggestions('Launcher hangs when loading the Korthos crypt',cases)[0],cases[0]);
  assert.equal(duplicateSuggestions('Launcher',cases).length,0);
});

test('redaction strips common credential and identification formats',()=>{
  const source='token=hiddenValue\nBearer ddotoken\nC:\\Users\\Alice\\Game\nghp_abcdef1234\nAlice@example.com\nKorthos';
  const publicText=redact(source);
  assert.doesNotMatch(publicText,/hiddenValue|ddotoken|Alice|ghp_abcdef1234/);
  assert.match(publicText,/Korthos/);
});

test('GitHub signatures protect the exact request body and shared secret',()=>{
  const body=Buffer.from('{"action":"closed"}');
  const signature='sha256='+createHmac('sha256','shared-key').update(body).digest('hex');
  assert.equal(validWebhook(body,signature,'shared-key'),true);
  assert.equal(validWebhook(Buffer.from('{"action":"opened"}'),signature,'shared-key'),false);
  assert.equal(validWebhook(body,'sha256=bad','shared-key'),false);
  assert.equal(validWebhook(body,signature,'different-key'),false);
});
