# Object templates

Everything the server creates — monsters, NPCs, chests, doors, traps, items, spells, quests — is an
instance of a template. A spawn record names its template as entity id `0x70XXXXXX`; the template's
properties are record `0x79XXXXXX` in `client_gamelogic.dat`, a PropertyCollection whose property
ids, names and types come from the property list `0x34000000` (51,035 definitions).

DDO 2026 has 206,593 templates. `ddo_offline/weenie_reader.py` decodes 99.9% of them completely
(the rest run into another record's bytes, which looks like a file-reader issue). In the recorded
zones 2,168 of 2,267 spawns match a template.

## Format notes (fixed December 2026)

- A Struct value is a nested PropertyCollection: a version byte, then a packed count, then
  `(pid, pid, value)` entries. The old decoder missed the version byte.
- Type 15 ("EnumMapper") is 8 bytes, as it already was on the wire.
- Type 19, listed as "Timestamp", is 4 bytes in the data files and names another property (its enum
  id is the property list `0x34000000`): `Rule_LHS`, `Mod_Source`. The wire code still treats it as
  a timestamp; that hasn't been checked against a capture.
- A StringInfo from a string table is `00 token table 00 01 <count>` followed by `count` variables:
  `u32 name, u16 type, u16 type, u32 name`, then a nested StringInfo (type 1) or an 8-byte number
  (type 4).

- Arrays whose elements are all one type keep bare values; mixed arrays (quest triggers, rules)
  name each element by its property, e.g. `{"DMText": "The doorway ahead has been boarded up."}`.
- Enum values and flag fields can be turned into names with the enum tables (`0x23xxxxxx` in
  client_general.dat, 560 tables, 50,855 names): `Combat_WeaponType` 2 → `Longsword`, `DamageFlags`
  `0x40004` → `[Bludgeon, Magic]` (bit n-1 is value n). Pass `enum_lookup` to
  `parse_weenie_properties`. Nested struct fields aren't named yet.

## Template headers (0x70)

`u32 did, u32 script package, u8 2, u8 n`, then n links (`u32 kind, u32 id`; kind 67 links another
template). The script package is the class in the script library that runs the template, and it
classifies every template (`gamelogic_records.PACKAGE_KINDS`):

| Package | Kind | Templates |
|---|---|---|
| 1177 | creatures, NPCs, pets | 46,526 |
| 376 | items (weapons, armour, ingredients, augments ...) | 34,919 |
| 1254 | effects | 32,705 |
| 2108 | recipes | 21,578 |
| 1440 | feats | 12,459 |
| 551 | treasure tables | 11,826 |
| 359 | quests | 2,586 |
| 2624 | achievements | 1,448 |

and 680 smaller packages (689 in all). The rest of the header (component name hashes and slot
tables) isn't decoded.

## Quests

Quest templates decode completely: name, length, group size, complexity, destination area,
triggers with the dungeon master's narration and sounds, objectives, failure conditions (Redemption:
"Protect Lars Heyton" / "With Heyton dead, the people of Korthos Village are doomed.") and the
property that counts completions. That's the material for scripting quests offline.

## What's in them

Grouped by `WeenieType`: creatures 41,296 (65615), NPCs 5,015 (79), weapons 5,888, armour 2,296,
shields 804, spells 1,608, potions 1,204, scrolls 490, wands 321, augments 2,833, tomes 2,650,
locks, levers and triggers 1,990, waypoints and exits 1,194, chests 513, doors 189, traps 283,
hireling contracts 649 and more. About 123,000 have no WeenieType: effects, feats, recipes, rules
and treasure tables.

Creature templates carry `HitDice` (e.g. `1D10+20`), challenge rating, level, ability scores,
saves, `NPC_AttackPlayers`, innate attacks (`Combat_InnateAttack_Array` with damage dice), damage
resistances and vulnerabilities, AI senses and difficulty variants.

## How the server uses them

`ddo_offline/templates.py` reads templates on demand from the player's own install. When a player
attacks something, the server takes its name, hostility, hit points (the average of `HitDice`),
challenge and saves from the template. Armour class and attack bonus are estimated from level:
the template's armour and attack values are adjustments to formulas in the live server, which
aren't decoded yet. Friendly story NPCs keep the existing name list, because some (Jeets, Talbron)
are marked as attacking players in their templates.

## Exporting them

`tools/template_dump.py` writes every template from the player's own install to
`templates/<kind>.jsonl.gz`, with English text and enum names, for browsing.

## Tools

`tools/dat_export.py` copies all records of chosen types from one data file into a zip, for
decoding here; `tools/dat_survey.py` surveys every file and saves rooms, room meshes, the script
library, the property list and the enum tables.
