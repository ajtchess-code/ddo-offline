import { createHmac, timingSafeEqual } from 'node:crypto';

export function validWebhook(body: Buffer, signature: string | undefined, secret: string): boolean {
  if (!secret || !/^sha256=[a-f0-9]{64}$/i.test(signature ?? '')) return false;
  return timingSafeEqual(Buffer.from(signature!.slice(7),'hex'),createHmac('sha256',secret).update(body).digest());
}

