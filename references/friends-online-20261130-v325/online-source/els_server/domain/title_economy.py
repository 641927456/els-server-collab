"""Owned title's dungeon economy, separate from native combat/HP effects.

Rates come from current tables. Float32 product/truncation and positive ED
minimum one reuse legacy reward semantics as bounded local compatibility;
current CN rounding and stacking with other bonus sources remain unverified.
Conditional effects require the server's committed/issued dungeon identity,
current enum DT_SECRET3 and explicit current dungeon table type3.
"""
import functools,struct,time
from contextlib import nullcontext
from els_server.performance import clock_stage
from els_server.domain.title_option_data import catalog
from els_server.domain.reward_attributes import ED, EXP

REVIEWED=frozenset((20205,20210,20215,20305,20307,20308,20310,60914,60928,74044,74097,87017))
CONDITIONAL=frozenset((200164,200167,300006))
HELD=frozenset()
_GROUPS={'m_setMonsterIDForDamageUp','m_SkillLevelUpID','m_SetMonsterIDDamageReduced','m_setMonsterIDForEvade'}
f32=lambda v:struct.unpack('<f',struct.pack('<f',v))[0]

@functools.lru_cache(maxsize=1)
def effects():
    result={}
    for key in REVIEWED|CONDITIONAL:
        row=catalog()[key];field=ED if ED in row else EXP
        if key in CONDITIONAL:
            expected={'ID',field,'TYPE','STAT','DUNGEON_ONLY','DUNGEON_ONLY_TYPE'}
            if key in (200164,200167):expected.add('m_bUseDescEvadeByMonsterAttack')
            if row.get('DUNGEON_ONLY_TYPE')!=3 or row.get('m_bUseDescEvadeByMonsterAttack',1)!=1:raise ValueError('Unreviewed conditional title economy')
        else:
            expected={'ID',field,'TYPE','STAT'}|_GROUPS
            if key not in (60914,60928):expected.add('DUNGEON_ONLY')
            if any(row[k]!='Group 0' for k in _GROUPS):raise ValueError('Unreviewed grouped title economy')
        if set(row)!=expected or row['STAT'] or row['TYPE']!=(1 if key in (60914,60928) else 7) or row.get('DUNGEON_ONLY',1)!=1:raise ValueError('Unreviewed title economy condition')
        value=row[field]
        if type(value) not in (int,float) or not 0<value<=1:raise ValueError('Title economy rate bound')
        result[key]=(field,f32(value),row.get('DUNGEON_ONLY_TYPE',0))
    return result

def bonus(base,rate,*,ed=False):
    if not base or not rate:return 0
    value=int(f32(f32(base)*rate))
    return max(1,value) if ed else value

@functools.lru_cache(maxsize=1)
def dungeon_types():
    from els_server.game_data import client_data
    from types import MappingProxyType
    import json
    data=client_data()
    if data.resource('Enum.lua')['DUNGEON_TYPE']['DT_SECRET']!=3:raise ValueError('Current secret dungeon enum changed')
    result={}
    with data.connect() as db:
        for dungeon,raw in db.execute('SELECT id,definition FROM dungeons'):
            # Missing type establishes no conditional mode, including secret.
            mode=json.loads(raw).get('m_eDungeonType',0)
            if type(mode) is not int or not 0<=mode<8:raise ValueError('Current dungeon type bound')
            result[dungeon]=mode
    return MappingProxyType(result)

def dungeon_type(dungeon):
    try:return dungeon_types()[dungeon]
    except KeyError:raise ValueError(f'Unknown dungeons identity: {dungeon}') from None


def _equipped_options(db, uid, now):
    from els_server.storage import titles
    from els_server.domain.titles import definition
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='characters'").fetchone():
        return 0, ()
    if not db.execute('SELECT 1 FROM characters WHERE uid=?', (uid,)).fetchone():
        return 0, ()
    active = titles.equipped(db, uid, now)
    return active, sorted({v for v in definition(active)['SOCKET_OPTION'].values() if v}) if active else ()


def kill_experience_rate(db, uid, now):
    """Ordinary maps resolve the worn experience sources inside the kill writer."""
    from els_server.domain.reward_attributes import gear_bonus
    from els_server.game_data import client_data
    _, options = _equipped_options(db, uid, now)
    exp_rate = 0.
    for option in options:
        row = effects().get(option)
        if row is not None and row[0] == EXP and not row[2]:
            exp_rate = f32(exp_rate + row[1])
    with client_data().read_session():
        exp_rate = f32(exp_rate + gear_bonus(db, uid, (EXP,), now)[EXP] / 10000)
    return exp_rate


