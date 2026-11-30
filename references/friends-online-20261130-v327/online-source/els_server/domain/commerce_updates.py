"""Signed commerce settings. Existing writers own eligibility, receipts and settlement."""
from dataclasses import dataclass
from functools import lru_cache
from types import MappingProxyType


WRITERS = frozenset({
    'ed_shop', 'npc_purchase', 'npc_material_exchange', 'manufacture',
    'repair', 'manual_consumable', 'paid_enhancement', 'activity_participation',
    'coupon_redemption', 'black_market_enrollment', 'player_trade_invitation',
    'season_pass_purchase', 'player_mail_send',
})


@dataclass(frozen=True)
class Commerce:
    prices: tuple = ()
    unit_prices: tuple = ()
    paused: frozenset = frozenset()
    disabled_units: tuple = ()
    disabled_skus: frozenset = frozenset()
    enabled_units: tuple = ()
    enabled_skus: frozenset = frozenset()

    def snapshot(self):
        return dict(ed_unit_prices=[dict(sku=sku, template=template, base_price=base, price=price)
                                    for sku, template, base, price in self.unit_prices],
                    paused=sorted(self.paused),
                    disabled_ed_units=[dict(sku=sku, template=template)
                                       for sku,template in self.disabled_units],
                    enabled_ed_units=[dict(sku=sku, template=template)
                                      for sku,template in self.enabled_units])

    def unavailable_skus(self):
        from els_server.storage.shop_state import staged_inventory_skus

        staged = staged_inventory_skus()
        return self.disabled_skus | (staged - self.enabled_skus) if staged else self.disabled_skus


BASELINE = Commerce()


def compile_commerce(value, *, availability=False, listing=False):
    fields = {'ed_unit_prices', 'paused'}
    if availability:
        fields.add('disabled_ed_units')
    if listing:
        fields.add('enabled_ed_units')
    if (not isinstance(value, dict) or set(value) != fields
            or not isinstance(value['ed_unit_prices'], list) or len(value['ed_unit_prices']) > 64
            or not isinstance(value['paused'], list) or any(type(key) is not str for key in value['paused'])):
        raise ValueError('热更交易配置格式无效')
    paused = frozenset(value['paused'])
    if not paused <= WRITERS or len(paused) != len(value['paused']):
        raise ValueError('热更交易暂停入口无效')
    removed = value.get('disabled_ed_units', [])
    if not isinstance(removed, list) or len(removed) > 64:
        raise ValueError('商城下架清单无效')
    added = value.get('enabled_ed_units', [])
    if not isinstance(added, list):
        raise ValueError('商城上架清单无效')
    enabled = {}
    visible = set()
    if added:
        from els_server.storage.shop_state import staged_inventory_units

        staged = staged_inventory_units()
        for row in added:
            if (not isinstance(row, dict) or set(row) != {'sku', 'template'}
                    or any(type(member) is not int for member in row.values())):
                raise ValueError('商城上架条目无效')
            sku, template = row['sku'], row['template']
            prepared = staged.get(sku)
            if prepared is None or prepared[0] != template or sku in enabled:
                raise ValueError('商城上架只接受待售清单中已登记的单件商品')
            enabled[sku] = template
            visible.update(prepared[1])
    if not value['ed_unit_prices'] and not removed:
        return Commerce(paused=paused, enabled_units=tuple(sorted(enabled.items())), enabled_skus=frozenset(visible))

    from els_server.domain.npc_sale import full_durability_resale_ed
    from els_server.storage.shop_state import _catalog, _ordinary_inventory_skus, ice_price_floors

    base = _catalog(None)
    singles = {row['sku']: row for row in base.offers}
    supported = _ordinary_inventory_skus()
    variants = {}
    for sku, offer in base.quantity_by_sku.items():
        if sku in supported:
            variants.setdefault(offer['template'], []).append(offer)
    units = {}
    prices = {}
    for row in value['ed_unit_prices']:
        if (not isinstance(row, dict) or set(row) != {'sku', 'template', 'base_price', 'price'}
                or any(type(v) is not int for v in row.values())):
            raise ValueError('热更商城价格条目无效')
        sku, price = row['sku'], row['price']
        offer = singles.get(sku)
        if offer is None or sku not in supported or offer['quantity'] != 1 or sku in units:
            raise ValueError('只能热更已登记普通 ED 商城单件商品')
        template = offer['template']
        if (row['template'], row['base_price']) != (template, offer['price']):
            raise ValueError('商城商品身份或安装价已变化')
        floor = max(full_durability_resale_ed(template), ice_price_floors().get(template, 0))
        family = variants[template]
        if not 0 <= floor <= price < 2**31 or any(
                max(item['price'], price * item['quantity']) >= 2**31 for item in family):
            raise ValueError('热更商城价格超出原生格式或现有售价下限')
        for item in family:
            prices[item['sku']] = price * item['quantity']
        units[sku] = (sku, template, offer['price'], price)
    disabled = {}
    hidden = set()
    for row in removed:
        if (not isinstance(row, dict) or set(row) != {'sku', 'template'}
                or any(type(v) is not int for v in row.values())):
            raise ValueError('商城下架条目无效')
        sku, template = row['sku'], row['template']
        offer = singles.get(sku)
        if (offer is None or sku not in supported or offer['quantity'] != 1
                or offer['template'] != template or sku in disabled):
            raise ValueError('商城下架只接受已登记普通单件商品')
        disabled[sku] = template
        hidden.update(item['sku'] for item in variants[template])
    return Commerce(tuple(sorted(prices.items())), tuple(sorted(units.values())), paused,
                    tuple(sorted(disabled.items())), frozenset(hidden),
                    tuple(sorted(enabled.items())), frozenset(visible))


def current():
    from els_server.runtime_updates import active

    return active().commerce


def require_open(writer):
    if writer in current().paused:
        raise ValueError('本交易入口已临时暂停')


@lru_cache(maxsize=32)
def price_index(prices):
    return MappingProxyType(dict(prices))


def quoted_cost(current_prices, shown_prices, offers, products):
    """The native purchase has no quote ID. Refuse a SKU whose visible ED changed."""
    current = price_index(current_prices)
    shown = price_index(shown_prices)
    total = 0
    for sku, count in products:
        base = offers[sku]['price']
        latest = current.get(sku, base)
        if shown.get(sku, base) != latest:
            raise ValueError('商城价格已变更，请重新打开商城')
        total += latest * count
    return total
