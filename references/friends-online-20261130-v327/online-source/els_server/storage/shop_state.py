"""Isolated local ED shop. Debit, item allocation and receipt commit together."""
import functools,hashlib,json,sqlite3,sys,time
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass,replace
from pathlib import Path
from types import MappingProxyType
from els_server.storage.character_schema import character_uid,stored_character_type
from els_server.domain.ice_rules import role_pools
from els_server.domain import commerce_updates
from els_server.domain.resonance import PAGE_EXPANSION_SHOP_ITEM
from els_server.domain.inventory_items import fashion_catalog,native_ice_catalog,extended_shop_catalog,VERIFIED_TEMPLATES,TEMPLATE_BAG_GROUPS
from els_server.storage.inventory_state import ensure_inventory,grant_items
from els_server.storage.reward_state import validate_balances
from els_server.storage.sqlite_timing import begin_write,commit_write,end_write
from els_server.protocol.protocol_codec import Event
from els_server.protocol.shop_messages import ed_purchase_request,ed_purchase_ack


@dataclass(frozen=True,slots=True)
class _ShopCatalog:
    offers: tuple
    quantity_by_sku: Mapping
    catalogue_replies: Mapping[tuple[int, tuple[int, ...]], Event]


@functools.lru_cache(maxsize=2)
def _pass_catalogue_tails(price_version):
    from els_server.domain.season_pass_shop import prepared_offer_sets
    from els_server.protocol.shop_messages import ed_catalog_ack

    return tuple((templates, rows, ed_catalog_ack(rows,price_version=price_version).payload[5:])
                 for templates, rows in prepared_offer_sets().items())


@functools.lru_cache(maxsize=1)
def ice_price_floors():
    path = Path(__file__).resolve().parents[1] / 'data/ice_shop_price_floors.json'
    return MappingProxyType({int(template): price for template, price in json.loads(path.read_bytes()).items()})


