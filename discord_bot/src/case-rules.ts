const common = new Set(['the','and','after','from','with','when','into','that','will','this','does','only','game','offline','issue','bug','can','not','ddo']);
const vocabulary: Record<string, string> = { crashes: 'crash', crashing: 'crash', crashed: 'crash', frozen: 'freeze', freezes: 'freeze', hangs: 'freeze', hang: 'freeze', stuck: 'freeze', logon: 'login', signin: 'login', logging: 'login', loading: 'load', loaded: 'load', loads: 'load', quests: 'quest', inventory: 'inventory', equipment: 'equip', equipped: 'equip' };

function terms(text: string) {
  return [...new Set((text.toLowerCase().match(/[a-z0-9]{3,}/g) ?? []).filter(word => !common.has(word)).map(word => vocabulary[word] ?? word))];
}

export function duplicateSuggestions<T extends { title: string }>(query: string, items: T[]): T[] {
  const requested = terms(query);
  if (!requested.length) return [];
  const candidates = items.map(item => ({ item, tokens: terms(item.title) }));
  const frequency = new Map(requested.map(word => [word, candidates.filter(item => item.tokens.includes(word)).length]));
  return candidates.map(({ item, tokens }) => {
    const overlap = requested.filter(word => tokens.includes(word));
    const weight = overlap.reduce((sum, word) => sum + Math.log(2 + candidates.length / (1 + (frequency.get(word) ?? 0))), 0);
    const exact = requested.join(' ') === tokens.join(' ');
    return { item, score: !exact && overlap.length < 2 ? 0 : weight / Math.sqrt(requested.length * Math.max(tokens.length, 1)) };
  }).filter(row => row.score >= 0.55).sort((a, b) => b.score - a.score).slice(0, 3).map(row => row.item);
}

export function redact(text: string): string {
  return text
    .replace(/\b(?:github_pat_[A-Za-z0-9_]+|gh[pousr]_[A-Za-z0-9_]+|mfa\.[A-Za-z0-9_-]+)\b/g, '[redacted token]')
    .replace(/\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+/gi, '[redacted authorization]')
    .replace(/\b(?:token|password|secret|authorization|login_ticket|api[_ -]?key)\s*[:=]\s*(?:"[^"\r\n]*"|'[^'\r\n]*'|\S+)/gi, '[redacted credential]')
    .replace(/\b[A-Z]:\\Users\\[^\\\r\n]+/gi, '[local user directory]')
    .replace(/\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b/g, '[redacted email]');
}

