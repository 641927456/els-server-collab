"""Local acquisition policy requested by the owner; not a retail drop table.

Keep legacy definitions available to decode and operate existing inventory.
Only new grants and offer/pool membership are restricted here.
"""
import functools
import re
import unicodedata
from els_server.game_data import client_data
from els_server.domain.npc_exchange_rules import DEMON_FISH
from els_server.domain.character_rename import EVENT_CARD as EVENT_RENAME_CARD


def has_legacy_marker(name):
    # Match the explicit marker, not ordinary words such as 破旧 or 怀旧.
    return bool(re.search(r'\(\s*[旧舊]\s*\)', unicodedata.normalize('NFKC', name)))


@functools.lru_cache(maxsize=1)
def excluded_equipment():
    with client_data().connect() as db:
        return frozenset(t for t, name in db.execute(
            'SELECT id,name FROM items WHERE item_type IN (1,2,3)') if has_legacy_marker(name))


# Historical CN2020 ticket compatibility: decode/consume existing saves only.
# Current normal acquisition is unverified; all existing grant gates reject these.
LEGACY_USE_ONLY_TICKETS = frozenset((711338,711339,711340,711341,711342,711343,118640,118641,118642,118657,118658,118659))

# Finite Cartridge admission is for existing singleton instances only. Adding
# their reader definitions must not implicitly enable any new generic grant.
CARTRIDGE_USE_ONLY_MATERIALS = frozenset((
    119222,119223,119224,119225,119226,119227,119228,119229,119230,
    119231,119232,119233,119234,119235,119236,119237,119238,119239,119240))


# Exact CN includes-Lithia generation7 tickets: existing owned use only.
# No current normal source is qualified; keep all new grant paths closed.
LITHIA_GEN7_USE_ONLY_TICKETS = frozenset((718388,718389,718390,718391,718392,718393))

# Exact CN historical page1 variants: existing owned use for enumerated roles1..9 targets only.
# All other targets/roles and every new grant stay closed; no full-ticket range claim.
HISTORICAL_PAGE1_USE_ONLY_TICKETS = frozenset((713172,713173,713174,713175,713176,713177,713438,713439,713440,713441,713442,713443))

PET_EXPEDITION_DIGESTIVE_SOURCE = 'pet-expedition-lower-digestive-20261130'
PET_EXPEDITION_DIGESTIVE_BOX = 135986
PET_EXPEDITION_DIGESTIVE_ITEM = 135980


def can_acquire(template,*,npc_exchange_source=None,**sources):
    from els_server.domain.npc_exchange_rules import reader_ids
    if template in DEMON_FISH:
        from els_server.domain.demon_fishing import authorize_fish
        authority = sources.get('raid_reward_source')
        if npc_exchange_source is not None or any(
                value is not None for key, value in sources.items() if key != 'raid_reward_source'):
            return False
        return authorize_fish(template, authority)
    if npc_exchange_source is not None:
        if any(v is not None for v in sources.values()):raise ValueError('Mixed NPC acquisition source')
        from els_server.storage.npc_exchange_source import validate_source
        source=validate_source(npc_exchange_source)
        source.validate_template(template)
        return npc_output_allowed(template,source.rows)
    from els_server.domain.season_pass_boxes import authorize_output as pass_box_output
    if pass_box_output(template,sources.get('raid_reward_source')):return True
    from els_server.domain.dungeon_ticket_shop import TEMPLATES as shop_tickets,authorize_output as ticket_output
    if template in shop_tickets and ticket_output(template,sources.get('raid_reward_source')):return True
    from els_server.domain.decomposition_rules import SOURCE_ONLY_DECOMPOSITION_REWARDS, authorize_decomposition_reward
    if (template in SOURCE_ONLY_DECOMPOSITION_REWARDS
            and authorize_decomposition_reward(template, sources.get('raid_reward_source'))):
        return True
    if template in reader_ids():
        from els_server.domain.periodic_reward_items import authorize_output as pass_output
        return pass_output(template,sources.get('raid_reward_source'))
    return _can_acquire(template,**sources)


