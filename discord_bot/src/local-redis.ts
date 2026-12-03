import { execFile, spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { createWriteStream } from 'node:fs';
import { access, mkdir, mkdtemp, rename, rm } from 'node:fs/promises';
import { createConnection } from 'node:net';
import { delimiter, join } from 'node:path';
import { Readable, Transform } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import { setTimeout as pause } from 'node:timers/promises';
import { promisify } from 'node:util';

const run = promisify(execFile);
const image = '8.10.3-alpine3.23';
const registry = 'https://registry-1.docker.io/v2/library/redis';
const digestFormat = /^sha256:[a-f0-9]{64}$/;
const libraryDirs = ['lib', 'usr/lib', 'usr/local/lib'];
const serverFile = 'usr/local/bin/redis-server';

type Target = { host: '127.0.0.1' | '::1'; port: number };
type Descriptor = { digest: string; size: number; platform?: { os: string; architecture: string } };

// An explicit loopback URL opts in. External Redis URLs and blank settings use their existing paths.
export function localRedisTarget(url: string | undefined, mode = process.env.DDO_LOCAL_REDIS): Target | undefined {
  if (!url || ['false', '0', 'off'].includes(mode?.trim().toLowerCase() ?? '')) return;
  const target = new URL(url);
  if (target.protocol !== 'redis:' || target.username || target.password ||
      !['localhost', '127.0.0.1', '[::1]'].includes(target.hostname)) return;
  const port = Number(target.port || 6379);
  if (port === 0) return;
  return { host: target.hostname === '[::1]' ? '::1' : '127.0.0.1', port };
}

export function redisLayerFiles(listing: string): string[] {
  return listing.split(/\r?\n/).filter(entry => {
    const path = entry.replace(/^\.\//, '');
    return path === serverFile || /^(?:lib|usr\/lib|usr\/local\/lib)\/[A-Za-z0-9_.+-]+\.so(?:\.[A-Za-z0-9_.+-]+)?$/.test(path);
  });
}

async function dockerFetch(url: string, signal: AbortSignal, headers?: Record<string, string>) {
  const response = await fetch(url, { headers, signal });
  if (!response.ok) throw new Error(`Docker Hub returned HTTP ${response.status}`);
  return response;
}

async function manifest(ref: string, token: string, signal: AbortSignal) {
  const response = await dockerFetch(`${registry}/manifests/${ref}`, signal, {
    Authorization: `Bearer ${token}`,
    Accept: 'application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.docker.distribution.manifest.v2+json',
  });
  const data = await response.text();
  if (digestFormat.test(ref) && `sha256:${createHash('sha256').update(data).digest('hex')}` !== ref) {
    throw new Error('Redis image manifest failed its digest check');
  }
  return JSON.parse(data) as { manifests?: Descriptor[]; layers?: Descriptor[] };
}

async function unpackLayer(layer: Descriptor, token: string, stage: string, signal: AbortSignal) {
  if (!digestFormat.test(layer.digest) || layer.size <= 0 || layer.size > 80 * 1024 * 1024) throw new Error('Unexpected Redis layer descriptor');
  const archive = join(stage, '.layer.tar.gz');
  const response = await dockerFetch(`${registry}/blobs/${layer.digest}`, signal, { Authorization: `Bearer ${token}` });
  if (!response.body) throw new Error('Empty Redis image layer');
  let bytes = 0;
  const hash = createHash('sha256');
  const verify = new Transform({ transform(chunk: Buffer, _, done) {
    bytes += chunk.length;
    if (bytes > layer.size) return done(new Error('Redis image layer exceeded its declared size'));
    hash.update(chunk);
    done(null, chunk);
  } });
  await pipeline(Readable.from(response.body), verify, createWriteStream(archive), { signal });
  if (bytes !== layer.size || `sha256:${hash.digest('hex')}` !== layer.digest) throw new Error('Redis image layer failed its digest check');
  const env = { PATH: process.env.PATH };
  const { stdout } = await run('tar', ['-tzf', archive], { env, signal, maxBuffer: 4 * 1024 * 1024 });
  const files = redisLayerFiles(stdout);
  if (files.length) await run('tar', ['-xzf', archive, '-C', stage, '--', ...files], { env, signal });
  await rm(archive);
}

async function portableRedis(cache: string, signal: AbortSignal) {
  const architecture = { x64: ['amd64', 'x86_64'], arm64: ['arm64', 'aarch64'] }[process.arch as 'x64' | 'arm64'];
  if (process.platform !== 'linux' || !architecture) throw new Error('The bundled Redis installer supports Linux x64 and arm64');
  const [dockerArch, muslArch] = architecture;
  const path = join(cache, `${image}-${dockerArch}`);
  const loader = `lib/ld-musl-${muslArch}.so.1`;
  const command = join(path, loader);
  const args = ['--library-path', libraryDirs.map(dir => join(path, dir)).join(delimiter), join(path, serverFile)];
  try {
    await access(command);
    await access(join(path, serverFile));
    return { command, args };
  } catch { /* The cache is populated after extraction and a version check. */ }

  console.info('Downloading the official Redis image runtime for this container.');
  await mkdir(cache, { recursive: true });
  const stage = await mkdtemp(join(cache, 'install-'));
  try {
    const auth = await dockerFetch('https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/redis:pull', signal);
    const { token } = await auth.json() as { token?: string };
    if (!token) throw new Error('Docker Hub did not provide a pull token');
    const index = await manifest(image, token, signal);
    const platform = index.manifests?.find(item => item.platform?.os === 'linux' && item.platform.architecture === dockerArch);
    if (!platform || !digestFormat.test(platform.digest)) throw new Error('The Redis image has no matching Linux platform');
    const selected = await manifest(platform.digest, token, signal);
    if (!selected.layers?.length) throw new Error('The Redis image has no layers');
    for (const layer of selected.layers) await unpackLayer(layer, token, stage, signal);
    await run(join(stage, loader), ['--library-path', libraryDirs.map(dir => join(stage, dir)).join(delimiter), join(stage, serverFile), '--version'],
      { signal, env: { PATH: process.env.PATH } });
    await rename(stage, path);
    console.info('Installed the Redis runtime in .ddo-runtime/redis.');
    return { command, args };
  } finally {
    // mkdtemp creates a private staging directory directly in the Redis cache.
    await rm(stage, { recursive: true, force: true });
  }
}

function isListening(target: Target): Promise<boolean> {
  return new Promise(resolve => {
    const socket = createConnection(target);
    const done = (available: boolean) => { socket.destroy(); resolve(available); };
    socket.setTimeout(400, () => done(false));
    socket.once('connect', () => done(true));
    socket.once('error', () => done(false));
  });
}

export async function startLocalRedis(url: string | undefined, shutdown: AbortSignal): Promise<void> {
  const target = localRedisTarget(url);
  if (!target || shutdown.aborted || await isListening(target)) return;
  const signal = AbortSignal.any([shutdown, AbortSignal.timeout(75_000)]);
  const env = { PATH: process.env.PATH };
  const system = await run('redis-server', ['--version'], { env, signal, timeout: 2_000 }).then(() => true, () => false);
  const program = system ? { command: 'redis-server', args: [] } : await portableRedis(join(process.cwd(), '.ddo-runtime', 'redis'), signal);
  signal.throwIfAborted();
  const child = spawn(program.command, [...program.args, '--bind', target.host, '--port', String(target.port),
    '--protected-mode', 'yes', '--save', '', '--appendonly', 'no', '--maxmemory', '32mb', '--maxmemory-policy', 'allkeys-lru'],
    { env, signal: shutdown, stdio: ['ignore', 'ignore', 'pipe'] });
  // A failed or stopped cache must never keep the bot process alive.
  child.unref();
  let failure: string | undefined;
  child.stderr?.resume();
  child.on('error', error => { failure = (error as NodeJS.ErrnoException).code || 'spawn error'; });
  child.on('exit', code => { failure = `exit ${code}`; });
  try {
    for (let attempt = 0; attempt < 30; attempt++) {
      if (failure) throw new Error(`Redis exited during startup (${failure})`);
      if (await isListening(target)) {
        console.info(`Local Redis is listening on loopback port ${target.port}.`);
        return;
      }
      await pause(100, undefined, { signal });
    }
    throw new Error('Redis did not open its loopback port');
  } catch (error) {
    child.kill();
    throw error;
  }
}
