export const discord = {
  roles: {
    support: '1578098609692479538',
    contributor: '1578098611860938893',
    bot: '1578102379100897524',
    administrator: '1578103861015613602',
    developer: '1578103911049465987',
  },
  categories: {
    support: '1578102978261426271',
    bugs: '1578102937249390712',
  },
  channels: {
    support: '1578105367806615634',
    knownBugs: '1578105529291767878',
    bounties: '1578105572862066748',
    reports: '1578105628327678094',
    leaderboard: '1578105602792493220',
    changelog: '1578105909991972944',
    roadmap: '1578105976719015977',
  },
} as const;

export const ranks = [
  { title: 'Initiate', points: 10, primary: 0xdfa477, secondary: 0x93613c, icon: '01-initiate' },
  { title: 'Ranger Scout', points: 30, primary: 0xb7e789, secondary: 0x42855b, icon: '02-ranger-scout' },
  { title: 'Rogue Inquisitive', points: 60, primary: 0xb0d8ff, secondary: 0x4a69bd, icon: '03-rogue-inquisitive' },
  { title: 'Crystal Diviner', points: 100, primary: 0xa3f9f7, secondary: 0x359aac, icon: '04-crystal-diviner' },
  { title: 'Arcane Investigator', points: 150, primary: 0xdfb9ff, secondary: 0x845ade, icon: '05-arcane-investigator' },
  { title: 'Basilisk Tracker', points: 225, primary: 0xffaac8, secondary: 0xbb537b, icon: '06-basilisk-tracker' },
  { title: 'Dragon Slayer', points: 325, primary: 0xffb28c, secondary: 0xdd4357, icon: '07-dragon-slayer' },
  { title: 'Dungeon Delver', points: 450, primary: 0xfdf088, secondary: 0xbf8d35, icon: '08-dungeon-delver' },
  { title: 'Archmage', points: 650, primary: 0xe3c9ff, secondary: 0x708cea, icon: '09-archmage' },
  { title: 'Legend of Eberron', points: 1000, primary: 0xffe8b2, secondary: 0xf38d39, icon: '10-legend-of-eberron' },
] as const;

export const rankFor = (points: number) => ranks.findLast(rank => points >= rank.points);
export const rankName = (title: string) => `Bug Hunter · ${title}`;

export const roadmapStages = [
  { name: 'Planned', value: 'planned' },
  { name: 'In Progress', value: 'in_progress' },
  { name: 'In Testing', value: 'testing' },
  { name: 'Blocked', value: 'blocked' },
  { name: 'Deferred', value: 'deferred' },
  { name: 'Shipped', value: 'shipped' },
] as const;

export type RoadmapStatus = typeof roadmapStages[number]['value'];