def npc_output_allowed(template,rows):
    from els_server.domain.npc_exchange_rules import SOURCE_SCOPED_NPC_RECIPES
    if rows and all(row['index'] in SOURCE_SCOPED_NPC_RECIPES and row['destination'] == template
                    for row in rows):
        return True
    # The owner explicitly retained both prizes of Myu's 3-coin draw.
    # This does not enable the fatigue potion in any other producer.
    if template==710096 and rows and all((r['house'],r['type'],r['source'],r['source_quantity'])==(40046,2,135289,3)for r in rows):
        return True
    # The exact native Diana rows may issue the held-fish rewards.
    if template == 136208:
        if rows and any(r['destination'] == template for r in rows) and all(
            r['house'] == 40256 and r['source'] in DEMON_FISH for r in rows
        ):
            return True
    from els_server.domain.anniversary_exchange import ARIEL,TOKEN,exclusive_reward
    if exclusive_reward(template):
        return bool(rows) and all((r['house'],r['type'],r['source'],r['destination'])==(ARIEL,3,TOKEN,template)for r in rows)
    return _can_acquire(template)


def _can_acquire(template,*,cartridge_box_source=None,cartridge_select_source=None,cartridge_recipe679_source=None,raid_reward_source=None,silver_source=None,daily_special_source=None,regional_cube_source=None,black_market_box_source=None,feta_exchange_source=None):
    from els_server.domain.market_conversion_rules import WEAPON_UPGRADE_LEGACY
    if template in WEAPON_UPGRADE_LEGACY:return False
    from els_server.domain.character_slots import TICKETS,PRODUCT
    from els_server.domain.pet_extraction import BOUND_TICKETS
    if template in BOUND_TICKETS:return False
    if template == EVENT_RENAME_CARD:return False
    if template in TICKETS and template!=PRODUCT:return False
    from els_server.domain.fishing_equipment import OWNED_RODS
    if template in OWNED_RODS:return False
    from els_server.domain.festival_food import TEMPLATES as festival_food
    if template in festival_food:return False
    from els_server.domain.spa_market import GRATITUDE_EGG
    if template==GRATITUDE_EGG:return False
    from els_server.domain.housing_contracts import RENEWALS as housing_renewals
    if template in housing_renewals:return False
    # Gift readers admit existing inventory without creating new reward sources.
    from els_server.domain.spell_socket_rules import OWNED_ONLY_GIFTS
    from els_server.domain.equipment_engrave_rules import LURIEL_MATERIALS
    from els_server.domain.guild_shop_items import ARIEL_FORGETTING_HORN
    if template in OWNED_ONLY_GIFTS or template in LURIEL_MATERIALS or template == ARIEL_FORGETTING_HORN:return False
    from els_server.domain.resonance import PAGE_EXPANSION_RECORDS
    from els_server.domain.resonance_2026_reset_items import RETAINED_TEMPLATES as retained_erp_coins
    if (template in PAGE_EXPANSION_RECORDS and template!=712413) or template in retained_erp_coins:return False
    from els_server.domain.ep_shop import EP_STORE_ONLY
    if template in EP_STORE_ONLY:return False
    from els_server.domain.hidden_fashion import VOUCHER, authorize_voucher
    if template == VOUCHER:
        return authorize_voucher(raid_reward_source)
    from els_server.domain.anniversary_exchange import TOKEN,exclusive_reward
    from els_server.domain.anniversary_extras import BUNDLE_OUTPUTS
    if template==TOKEN or exclusive_reward(template):return False
    from els_server.domain.anniversary_promotion import BOXES as anniversary_boxes, fashion_templates as anniversary_fashion
    if template in anniversary_boxes:return False
    if raid_reward_source is not None and template in anniversary_fashion():
        from els_server.domain.camilla_promotion_shop import authorize_purchase
        if authorize_purchase(template,raid_reward_source):return True
    if template in anniversary_fashion() or template in BUNDLE_OUTPUTS:
        from els_server.domain.promotion_reward_boxes import authorize_output
        return authorize_output(template,raid_reward_source)
    from els_server.domain.periodic_item_readers import definitions as pass_definitions
    from els_server.domain.periodic_reward_items import authorize_output as pass_output,POLICY,PREMIUM_POLICY,WEEKLY_POLICY
    identity={}
    if raid_reward_source is not None:
        import json
        from els_server.domain.raid_reward_items import validate_source
        identity=json.loads(validate_source(raid_reward_source)._source)
    # Classify the freshly validated source once. Unrelated authorizers used
    # to repeat the actor/path/ledger checks before rejecting its policy.
    # A matching producer still runs its full original plan/qualification guard.
    policy=identity.get('policy')
    if policy in(POLICY,PREMIUM_POLICY,WEEKLY_POLICY) and pass_output(template,raid_reward_source):return True
    if template in {row['template']for row in pass_definitions()}:return False
    from els_server.domain.camilla_ap_shop import authorize_output as camilla_ap_output
    if camilla_ap_output(template,raid_reward_source):return True
    if template==136055:return False  # Shop and the exact mark exchange are scoped above.
    from els_server.domain.retained_box_openings import private_templates,new_templates,authorize_output as retained_box_output
    if template in private_templates():
        if retained_box_output(template,raid_reward_source):return True
        if template in new_templates():return False
    from els_server.domain.pet_trainer_exchange import SOURCE_ONLY as trainer_only,authorize_output as trainer_output
    if template in trainer_only:
        if template == PET_EXPEDITION_DIGESTIVE_ITEM and policy == PET_EXPEDITION_DIGESTIVE_SOURCE:
            from els_server.domain.cubes import catalog
            from els_server.domain.inventory_items import TEMPLATE_BAG_GROUPS, VERIFIED_TEMPLATES
            row = catalog().get(PET_EXPEDITION_DIGESTIVE_BOX)
            output = identity.get('output')
            if (raid_reward_source.kind != 'box' or identity.get('owner') != raid_reward_source.owner
                    or identity.get('template') != PET_EXPEDITION_DIGESTIVE_BOX
                    or identity.get('box_debit') != 1 or not row or not row.get('pet_expedition')
                    or not row.get('random') or output not in row['entries'] or output['template'] != template):
                return False
            raid_reward_source.validate_plan([dict(template=template, metadata=VERIFIED_TEMPLATES[template],
                                                   group=TEMPLATE_BAG_GROUPS[template], quantity=output['quantity'])])
            return True
        return trainer_output(template,raid_reward_source)
    if template==324815:
        from els_server.domain.pet_battle_quest import authorize_output as pet_weekly_output
        return pet_weekly_output(template,raid_reward_source)
    if template in(77200,111087):
        from els_server.domain.relationship_boxes import authorize_output
        return authorize_output(template,raid_reward_source)
    if template==710097 and raid_reward_source is not None:
        from els_server.domain.wedding_quests import authorize_output as wedding_output
        if wedding_output(template,raid_reward_source):return True
    from els_server.domain.mentor_quests import definitions as mentor_definitions,authorize_output as mentor_output
    if template in {row['template']for row in mentor_definitions()}:
        return mentor_output(template,raid_reward_source)
    from els_server.domain.daily_ticket_rules import giant_definitions
    if any(template in tickets for tickets in giant_definitions().values()):
        from els_server.domain.giant_daily_tasks import authorize_output
        return authorize_output(template,raid_reward_source)
    from els_server.domain.guild_coin_rules import SEED,authorize_output as guild_seed_output
    if template==SEED:return guild_seed_output(template,raid_reward_source)
    from els_server.domain.furniture_rules import NPC_TEMPLATES as furniture_templates,authorize_output as furniture_output
    from els_server.domain.furniture_rules import CRAFT_TEMPLATES as crafted_furniture
    if template in furniture_templates|crafted_furniture:return furniture_output(template,raid_reward_source)
    from els_server.domain.wedding_gifts import new_templates as wedding_templates,authorize_output as wedding_output
    if policy=='wedding-gifts-first-use-20261106-v1' and wedding_output(template,raid_reward_source):return True
    if template in wedding_templates():return False
    from els_server.domain.housing_pet_rules import OWNED_ONLY as owned_pet_mats
    if template in owned_pet_mats:return False
    from els_server.domain.housing_expansion_rules import OWNED_ONLY as owned_housing_aliases
    if template in owned_housing_aliases:return False
    if template==203800:return False  # Retired SP-reset medal: preserve old reader, close accidental new sources.
    if 62218<=template<=62242 and raid_reward_source is not None:
        from els_server.domain.henir_chaos_flow import authorize_output as chaos_output
        if chaos_output(template,raid_reward_source):return True
    from els_server.domain.owned_reward_boxes import authorize_output as owned_box_output,new_templates as owned_box_templates
    if policy=='owned-reward-boxes-20261031-v1' and owned_box_output(template,raid_reward_source):return True
    if template in owned_box_templates():return False
    from els_server.domain.promotion_reward_boxes import new_templates as career_templates,authorize_output as career_output,POLICY as career_policy
    if policy==career_policy and career_output(template,raid_reward_source):return True
    if template in career_templates():
        from els_server.domain.camilla_force import authorize_purchase
        return authorize_purchase(template,raid_reward_source)
    from els_server.domain.job_reward_boxes import NEW_OUTPUTS,authorize_output
    if template in NEW_OUTPUTS:return authorize_output(template,raid_reward_source)
    from els_server.domain.owned_growth_items import authorize_output as owned_growth_output
    if policy=='owned-growth-bundle-v1' and owned_growth_output(template,raid_reward_source):return True
    from els_server.domain.boosting_2026_fashion_rewards import POLICY as fashion90_policy,authorize_output as fashion90_output
    if policy==fashion90_policy and fashion90_output(template,raid_reward_source):return True
    from els_server.domain.retained_native_consumables import TEMPLATES as retained_templates
    if template in retained_templates:return False  # Retained readers never authorize new acquisition.
    if template==135909:
        if raid_reward_source is None:return False
        if any(v is not None for v in(cartridge_box_source,cartridge_select_source,cartridge_recipe679_source,silver_source,daily_special_source,regional_cube_source,black_market_box_source,feta_exchange_source)):raise ValueError('Mixed exact Rosso reset sources')
        from els_server.domain.raid_reward_items import validate_source
        validate_source(raid_reward_source).validate_rosso_reset_ticket(template)
        return True
    if identity.get('reward_source')=='native-force-npc-exchange-v1':
        from els_server.storage.native_force_exchange import authorize_output as force_exchange_output
        if force_exchange_output(template,raid_reward_source):return True
    if template==295762:
        if raid_reward_source is None:return False
        if any(v is not None for v in(cartridge_box_source,cartridge_select_source,cartridge_recipe679_source,silver_source,daily_special_source,regional_cube_source,black_market_box_source,feta_exchange_source)):raise ValueError('Mixed original295762 sources')
        from els_server.domain.raid_reward_items import validate_source
        validate_source(raid_reward_source).validate_original_295762_book(template)
        return True
    if template in (311066,311515,311521,311512,311518,311524,311527):
        if raid_reward_source is None:return False
        if any(v is not None for v in(cartridge_box_source,cartridge_select_source,cartridge_recipe679_source,silver_source,daily_special_source,regional_cube_source,black_market_box_source,feta_exchange_source)):raise ValueError('Mixed exact Master active Force sources')
        from els_server.domain.raid_reward_items import validate_source
        validate_source(raid_reward_source).validate_qualified_force_book(template)
        return True
    if template==295750:
        if raid_reward_source is None:return False
        if any(v is not None for v in(cartridge_box_source,cartridge_select_source,cartridge_recipe679_source,silver_source,daily_special_source,regional_cube_source,black_market_box_source,feta_exchange_source)):raise ValueError('Mixed exact Clock Force sources')
        from els_server.domain.raid_reward_items import validate_source
        validate_source(raid_reward_source).validate_clock_force_book(template)
        return True
    if template==711786:
        if raid_reward_source is None:return False
        if any(v is not None for v in(cartridge_box_source,cartridge_select_source,cartridge_recipe679_source,silver_source,daily_special_source,regional_cube_source,black_market_box_source,feta_exchange_source)):raise ValueError('Mixed exact Aurora order-book source')
        from els_server.domain.raid_reward_items import validate_source
        validate_source(raid_reward_source).validate_aurora_order_book(template)
        return True
    if feta_exchange_source is not None:
        if any(x is not None for x in(cartridge_box_source,cartridge_select_source,cartridge_recipe679_source,raid_reward_source,silver_source,daily_special_source,regional_cube_source,black_market_box_source)):raise ValueError('Incompatible Feta acquisition source')
        from els_server.storage.feta_exchange_source import validate_source
        return validate_source(feta_exchange_source).consume_template(template)
    if template in(119328,30880):return False  # Reader/consumer is not permission for any generic source.
    if template==110004681:return False
    from els_server.domain.neblon_role_change_rules import owned_only_templates as _neblon_role_owned_only
    if template in _neblon_role_owned_only():return False
    from els_server.domain.atma_temple_reward_flow import TAGS as atma_temple_restore_tags
    if template in atma_temple_restore_tags:return False
    if black_market_box_source is not None:
        if any(v is not None for v in(cartridge_box_source,cartridge_select_source,cartridge_recipe679_source,raid_reward_source,silver_source,daily_special_source,regional_cube_source)):raise ValueError('Incompatible market box acquisition source')
        from els_server.domain.black_market_box_rules import validate_source
        return validate_source(black_market_box_source).admit_template(template)
    cube=False
    if regional_cube_source is not None:
        if any(v is not None for v in(cartridge_box_source,cartridge_select_source,cartridge_recipe679_source,raid_reward_source,silver_source,daily_special_source)):
            raise ValueError('Incompatible regional cube acquisition sources')
        from els_server.storage.regional_boss_cube_source import validate_source
        validate_source(regional_cube_source).consume_template(template)
        cube=True
    from els_server.domain.black_market_rules import definitions as black_market_readers
    from els_server.domain.black_market_box_rules import catalog as market_boxes
    if template!=119335 and template in {r['template']for r in (*black_market_readers(),*market_boxes()['inner_readers'])if not r['already_registered']}:return False
    from els_server.domain.silver_mirror_catalog import INVITATIONS
    if template in INVITATIONS:return False
    if silver_source is not None:
        if any(v is not None for v in(cartridge_box_source,cartridge_select_source,cartridge_recipe679_source,raid_reward_source,daily_special_source)):raise ValueError('Incompatible Mirror acquisition sources')
        from els_server.domain.silver_mirror_rewards import validate_source
        return validate_source(silver_source).admit_template(template)
    if template in (307689, 316095, 316096, 328301, 328302, 328303, 328304, 328305, 328306, 328307, 328308, 328309, 328310, 328311, 328312, 328313, 328314, 328315, 333343, 334713, 715242, 715243, 715244, 715245, 715246, 715247, 715248, 715249, 715250, 715251, 715252, 715253, 715254, 715255, 715256, 716740, 716741, 716742, 716743, 716744, 716745, 716746, 716747, 716748, 716749, 716750, 716751, 716752, 716753, 716754, 717846):return False  # Owned assembly uniforms; no new source.
    if template in(100005719,100005720,100005721,100005722):return False  # Existing owned wisdom potions only.
    if template in (77200, 77201, 154118, 166610, 168348, 189209, 190393, 190398, 297093, 297761, 710096, 710097, 710099, 710100, 710101, 710102, 710103, 110004219):return False  # Retained ordinary-fatigue inventory only.
    if template==303673:return False  # Existing owned potion selection box only.
    if template==60008058:return False  # Approved current native effect for owned legacy singleton only.
    if template==30870:return False
    daily_shared=False
    if daily_special_source is not None:
        if any(v is not None for v in(cartridge_box_source,cartridge_select_source,cartridge_recipe679_source,raid_reward_source)):raise ValueError('Incompatible daily acquisition sources')
        from els_server.storage.ariel_daily_special import require_source_type as daily_source
        daily_shared=daily_source(daily_special_source).validate_template(template)
    if raid_reward_source is not None:
        if any(v is not None for v in(cartridge_box_source,cartridge_select_source,cartridge_recipe679_source)):raise ValueError('Incompatible raid acquisition sources')
        from els_server.domain.raid_reward_items import validate_source
        validate_source(raid_reward_source).validate_template(template)
    from els_server.domain.raid_reward_items import source_only_templates
    if template in source_only_templates()and raid_reward_source is None and not daily_shared:return False
    from els_server.domain.daily_ticket_rules import AQUA_TICKETS
    if template in AQUA_TICKETS and raid_reward_source is None:return False
    if template in(190401,310775,310776,722760,722761):return False  # Original owned economic elixirs only.
    if template in(310777,722762,722990):return False  # Existing owned native battle elixirs only.
    if template in(135952,135954,135955):return False  # Current owned life potion aliases only.
    if template in(715920,718310):return False  # Original owned teacher bundles only.
    if template==715036:return False  # Existing owned box only; no grant source exception.
    qualified=raid_reward_source is not None
    recipe_box=False
    if cartridge_recipe679_source is not None:
        if cartridge_box_source is not None or cartridge_select_source is not None:raise ValueError("Incompatible Cartridge sources")
        from els_server.domain.cartridge_recipe679_rules import validate_recipe_source
        validate_recipe_source(cartridge_recipe679_source).consume_template(template)
        recipe_box=True
    if cartridge_box_source is not None and cartridge_select_source is not None:raise ValueError("Incompatible Cartridge sources")
    if cartridge_select_source is not None:
        from els_server.domain.cartridge_exchange_rules import validate_select_source
        validate_select_source(cartridge_select_source).consume_template(template)
        qualified=True
    if cartridge_box_source is not None:
        from els_server.domain.cartridge_selection_box import validate_source
        validate_source(cartridge_box_source).consume_template(template)
        qualified=True
    if template==119335 and not recipe_box:return False
    if template==119216 and raid_reward_source is None:return False
    if template in HISTORICAL_PAGE1_USE_ONLY_TICKETS:return False
    if template in LITHIA_GEN7_USE_ONLY_TICKETS:return False
    if template in LEGACY_USE_ONLY_TICKETS:return False
    if template in CARTRIDGE_USE_ONLY_MATERIALS and not qualified:return False
    from els_server.domain.ordinary_accessories import definitions
    from els_server.domain.fashion_bundles import ordinary_accessory_members
    accessory=definitions().get(template)
    return template not in excluded_equipment() and (cube or not (accessory and accessory['compatibility_only']and raid_reward_source is None and template not in ordinary_accessory_members()))


def require_acquirable(template,*,cartridge_box_source=None,cartridge_select_source=None,cartridge_recipe679_source=None,raid_reward_source=None,silver_source=None,daily_special_source=None,regional_cube_source=None,black_market_box_source=None,feta_exchange_source=None,npc_exchange_source=None):
    if not can_acquire(template,cartridge_box_source=cartridge_box_source,cartridge_select_source=cartridge_select_source,cartridge_recipe679_source=cartridge_recipe679_source,raid_reward_source=raid_reward_source,silver_source=silver_source,daily_special_source=daily_special_source,regional_cube_source=regional_cube_source,black_market_box_source=black_market_box_source,feta_exchange_source=feta_exchange_source,npc_exchange_source=npc_exchange_source):
        raise ValueError(f'Legacy equipment acquisition disabled: {template}')