@functools.lru_cache(maxsize=16,typed=True)
def _catalog(unit_type=None):
    # Complete sets and the separately verified standalone selection coexist.
    from els_server.domain.fashion_bundles import offers as bundle_offers
    from els_server.domain.fashion_singles import offers as single_offers,onepiece_templates
    from els_server.domain.shop_listing import include_extended
    costumes=bundle_offers(unit_type)
    # Native consume/other category; prices and pool weights are local policy.
    ice=tuple({'sku':880000 if p['template']==800000 else 1000000000+p['template'],
               'template':p['template'],'name':p['name'],'category':p['category'],
               'price':p['price'],'quantity':1} for p in native_ice_catalog()['offers']
               if unit_type is None or p['template'] in role_pools(unit_type))
    from els_server.domain.careers import RULES as CAREER_RULES
    extended=[]
    for product in extended_shop_catalog()['offers']:
        if not include_extended(product):continue
        career=CAREER_RULES.get(product['template'])
        role=career['unit_type'] if career is not None else bytes.fromhex(product['record_hex'])[210]
        if unit_type is None or role in (0,unit_type):
            extended.append(dict(sku=1200000000+product['template'],
                                 **{k:product[k] for k in ('template','name','category','price','quantity')}))
    from els_server.domain.character_custom import storefront_books
    # Portrait has its own native ED subcategory. Skill frames share the skill cut-in subcategory.
    for book, name, _ in storefront_books():
        if unit_type is None or unit_type in book['units']:
            template = book['book']
            extended.append(dict(sku=1200000000 + template, template=template, name=name,
                                 category=book['shop_category'], price=50, quantity=1))
    extended=tuple(extended)
    from els_server.domain.skill_expansion import ORDINARY_PRODUCT,ORDINARY_SKU
    from els_server.game_data import client_data
    item=client_data().item(ORDINARY_PRODUCT)
    if item['item_type']!=7:raise ValueError('Skill expansion definition mismatch')
    expansion=({'sku':ORDINARY_SKU,'template':ORDINARY_PRODUCT,'name':'技能栏扩张券','category':41,'price':50,'quantity':1},)
    from els_server.domain.acquisition_policy import can_acquire
    from els_server.domain.dungeon_ticket_shop import TEMPLATES as shop_tickets
    from els_server.domain.shop_additions import offers as additional_offers
    from els_server.domain.shop_listing import ice_equipment
    from els_server.domain.pet_support import offers as pet_support_offers
    from els_server.domain.bank_memberships import offers as bank_offers
    from els_server.domain.skill_book_shop import offers as skill_book_offers
    from els_server.domain.character_slots import offers as character_slot_offers
    from els_server.domain.bag_capacity import additional_offers as bag_offers
    from els_server.domain.skill_page_shop import offer as skill_page_offer
    from els_server.domain.character_rename import offer as character_rename_offer
    from els_server.domain.palette_shop import offers as palette_offers
    from els_server.protocol.ariel_attendance_catalog import ed_offer as ariel_offer
    from els_server.domain.resonance_assist import offer as assist_offer
    from els_server.domain.armor_coupon_shop import TEMPLATES as armor_coupons,offers as armor_offers
    from els_server.domain.armor_support_bundle import TEMPLATE as bundle_template,offer as support_offer
    from els_server.domain.character_custom import MAGIC_SCROLL
    shop_admission={bundle_template, MAGIC_SCROLL} | armor_coupons | onepiece_templates() | shop_tickets | {PAGE_EXPANSION_SHOP_ITEM}
    result=tuple(p for p in (support_offer(),)+armor_offers()+palette_offers()+costumes+single_offers(unit_type)+ice+extended+expansion+additional_offers(unit_type)+pet_support_offers()+bank_offers()+bag_offers()+character_slot_offers()+skill_book_offers()+(skill_page_offer(),character_rename_offer())
                 if (can_acquire(p['template']) or p['template'] in shop_admission) and p['template'] not in ice_equipment())+(ariel_offer(),assist_offer())
    static_templates = {p['template'] for p in result}
    if len({p['sku'] for p in result})!=len(result) or len(static_templates)!=len(result):raise ValueError('Duplicate shop offer')
    # These offers depend on the process-pinned resource and source policies,
    # not on an account, wallet, inventory or session. Keep cached rows immutable.
    # Role filtering changes membership, not the immutable admitted SKU rows.
    common = _catalog(None).quantity_by_sku if unit_type is not None else None
    if common is None:
        from els_server.domain.npc_sale import full_durability_resale_ed

        ice_prices = ice_price_floors()
        if ice_prices.keys() != {p['template'] for p in ice} & static_templates:
            raise ValueError('Ice shop price coverage')

        offers = {}
        with client_data().read_session():
            for p in result:
                template = p['template']
                resale_floor = full_durability_resale_ed(template) * p['quantity']
                price = max(p['price'], resale_floor, ice_prices.get(template, 0))
                offers[p['sku']] = MappingProxyType(dict(p, price=price))
    else:
        offers = {p['sku']: common[p['sku']] for p in result}
    from els_server.domain.shop_quantities import variants
    quantity_by_sku = {}
    for row in variants(offers.values()):
        if row['template'] in CAREER_RULES and row['quantity'] != 1:
            continue
        sku = row['sku']
        quantity_by_sku[sku] = (common[sku] if common is not None
                                else offers[sku] if sku in offers else MappingProxyType(row))
    from els_server.protocol.shop_messages import ed_catalog_ack
    replies={}
    for version in (1,2):
        reply=ed_catalog_ack(quantity_by_sku.values(),price_version=version)
        replies[(version,())]=reply
        static_rows=memoryview(reply.payload)[5:]
        static_count=int.from_bytes(reply.payload[1:5],'big')
        for templates,rows,tail in _pass_catalogue_tails(version):
            if static_templates.intersection(templates) or any(row['sku'] in quantity_by_sku for row in rows):
                raise ValueError('Duplicate season pass shop offer')
            count=static_count+len(tail)//28
            header=reply.payload[:1]+count.to_bytes(4,'big')
            replies[(version,templates)]=replace(reply,payload=b''.join((header,static_rows,tail)))
    return _ShopCatalog(tuple(offers.values()), MappingProxyType(quantity_by_sku), MappingProxyType(replies))


def prepare_catalogs():
    for unit_type in (None, *range(1, 16)):
        _catalog(unit_type)
    _ordinary_inventory_skus()
    staged_inventory_skus()


