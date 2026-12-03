export const reportCategories = ['launcher', 'installation', 'character', 'quest', 'combat', 'loot', 'other'] as const;
export const reviewStates = ['submitted', 'needs_info', 'confirmed', 'unreproduced', 'duplicate', 'fixed'] as const;
export const ticketCategories = ['installation', 'account', 'gameplay', 'other'] as const;
export const difficulties = ['beginner', 'standard', 'advanced'] as const;
export const labelFor = (value: string) => value.replaceAll('_', ' ').replace(/^./, initial => initial.toUpperCase());
