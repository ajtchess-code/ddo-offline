# The Grotto: what the live capture says the server must send

Decoded from the scrubbed live session (Shipwreck Shore → The Grotto → Korthos Village).
The full event list is in `data/reference/grotto_live_script.json`. It covers every dialogue window,
objective update, banner and non-combat system line, with its time and resolved text.

## How strings travel on the wire

A game string is never sent as text. It is sent as a reference: **`<u32 token_id><u32 table_did>`**,
where table DIDs are `0x25xxxxxx`. Token IDs repeat across the 2,073 string tables, so **both values
must match**. Looking up by token alone produced plausible but wrong text from other quests (for example,
"Fire Giant Chieftain" objectives inside the Grotto). The pairing held for 14,113 of the references found.
`capture_decode.resolve_string_tokens()` now does the pair lookup, and the capture tool adds a
`strings` list to every record.

## UI message channel (`02 40`, multi-fragment `02 50`)

Body: `00 <u16 type> <u16 packed id> <u32 length> ...`. Types identified by the strings they carry:

| type | kind | carries |
|---|---|---|
| `0x06` | dialogue | NPC line + reply options; last 8 bytes = NPC iid |
| `0x09` | banner | "Quest Advanced", "New Objective", "Quest Completed", "Adventure Completed" + objective text |
| `0x41` | objectives | quest journal objective list (current objectives + quest name) |
| `0x42` | area_info | zone name / quest description on entry |
| `0x04` | panel | adventure score card: base XP, difficulty, bonuses (Flawless, Onslaught, First time) |
| `0x1b` | system_text | combat log rolls and damage, XP gained, NPC lines echoed to chat |
| `0x1e` | examine | item examine text |

## Grotto objective chain (in order)

1. Spoken with the Cleric, Cellimas → **Follow the Cleric, Cellimas, into the cave**
2. **Drop through the crevice**
3. Gate opened → **Follow the adventurers deeper into the cave**
4. **Use the lever to open the door**
5. Sahuagin ambush defeated → **Explore the chamber for a way out**
6. Locked door found → **Find the key to the chamber exit**
7. Key found ("You grab the silver key. Time to swim for the surface.") → **Unlock the chamber exit**
8. Chamber exit unlocked → **Proceed to the Rest Shrine**
9. Rest Shrine found → **(Optional) Use the Rest Shrine**
10. Rested → **Scout ahead with the Rogue, Jeets**
11. Trap found → **Speak with the Rogue, Jeets, about the trap**
12. Jeets spoken to → **Bypass the trap**
13. Trap disabled → **Open the gate door**
14. Door opened → **Proceed to the rear cave**
15. Antechamber reached → **Slay the High Priestess and her guards**
16. High Priestess slain → **Search the treasure chest** + **Look for the exit to Korthos Village**
17. Passage found ("You feel a stiff draft…") → **Find the Secret Door (Use Looking Glass Icon)**
18. Hidden passage found → **Speak with the Cleric, Cellimas**
19. Cellimas spoken to / Exit found → Quest Completed, Adventure Completed, XP + Action Points

## Conversations

| t (s) | NPC iid / DID | lines |
|---|---|---|
| 241–300 | Jeets Shimis (beach) | weapon offer, 7-weapon menu, "Cellimas is at the Grotto…" (already scripted on the server) |
| 365–369 | Cellimas `e44791b104002a03` / `0x7000b571` | "Who hired you?", "What's a Sahuagin?", "What exactly are you doing in these caves?"… → "All right, I'm ready. Let's go." |
| 571–573 | Jeets `934891b104002a03` / `0x7000b5a8` | "Hoy, that's a nasty trap…" → "Why is that?" → "Only blokes with Rogue skills…" → "All right, I'll wait while you disable the trap." |
| 702–704 | Cellimas | "We've made it, <name>! …" → "Oh... thank you very much, Lady Villuhne." → "Haha! Call me Cellimas…" → "And to you, brave Cleric." |

## Physics reply trailer (remaining bytes)

Trailer: `10 01 00 00 00 [b5] [b6] 00 00 [b9] [b10] [b11] 04 00 00 00 <f32>`

- **b10 = the player's `Death_LifeState`**: `04` alive, `02` dying, `03` dead. This matched 100% of 7,190
  live replies. (The old code comment said 1 = alive; live data says 4.) Monsters get `3` then `2` in the same packet on death.
- b9 = `01` on the ground, `03` airborne (already used for jumping).
- b6 = `10` while moving.
- b11: `0x0c` throughout the Grotto, `0x04` after the quest buff is removed at completion, `0x14` from
  Korthos onward. It looks like an effect bitfield. The server's current constant is fine per zone.
- b5: `0x08` normally. The bit clears while the player is busy with a timed action ("Using...",
  "Searching...", "Opening...", "Resting..."). 90% of cleared replies fall within 15 s of one, and 40 of
  57 clear periods start within 3 s of one. `0x20` shows up briefly in two later zones.

## Now on the server

The whole chain above is scripted: `data/quests/the_grotto.json.gz` (built by
`tools/build_grotto_quest.py`) and `ddo_offline/quest_script.py`. See `docs/LIVE_SESSION_DECODED.md`.

## Names (and a string-import bug)

`string_table.parse_string_table_bytes` treated byte 8 of each `0x25` table as an "empty" flag and
skipped the table. It is 0 in 98% of tables, including every NPC, item and quest-name table, so the
database held only **109,364 strings from 2,073 tables**. The full English dat has **412,375 strings in
133,768 tables**, and every previously imported string is unchanged. `play` now re-imports once when the database
has fewer than 300k strings.

With the full tables, spawn DIDs resolve to names through the weenie in `client_gamelogic.dat`. That gave 844 of
1,338 entities in the session and 48 of 66 in the Grotto. `grotto_entities` in the JSON lists them. Key ones:

| iid | DID | name |
|---|---|---|
| `e44791b104002a03` | `0x7000b571` | Cellimas Villuhne (Cleric) |
| `934891b104002a03` | `0x7000b5a8` | Jeets Shimis (Rogue) |
| — | `0x7000b894` ×9 | Sahuagin Warrior |
| — | `0x7000b87b` | Sahuagin Elite Guard |
| — | `0x7000b86d` | Sahuagin High Priestess |
| `0d000001384e1a04` | `0x7000078a` | Chest (end reward: Ember weapons, Disciple's Robe, Ring of Waterbreathing, wands) |
| — | `0x70000840` | Control Panel (the trap Jeets disables) |
| — | `0x70000c0f` | Lever |
| `ee/ef000001384e1a04` | `0x700076f5` | (unnamed) blade traps |
| — | `0x70021b5a` ×11 | (unnamed weenie; the 11 early kills) |