def catalog(unit_type=None):
    # Existing consumers receive fresh dictionaries; a caller cannot change
    # prices or membership for subsequent requests or another character type.
    from els_server.domain.season_pass_shop import offers as pass_offers

    return tuple(row.copy() for row in _catalog(unit_type).offers) + pass_offers(int(time.time()))


def home_lists(unit_type=1):
    """Current local offers for native home controllers (new, hot, good).

    Include the expanded category families in local featured placement.
    This placement and ED pricing are local policy, not retail campaigns.
    """
    usable=list(role_pools(unit_type))
    from els_server.domain.fashion_singles import offers as single_offers
    fashion=[p['template'] for p in single_offers(unit_type)]
    featured=[]
    for family in (2,4,5,6,9):
        # Keep a compact home list; full category lists retain every offer.
        featured.extend([p['template'] for p in extended_shop_catalog()['offers']
                         if p['category']//10==family and bytes.fromhex(p['record_hex'])[210] in (0,unit_type)][:3])
    disabled=commerce_updates.current().unavailable_skus()
    offered={p['template'] for p in catalog(unit_type) if p['sku'] not in disabled}
    from els_server.domain.fashion_bundles import offers as bundle_offers
    return tuple([t for t in dict.fromkeys(group) if t in offered] for group in
                 (fashion[:18]+usable[:6],fashion[:6]+usable[:6]+featured,
                  fashion[:12]+[p['template'] for p in bundle_offers(unit_type)][:12]))


def quantity_catalog(unit_type=None):
    from els_server.domain.season_pass_shop import offers as pass_offers

    return tuple(row.copy() for row in _catalog(unit_type).quantity_by_sku.values()) + pass_offers(int(time.time()))


@functools.lru_cache(maxsize=32)
def _updated_catalogue(unit_type, price_version, active, prices, disabled):
    from els_server.protocol.shop_messages import ed_catalog_ack

    by_sku = _catalog(unit_type).quantity_by_sku
    costs = commerce_updates.price_index(prices)
    reply = ed_catalog_ack((dict(row, price=costs[sku]) if sku in costs else row
                            for sku, row in by_sku.items() if sku not in disabled), price_version=price_version)
    if not active:
        return reply
    tail = next((tail for templates, _, tail in _pass_catalogue_tails(price_version) if templates == active), None)
    if tail is None:
        from els_server.domain.season_pass_shop import offers_for_templates
        tail = ed_catalog_ack(offers_for_templates(active), price_version=price_version).payload[5:]
    count = int.from_bytes(reply.payload[1:5], 'big') + len(tail) // 28
    return replace(reply, payload=reply.payload[:1] + count.to_bytes(4, 'big') + reply.payload[5:] + tail)


def quantity_catalog_reply(unit_type, price_version=1, *, prices=(), disabled=frozenset()):
    from els_server.domain.season_pass_shop import active_templates

    active = active_templates(int(time.time()))
    if not prices and not disabled:
        prepared = _catalog(unit_type).catalogue_replies.get((price_version, active))
        if prepared is not None:
            return replace(prepared)
    return replace(_updated_catalogue(unit_type, price_version, active, prices, disabled))


def character_refresh_requirements(products):
    from els_server.domain.bag_capacity import PRODUCT_GROUPS
    from els_server.domain.bank_memberships import PRODUCTS as BANK_PRODUCTS
    from els_server.domain.careers import RULES as CAREER_RULES
    from els_server.domain.skill_expansion import ORDINARY_SKU
    offers=_catalog(None).quantity_by_sku
    templates={offers[sku]['template'] for sku,_ in products if sku in offers}
    capacities=any(t in PRODUCT_GROUPS or t in BANK_PRODUCTS for t in templates)
    careers=any(t in CAREER_RULES for t in templates)
    skills=any(sku==ORDINARY_SKU for sku,_ in products)
    return capacities or careers,capacities or skills,skills


@functools.lru_cache(maxsize=1)
def _ordinary_inventory_skus():
    from els_server.domain.armor_support_bundle import TEMPLATE as support
    from els_server.domain.bag_capacity import PRODUCT_GROUPS
    from els_server.domain.bank_memberships import PRODUCTS as bank
    from els_server.domain.careers import RULES as careers
    from els_server.domain.character_slots import PRODUCT as slot
    from els_server.domain.el_search_collection_tickets import SHOP_PRICES as collection
    from els_server.domain.palette_shop import TEMPLATES as palettes
    from els_server.domain.resonance_assist import SKU as assist
    from els_server.domain.resurrection_purchase import PRODUCT as resurrection
    from els_server.domain.skill_book_shop import BOOKS as skill_books
    from els_server.domain.skill_expansion import ORDINARY_SKU
    from els_server.domain.skill_page_shop import SKU as skill_page
    from els_server.storage.ariel_attendance import SKU_ACTIVATION
    # Only ordinary item delivery belongs to the character's own transaction.
    services = {ORDINARY_SKU, assist, skill_page, SKU_ACTIVATION}
    specialised = {support, slot, resurrection, *PRODUCT_GROUPS, *bank, *careers,
                   *collection, *palettes, *skill_books}
    return frozenset(sku for sku, offer in _catalog(None).quantity_by_sku.items()
                     if sku not in services and offer['template'] not in specialised)


@functools.lru_cache(maxsize=1)
def staged_inventory_units():
    """An installed catalog may reserve qualified unit offers for later sale."""
    path = Path(__file__).resolve().parents[1] / 'data/ed_shop_staged_units.json'
    staged = json.loads(path.read_bytes())
    if not isinstance(staged, list):
        raise ValueError('ED shop staged units must be a list')
    if not staged:
        return MappingProxyType({})

    base = _catalog(None)
    ordinary = _ordinary_inventory_skus()
    singles = {row['sku']: row for row in base.offers if row['sku'] in ordinary}
    by_template = {}
    for sku, offer in base.quantity_by_sku.items():
        if sku in ordinary:
            by_template.setdefault(offer['template'], set()).add(sku)
    units = {}
    for row in staged:
        if (not isinstance(row, dict) or set(row) != {'sku', 'template'}
                or any(type(value) is not int for value in row.values())):
            raise ValueError('Invalid staged ED shop unit')
        sku, template = row['sku'], row['template']
        offer = singles.get(sku)
        if offer is None or offer['template'] != template or offer['quantity'] != 1 or sku in units:
            raise ValueError('Staged ED shop unit must match a qualified single-item offer')
        units[sku] = (template, frozenset(by_template[template]))
    return MappingProxyType(units)


@functools.lru_cache(maxsize=1)
def staged_inventory_skus():
    return frozenset(sku for _, variants in staged_inventory_units().values() for sku in variants)


def ordinary_inventory_purchase(payload):
    try:products=ed_purchase_request(payload)
    except ValueError:return False
    ordinary=_ordinary_inventory_skus()
    return bool(products) and all(sku in ordinary for sku,_ in products)


def _inventory_receipt_state(db, uid, operation_id, response):
    import struct
    from els_server.storage.inventory_state import load_items

    saved = json.loads(db.execute('SELECT items_json FROM shop_purchase_receipts WHERE operation_id=?',
                                  (operation_id,)).fetchone()[0])
    uids = tuple(dict.fromkeys(item['uid'] for item in saved))
    current = {item['uid']: item for item in load_items(db, uid, item_uids=uids)} if uids else {}
    ed = db.execute('SELECT ed FROM reward_balances WHERE uid=?', (uid,)).fetchone()[0]
    same = (ed == struct.unpack_from('>Q', response, len(response)-8)[0]
            and all(current.get(item['uid']) == item for item in saved))
    return saved, ed, same


def purchase(path,payload,operation_id,uid=1001,*,prepare_career=None,prepare_skill_books=None,
             prepare_palette=None,prepare_resurrection=None,prepare_collection=None,scene_guard=None,shown_prices=()):
    from els_server.domain.bag_capacity import PRODUCT_GROUPS
    from els_server.storage.bag_capacity import expand
    from els_server.domain.bank_memberships import PRODUCTS as BANK_PRODUCTS
    from els_server.storage.bank_memberships import grant as grant_bank_membership
    uid=character_uid(uid)
    if uid!=1001:operation_id=f"{uid}:{operation_id}"
    if not isinstance(operation_id,str) or not 1<=len(operation_id)<=100:
        raise ValueError('Invalid shop operation identity')
    products=ed_purchase_request(payload)
    from els_server.domain.el_search_collection_tickets import BOOK_SKU, PAGE_EXPANSION, SHOP_SKUS
    collection_guard = None
    if any(sku in SHOP_SKUS for sku, _ in products):
        if prepare_collection is None:
            raise ValueError('Collection shop requires a current session')
        collection_guard = prepare_collection()
    book_quantity = dict(products).get(BOOK_SKU, 0)
    if book_quantity > 1:
        raise ValueError('Buy one collection book at a time')
    from els_server.domain.resurrection_purchase import requested as resurrection_request,PRODUCT as RESURRECTION_PRODUCT
    resurrection=resurrection_request(payload)
    if resurrection and not callable(prepare_resurrection):raise ValueError('Current ED resurrection actor callback required')
    if not resurrection and prepare_resurrection is not None:raise ValueError('Unexpected resurrection callback')
    from els_server.domain.palette_shop import guarded_request
    palette=guarded_request(payload)
    if palette and not callable(prepare_palette):raise ValueError('Current palette actor callback required')
    if not palette and prepare_palette is not None:raise ValueError('Unexpected palette actor callback')
    from els_server.domain.skill_page_shop import SKU as skill_page_sku
    from els_server.storage.ariel_attendance import SKU_ACTIVATION as ariel_sku
    from els_server.domain.season_pass_shop import SKUS as pass_skus
    from els_server.domain.resonance_assist import SKU as assist_sku
    if any(sku in (skill_page_sku,ariel_sku,assist_sku) or sku in pass_skus for sku,n in products):
        raise ValueError('Instant shop service requires current session authority')
    from els_server.domain.shop_quantities import batchable,delivery_plan,MAX_DELIVERY
    offers=_catalog(None).quantity_by_sku
    if any(sku not in offers for sku,_ in products):
        raise ValueError('Unknown local shop SKU')
    from els_server.domain.character_slots import PRODUCT as slot_product
    if sum(n*offers[sku]['quantity'] for sku,n in products if offers[sku]['template']==slot_product)>1:
        raise ValueError('Buy one character slot coupon at a time')
    from els_server.domain.careers import RULES as CAREER_RULES
    from els_server.domain.skill_book_shop import BOOKS
    career_products=[(offers[sku]['template'],n*offers[sku]['quantity']) for sku,n in products if offers[sku]['template'] in CAREER_RULES]
    if career_products and (len(products)!=1 or career_products[0][1]!=1):
        raise ValueError('Buy one career service at a time')
    book_products=[offers[sku]['template'] for sku,n in products if offers[sku]['template'] in BOOKS]
    if any(n*offers[sku]['quantity']!=1 for sku,n in products if offers[sku]['template'] in BOOKS):
        raise ValueError('Buy one skill book of each grade')
    bank_groups=[BANK_PRODUCTS[offers[sku]['template']][0] for sku,n in products if offers[sku]['template'] in BANK_PRODUCTS]
    if len(bank_groups)!=len(set(bank_groups)):raise ValueError('Only one membership per bank in a purchase')
    # Only stackable inventory products opt into the shop's 100-unit bound.
    bulk=any(batchable(offers[sku]) for sku,n in products)
    if (sum(n for _,n in products)>(MAX_DELIVERY if bulk else 36)
        or sum(n for sku,n in products if not batchable(offers[sku]))>36):
        raise ValueError('Local shop purchase quantity limit')
    digest=hashlib.sha256(payload).hexdigest()

    def prepared_response(db, response):
        if palette:prepare_palette(db)
        if resurrection:prepare_resurrection(db,None)
        if palette or resurrection or collection_guard or scene_guard:
            from els_server.protocol.protocol_codec import Event,encode_event
            encode_event(Event(0x201,kind=0x810,payload=response))
        if collection_guard:
            collection_guard(db)
        if scene_guard is not None:scene_guard(db)
        return response

    if len(products) == 1 and offers[products[0][0]]['template'] == PAGE_EXPANSION:
        from els_server.storage.read_scope import snapshot_connection
        with snapshot_connection(path) as db:
            db.execute('BEGIN')
            receipt_table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='shop_purchase_receipts'").fetchone()
            if receipt_table:
                old = db.execute('SELECT request_sha256,response FROM shop_purchase_receipts WHERE operation_id=?',
                                 (operation_id,)).fetchone()
                if old is not None:
                    if old[0] != digest:raise ValueError('Conflicting shop retry')
                    _, ed, same = _inventory_receipt_state(db, uid, operation_id, old[1])
                    response = old[1] if same else ed_purchase_ack(0, [], ed).payload
                    return prepared_response(db, response)

    with closing(sqlite3.connect(path,timeout=10)) as db:
        lease=None
        try:
            lease=begin_write(db)
            if scene_guard is not None:scene_guard(db)
            if palette:prepare_palette(db)
            if resurrection:prepare_resurrection(db,None)
            if collection_guard:
                collection_guard(db)
            ensure_inventory(db)
            db.execute('CREATE TABLE IF NOT EXISTS shop_purchase_receipts (operation_id TEXT PRIMARY KEY, request_sha256 TEXT NOT NULL, cost INTEGER NOT NULL CHECK(cost>=0), response BLOB NOT NULL, items_json TEXT NOT NULL, balances_json TEXT NOT NULL)')
            old=db.execute('SELECT request_sha256,response FROM shop_purchase_receipts WHERE operation_id=?',(operation_id,)).fetchone()
            if old:
                if old[0]!=digest:raise ValueError('Conflicting shop retry')
                if resurrection:
                    from els_server.storage.resurrection_counter import count as resurrection_count
                    prepare_resurrection(db,resurrection_count(db,uid))
                if book_products:
                    ed=db.execute('SELECT ed FROM reward_balances WHERE uid=?',(uid,)).fetchone()[0]
                    if prepare_skill_books is not None:prepare_skill_books(db,None,None,True)
                    response=prepared_response(db, ed_purchase_ack(0,[],ed).payload)
                    commit_write(db)
                    return response
                if career_products:
                    # Never apply a transition twice, or re-display an old item
                    # UID/ED balance from purchases predating automatic use.
                    ed=db.execute('SELECT ed FROM reward_balances WHERE uid=?',(uid,)).fetchone()[0]
                    if prepare_career is not None:prepare_career(db,None,None,True)
                    response=prepared_response(db, ed_purchase_ack(0,[],ed).payload)
                    commit_write(db)
                    return response
                # Every inventory product can move, expire or be consumed.
                # Once any saved item or ED changes, an old 810 must not restore
                # historical positions, item state or an earlier ED balance.
                saved, ed, same = _inventory_receipt_state(db, uid, operation_id, old[1])
                if not same:
                    response=ed_purchase_ack(0,[],ed).payload
                    response=prepared_response(db, response)
                    commit_write(db)
                    return response
                from els_server.domain.skill_expansion import ORDINARY_SKU
                if (any(offers[sku]['template'] in BANK_PRODUCTS for sku,n in products)
                    or all(sku==ORDINARY_SKU or offers[sku]['template'] in PRODUCT_GROUPS for sku,n in products)):
                    # A replay after another purchase must not display an old ED balance.
                    ed=db.execute('SELECT ed FROM reward_balances WHERE uid=?',(uid,)).fetchone()[0]
                    return prepared_response(db, ed_purchase_ack(0,[],ed).payload)
                # Old slot-coupon receipts contain the unusable cash template.
                response=ed_purchase_ack(0,saved,ed).payload if any(offers[sku]['template']==slot_product for sku,n in products) else old[1]
                response=prepared_response(db, response)
                commit_write(db)
                return response
            commerce = commerce_updates.current()
            if 'ed_shop' in commerce.paused:
                raise ValueError('ED 商城临时暂停')
            unavailable = commerce.unavailable_skus()
            if any(sku in unavailable for sku, _ in products):
                raise ValueError('商城商品已暂停销售')
            cost = commerce_updates.quoted_cost(commerce.prices, shown_prices, offers, products)
            unit_type=stored_character_type(db,uid)
            allowed=_catalog(unit_type).quantity_by_sku
            if any(sku not in allowed for sku,_ in products):raise ValueError('Shop product is not available for this character')
            balances=validate_balances(db.execute('SELECT ed,experience,revision FROM reward_balances WHERE uid=?',(uid,)).fetchone())
            if book_quantity:
                from els_server.domain.character_rules import CLASSES
                from els_server.storage.el_search_collection import is_active
                level, unit_class = db.execute('SELECT level,unit_class FROM characters WHERE uid=?', (uid,)).fetchone()
                if level < 99 or CLASSES[unit_class]['stage'] == 0:
                    return ed_purchase_ack(2490, [], balances['ed']).payload
                if is_active(db, uid):
                    return ed_purchase_ack(2491, [], balances['ed']).payload
            if any(offers[sku]['template']==slot_product for sku,n in products):
                from els_server.storage.character_slots import require_room
                slot_account=db.execute('SELECT account_id FROM character_owners WHERE uid=?',(uid,)).fetchone()
                if slot_account is None:raise ValueError('Character slot purchase ownership')
                require_room(db,slot_account[0])
            if balances['ed']<cost:raise ValueError('Insufficient ED')
            if resurrection:
                from els_server.storage.resurrection_counter import count as resurrection_count,MAX_COUNT
                from els_server.storage.known_resurrection import _set as set_resurrection_count
                gain=sum(n*offers[sku]['quantity']for sku,n in products if offers[sku]['template']==RESURRECTION_PRODUCT)
                current=resurrection_count(db,uid)
                if not 1<=gain<=MAX_DELIVERY or current>MAX_COUNT-gain:raise ValueError('Paid resurrection count bound')
                set_resurrection_count(db,uid,current+gain)
            career_state=None
            if career_products:
                from els_server.storage.careers import apply_transition
                career_state=apply_transition(db,uid,career_products[0][0])
            book_state=None
            if book_products:
                from els_server.domain.skill_unlocks import catalog as seal_catalog
                from els_server.storage.skill_unlocks import apply_unlock
                for template in sorted(book_products,key=lambda t:seal_catalog()['books'][str(t)]['seal_group']):
                    character,previous=apply_unlock(db,uid,seal_catalog()['books'][str(template)]['seal_group'])
                    book_state=(character,previous if book_state is None else book_state[1])
            from els_server.domain.skill_expansion import ORDINARY_SKU
            from els_server.storage.skill_expansion import grant_ordinary
            for sku,n in products:
                if sku==ORDINARY_SKU:
                    if n!=1:raise ValueError('Skill expansion quantity must be one')
                    grant_ordinary(db,uid)
                elif offers[sku]['template'] in PRODUCT_GROUPS:
                    expand(db,uid,offers[sku]['template'],n)
                elif offers[sku]['template'] in BANK_PRODUCTS:
                    grant_bank_membership(db,uid,offers[sku]['template'],n)
            from els_server.domain.fashion_bundles import delivery
            from els_server.domain.armor_support_bundle import TEMPLATE as support_template,delivery as support_delivery
            support_count=sum(n for sku,n in products if offers[sku]['template']==support_template)
            support_plan=support_delivery(db,uid,support_count,int(time.time())) if support_count else []
            plan=[]
            for sku,n in products:
                template=offers[sku]['template']
                if template==support_template:continue
                if template==RESURRECTION_PRODUCT or sku==ORDINARY_SKU or template in PRODUCT_GROUPS or template in BANK_PRODUCTS or template in CAREER_RULES or template in BOOKS:continue
                members=delivery(template,n,unit_type)
                if members is None:members=[(template,n*offers[sku]['quantity'])]
                plan.extend({'template':t,'metadata':VERIFIED_TEMPLATES[t],
                             'group':TEMPLATE_BAG_GROUPS[t],'quantity':count} for t,count in members)
            plan=delivery_plan(plan,offers,products)+support_plan
            if resurrection and sum(p['quantity']for p in plan)+gain>MAX_DELIVERY:raise ValueError('Combined physical and resurrection delivery bound')
            from els_server.domain.fashion_singles import onepiece_templates
            from els_server.domain.character_custom import MAGIC_SCROLL
            shop_templates=frozenset(p['template'] for p in plan if p['template'] in onepiece_templates())
            from els_server.domain.armor_coupon_shop import TEMPLATES as armor_coupons
            shop_templates|=frozenset(p['template'] for p in plan if p['template'] in armor_coupons or p['template']==MAGIC_SCROLL)
            if any(offers[sku]['template']==PAGE_EXPANSION_SHOP_ITEM for sku,_ in products):
                shop_templates|={PAGE_EXPANSION_SHOP_ITEM}
            from els_server.domain.dungeon_ticket_shop import TEMPLATES as shop_tickets,purchase_source
            ticket_plan=[p for p in plan if p['template'] in shop_tickets]
            ordinary_plan=[p for p in plan if p['template'] not in shop_tickets]
            items=grant_items(db,ordinary_plan,uid,shop_templates=shop_templates or None,max_quantity=max(999,6000*support_count),scoped_stacks=True) if ordinary_plan else []
            if ticket_plan:
                source=purchase_source(db,uid,operation_id,digest,ticket_plan)
                items+=grant_items(db,ticket_plan,uid,raid_reward_source=source,scoped_stacks=True)
            balances['ed']-=cost;balances['revision']+=1
            validate_balances(tuple(balances[k] for k in ('ed','experience','revision')))
            response=ed_purchase_ack(0,items,balances['ed']).payload
            db.execute('UPDATE reward_balances SET ed=?,revision=? WHERE uid=?',(balances['ed'],balances['revision'],uid))
            if career_state is not None and prepare_career is not None:
                # Encode the career and skill notifications before any debit,
                # state change or receipt can commit.
                prepare_career(db,*career_state,False)
            if book_state is not None and prepare_skill_books is not None:
                prepare_skill_books(db,*book_state,False)
            if resurrection:prepare_resurrection(db,resurrection_count(db,uid))
            db.execute('INSERT INTO shop_purchase_receipts VALUES (?,?,?,?,?,?)',(operation_id,digest,cost,response,json.dumps(items,sort_keys=True),json.dumps(balances,sort_keys=True)))
            response=prepared_response(db, response)
            from els_server.runtime_updates import controller
            controller_instance=controller()
            from contextlib import nullcontext
            with (controller_instance.lock if controller_instance is not None else nullcontext()):
                latest=commerce_updates.current() if controller_instance is None else controller_instance.rules.commerce
                unavailable = latest.unavailable_skus()
                if 'ed_shop' in latest.paused or any(sku in unavailable for sku,_ in products):
                    raise ValueError('商城商品已暂停销售')
                if commerce_updates.quoted_cost(latest.prices,shown_prices,offers,products)!=cost:
                    raise ValueError('商城报价已变化')
                commit_write(db)
            return response
        except BaseException:
            db.rollback();raise
        finally:
            if lease is not None:
                # Validation-only returns keep their old rollback boundary.
                try:
                    if db.in_transaction:db.rollback()
                finally:
                    end_write(lease,failed=sys.exc_info()[0] is not None)


def bank_purchase_refresh(path,payload,operation_id,uid,response):
    """Any inventory purchase replay restores current affected slots."""
    from els_server.storage.equipment_receipt_state import current_slot_changes
    from els_server.storage.inventory_management import _updates
    from els_server.storage.read_scope import snapshot_connection
    import struct
    ed_purchase_request(payload)
    result, _, item_count = struct.unpack_from('>iII', response)
    if result or item_count:return []
    if uid!=1001:operation_id=f'{uid}:{operation_id}'
    with snapshot_connection(path) as db:
        db.execute('BEGIN')
        row=db.execute('SELECT items_json FROM shop_purchase_receipts WHERE operation_id=?',(operation_id,)).fetchone()
        if row is None:raise ValueError('Missing committed bank purchase receipt')
        saved=json.loads(row[0])
        if not saved:return []
        points=sorted({(i['group'],i['slot']) for i in saved})
        changes=current_slot_changes(db,uid,points,{i['uid'] for i in saved})
        return _updates(sorted(changes,key=lambda change:change[0]))