def resolve(db,uid,source,base_ed,base_exp,dungeon,*,now=None,read_collection=None,kill_sources=None):
    # No implicit title schema/ownership or new acquisition is created here.
    mode=dungeon_type(dungeon)
    now=int(time.time()) if now is None else now
    measure=clock_stage if source=='ground_ed' else nullcontext
    options=[];skipped=[];ed_rate=exp_rate=0.0
    live_share = 1
    if kill_sources is not None and kill_sources.total:
        # Clear EXP is still based on the existing pre-equipment kill basis.
        # Weight the worn rates by credited kill basis. A constant rate keeps
        # its original clear value even when elixir or rest boosts the kills.
        exp_rate = f32(kill_sources.equipment_weighted / kill_sources.total)
        live_share = kill_sources.legacy / kill_sources.total
    with measure('coin_title'):
        active, title_options = _equipped_options(db, uid, now)
    if title_options:
        for key in title_options:
            if key not in REVIEWED|CONDITIONAL:continue
            field,rate,required=effects()[key]
            # Current CN secret clear rewards accept only secret-specific
            # options; these clear-only effects never augment ground coins.
            if required and (mode!=required or source!='clear') or not required and mode==3:
                skipped.append(key);continue
            options.append(key)
            if field==ED:ed_rate=f32(ed_rate+rate)
            elif source=='clear':exp_rate=f32(exp_rate+rate*live_share)
    from els_server.domain.equipment_economy import resolve as equipment_effects
    from els_server.storage.inventory_state import load_items
    worn=None
    def read_worn():
        # Both effect readers consume the same worn items before any reward writes.
        nonlocal worn
        if worn is None:worn=load_items(db,uid,bag_groups=(9,))
        return worn
    equipment=equipment_effects(db,uid,source,mode,now=now,read_worn=read_worn)
    ed_rate=f32(ed_rate+equipment['ed_rate']);exp_rate=f32(exp_rate+equipment['experience_rate'])
    from els_server.domain.ariel_attendance_mark import economy as ariel_mark_economy
    ariel=ariel_mark_economy(db,uid,source,now=now) if mode!=3 else dict(experience_rate=0.)
    exp_rate=f32(exp_rate+ariel['experience_rate'])
    from els_server.storage.collection_synergy import effect_snapshot
    from els_server.domain.el_search_effects import economic as collection_economic
    from els_server.domain.el_search_effects import eligible as collection_dungeon
    ordinary=collection_dungeon(dungeon)
    with measure('coin_collection'):
        collection=dict(ed_bp=0,experience_bp=0,options=[])
        if ordinary:
            saved=effect_snapshot(db,uid) if read_collection is None else read_collection()
            collection=collection_economic(saved,now=now)
    ed_rate=f32(ed_rate+collection['ed_bp']/10000)
    if source=='clear':exp_rate=f32(exp_rate+collection['experience_bp']/10000)
    from els_server.domain.guild_effects import economy as guild_services
    from els_server.storage.bank_state import account_for
    with measure('coin_guild'):
        guild=guild_services(db,uid,account_for(db,uid),now)
    if source=='clear' and mode!=3:exp_rate=f32(exp_rate+guild['experience_rate'])
    ed_rate=f32(ed_rate+guild['ed_rate'])
    from els_server.storage.pet_support import active_effects
    pet_exp=active_effects(db,uid,now=now).get(EXP,0.) if source=='clear' and mode!=3 else 0.
    exp_rate=f32(exp_rate+pet_exp)
    personal={}
    if ordinary and (base_ed or base_exp and source=='clear'):
        from els_server.domain.reward_attributes import gear_bonus,resonance_bonuses
        fields=tuple(field for field,base in ((ED,base_ed),(EXP,base_exp if source=='clear' and live_share else 0)) if base)
        # Only the clear path shares a complete worn projection with
        # equipment effects. Ground coins read the instances with options.
        with measure('coin_gear'):
            gear=gear_bonus(db,uid,fields,now,read_worn=read_worn if source=='clear' else None) if fields else {}
        with measure('coin_resonance'):
            stats = tuple(stat for stat, base in ((14, base_ed), (13, base_exp if source=='clear' else 0)) if base)
            resonance=resonance_bonuses(db,uid,stats,now)
        if base_ed:
            personal[ED] = gear[ED] + resonance[14]
        if source=='clear' and base_exp:
            personal[EXP] = gear.get(EXP, 0) * live_share + resonance[13]
        ed_rate=f32(ed_rate+personal.get(ED,0)/10000)
        exp_rate=f32(exp_rate+personal.get(EXP,0)/10000)
    ed_extra=bonus(base_ed,ed_rate,ed=True);exp_extra=bonus(base_exp,exp_rate)
    result=dict(version=3,owner=uid,source=source,dungeon=dungeon,dungeon_type=mode,title=active,options=options,held_options=[],skipped_mode_options=skipped,equipment=equipment,
                ed_rate=ed_rate,experience_rate=exp_rate,base_ed=base_ed,base_experience=base_exp,
                bonus_ed=ed_extra,bonus_experience=exp_extra,ed=base_ed+ed_extra,experience=base_exp+exp_extra)

    if guild['effects']['guild']:result['guild_effects']=guild['effects']
    if collection['options']:result['collection']=collection
    if ariel['experience_rate']:result['ariel_mark']=ariel
    if pet_exp:result['pet_accessory_experience_rate']=pet_exp
    if any(personal.values()):result['personal_basis_points']=personal
    return result
