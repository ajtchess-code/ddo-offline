import { fileURLToPath } from 'node:url';

const [major, minor] = process.versions.node.split('.').map(Number);
if (major < 22 || (major === 22 && minor < 18)) {
  console.error(`DDO Offline requires Node.js 22.18 or later. This host is running ${process.version}.`);
  process.exitCode = 1;
} else {
  try {
    process.loadEnvFile(fileURLToPath(new URL('.env', import.meta.url)));
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
  }
  await import('./bootstrap.mjs');
}
