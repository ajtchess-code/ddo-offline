import random

from ddo_offline import rules


def test_round_half_away_from_zero():
    assert rules.ddo_round(2.5) == 3
    assert rules.ddo_round(2.4) == 2
    assert rules.ddo_round(-2.5) == -3


def test_armour_does_not_stack_with_innate():
    assert rules.armour_bonus(innate=4, armour=6, enhancement=2) == 8
    assert rules.armour_bonus(innate=10, armour=6, enhancement=2) == 10
    assert rules.armour_bonus(innate=4, armour=6, wearing=False) == 4
    assert rules.armour_bonus(innate=0, armour=10, item_adjustment=0.25) == 13  # 12.5 rounds up


def test_armour_class_sum_and_scale():
    assert rules.armour_class(armour=3, dex=2) == 15
    assert rules.armour_class(armour=8, shield=2, dex=1, adjustment=0.1) == 23  # 21 * 1.1 = 23.1
    assert rules.capped_dex_bonus(5, armour_max_dex=3) == 3
    assert rules.capped_dex_bonus(5, armour_max_dex=3, wearing=False) == 5


def test_blocking_damage_reduction():
    assert rules.blocking_damage_reduction(bab=10, style="shield") == 7
    assert rules.blocking_damage_reduction(bab=10, style="shield", reduced=True) == 3
    assert rules.blocking_damage_reduction(bab=9, style="two_weapon") == 5
    assert rules.blocking_damage_reduction(bab=10, style="none", feat_bonus=5) == 3


def test_hit_and_spell_points():
    assert rules.max_hit_points(100, con_bonus=40, fate=20, level=19) == 140
    assert rules.max_hit_points(100, con_bonus=40, fate=20, level=20) == 160
    assert rules.max_hit_points(1, level=5) == 5
    assert rules.max_spell_points(200, ability_bonus=50, scalar=1.1) == 275


def test_attack_bonus_by_kind():
    k = dict(melee=5, missile=3, launched=2, thrown=1)
    assert rules.attack_bonus_for_kind(rules.ATTACK_MELEE, **k) == 5
    assert rules.attack_bonus_for_kind(rules.ATTACK_MISSILE | rules.ATTACK_LAUNCHED, **k) == 5
    assert rules.attack_bonus_for_kind(rules.ATTACK_MISSILE | rules.ATTACK_THROWN, **k) == 4


def test_critical_range():
    assert rules.critical_threat_range(3, range_bonus=0, weapon_width=3) == 3
    assert rules.critical_threat_range(3, range_bonus=2, weapon_width=3) == 6
    assert rules.threat_minimum(6) == 15
    assert rules.threat_minimum(1) == 20


def test_weapon_stats_from_template():
    props = {"Combat_WeaponType": 2, "DamageValue": "1d8", "Combat_CriticalHitRange": 2,
             "Combat_CriticalHitMod": 2}
    ws = rules.weapon_stats(props)
    assert (ws.threat_min, ws.crit_multiplier, ws.ranged, ws.damage_max) == (19, 2, False, 8)
    bow = rules.weapon_stats({"Combat_WeaponType": 4, "DamageValue": "1d8", "Combat_CriticalHitMod": 3})
    assert bow.ranged and bow.threat_min == 20 and bow.crit_multiplier == 3
    assert rules.weapon_stats({"Name": "Torch"}) is None
    r = random.Random(1)
    assert all(3 <= rules.roll_dice("2d6+1", r) <= 13 for _ in range(50))


def test_combat_uses_weapon_template(monkeypatch):
    from ddo_offline import templates
    from ddo_offline.world_combat import LiveZoneCombatState

    rapier = {"Combat_WeaponType": 1, "DamageValue": "1d6", "Combat_CriticalHitRange": 3,
              "Combat_CriticalHitMod": 2}
    monkeypatch.setattr(templates, "template_properties", lambda did: rapier if did == 0x70001234 else None)
    st = LiveZoneCombatState(zone_slug="the_grotto", player_name="X")
    st.weapon_did = 0x70001234
    assert st._weapon_profile() == (18, 2, False, False)
    st.weapon_did = 0x7000B8F0  # not in the fake data: built-in table
    assert st._weapon_profile()[:2] == (20, 3)


def test_saves():
    scores = {"CON": 14, "INT": 18, "DEX": 12, "WIS": 10, "CHA": 16}
    assert rules.ability_modifier(18) == 4 and rules.ability_modifier(9) == -1
    assert rules.save_ability("fortitude", scores) == "CON"
    assert rules.save_ability("fortitude", scores, ("INT",)) == "INT"
    assert rules.save_ability("will", scores, ("CHA", "INT")) == "INT"
    assert rules.saving_throw(5, 2, feat=1, effect=2, negative_levels=1) == 9
