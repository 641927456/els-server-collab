"""Minimal connection-local business phases for the single-player experiment."""

from els_server.protocol.local_messages import responses,character_list,client_economy_fields,character_gate_notice,inventory_initialization,optional_player_initializations,skill_slots_initialization,i32,u32,wstring,LOCAL_TOWN_MAP

from els_server.protocol.protocol_codec import Event
from els_server.config import DEFAULT_CHANNEL_NAME

import struct

import math

import threading

import uuid

import hashlib

from els_server.domain.dungeon_clock import DungeonClock

from els_server.domain.social_lobby import ready as lobby_ready, room_ready
from els_server.storage.local_state import DEFAULT_LOCATION,TOWN_SCENES,scene_ready_location,movement_location,validate_location

from els_server.domain.ui_layout import DEFAULT_LAYOUT,encode_layout,decode_layout

from els_server.protocol.local_messages import key_bindings_initialization

from els_server.domain.key_bindings import DEFAULT_BINDINGS,validate_bindings

from els_server.domain.skill_state import DEFAULT_SLOTS,validate_slots,equip_request

from els_server.domain.skill_rules import equippable_skills,upgraded_slots

import els_server.protocol.dungeon_messages as dungeon_messages  # Pin experimental builders at startup with local_messages.



# Native DLG_Map_House dialogue buttons for the signed DX11 build. Town
# admission uses the existing house locations from Village and House.
NPC_OPENING_HOUSES = {
    0: frozenset({
        40000, 40004, 40006, 40007, 40008, 40009, 40011, 40013, 40014,
        40015, 40016, 40017, 40018, 40019, 40020, 40029, 40031, 40034,
        40035, 40040, 40041, 40044, 40053, 40055, 40056, 40075, 40076,
        40077, 40092, 40132, 40133, 40134, 40164, 40166, 40167, 40194,
        40195, 40196, 40256, 40260, 40261, 40262, 40273, 40274, 40310,
    }),
    1: frozenset({
        40004, 40008, 40013, 40016, 40017, 40019, 40029, 40031, 40044,
        40055, 40076, 40134, 40165, 40166, 40167, 40195, 40256, 40257,
        40261, 40271, 40272, 40273, 40274, 40310, 40326,
    }),
    2: frozenset({
        40007, 40010, 40011, 40014, 40016, 40017, 40020, 40029, 40035,
        40040, 40056, 40075, 40132, 40165, 40166, 40174, 40193, 40194,
        40256, 40257, 40260, 40271, 40272, 40273, 40274, 40310, 40326,
    }),
}


class SessionOrderError(ValueError):pass



def _prepare_inventory_catalogs():
    from els_server.domain.owned_growth_items import install as install_owned_growth
    install_owned_growth()
    from els_server.domain.quick_start import install_inventory as install_quick_start
    install_quick_start()


class LocalAccount:

    def __init__(self,store=None,account_id=1,account_name='local'):

        self.account_id=account_id;self.account_name=account_name

        self.terms_accepted=False;self.lock=threading.Lock();self.store=store

        self.uid=store.uid if store else 1001

        self.characters=None;self.character_accounts={};self.root=self

        self.location=store.load() if store else dict(DEFAULT_LOCATION)

        self.layout=store.load_layout() if store else DEFAULT_LAYOUT

        self.bindings=store.load_bindings() if store else DEFAULT_BINDINGS

        self.skills=store.load_skills() if store else DEFAULT_SLOTS

        self.reward_store=None;self.inventory_store=None

    def _reuse_characters(self,characters,path):
        from pathlib import Path
        from els_server.storage.characters import Characters
        if (type(characters) is not Characters or type(self.account_id) is not int
                or not 1<=self.account_id<2**63
                or type(characters.account_id) is not int or characters.account_id!=self.account_id
                or characters.path!=Path(path)):
            raise ValueError('Character roster path/account mismatch')
        return characters

    def enable_characters(self,*,characters=None):

        if characters is not None:self._reuse_characters(characters,self.store.path)
        self.enable_inventory()

        from els_server.storage.characters import Characters

        self.characters=characters if characters is not None else Characters(self.store.path,self.account_id)

        from els_server.storage.role_loadout import repair_created_loadouts

        self.initial_loadout_repair=repair_created_loadouts(self.store.path)

        from els_server.storage.master_presets import repair as repair_master_presets

        self.master_preset_repair=repair_master_presets(self.store.path)

        self.character_accounts[self.uid]=self

    def character_identity(self):
        from els_server.storage.read_scope import role_projection
        return role_projection(self,self._character_identity_projection,projection='identity')

    def _character_identity_projection(self):
        return self.characters.identity(self.uid) if self.characters else None

    def character(self):
        from els_server.storage.read_scope import role_projection
        return role_projection(self,self._character_projection)

    def arrival_unit(self):
        from els_server.storage.read_scope import role_projection
        return role_projection(self,self._arrival_unit_projection,projection='arrival-unit')

    def _arrival_unit_projection(self):
        return self._character_projection(arrival_unit=True)

    def _character_projection(self,*,arrival_unit=False):
        if self.characters is None:
            return None
        if arrival_unit and self.store is not None:
            character=self.characters.arrival_unit(self.uid)
        else:
            character=self.characters.get(self.uid,include_account_fields=self.store is not None)

        if character is not None and self.store is not None:

            from els_server.domain.owned_gm_equipment_qa import authorized_equipment
            gm_items=authorized_equipment(self)
            if gm_items:character['_owned_gm_equipment']=gm_items
        return character

    def for_character(self,uid,*,for_selection=False):

        if self.characters is None:

            if uid!=self.uid:raise ValueError('Unknown character')

            return self

        self.characters.identity(uid,for_selection=for_selection)

        root=self.root

        if uid not in root.character_accounts:

            from els_server.storage.local_state import LocalState

            account=LocalAccount(LocalState(self.store.path,uid),self.account_id,self.account_name)

            account.root=root;account.characters=self.characters

            account.enable_inventory();root.character_accounts[uid]=account

        return root.character_accounts[uid]

    def character_list(self,*,rows=None,views=None):
        if rows is None:rows=self.characters.list()
        if views is None:
            cold=[row['uid'] for row in rows if row['uid'] not in self.root.character_accounts]
            views=self._cold_roster_views(cold)
        result=[]
        for row in rows:
            values=views.get(row['uid'])
            if values is None:
                # A live actor can own coordinates which have not flushed.
                # An unready save still uses its existing initializer.
                account=self.for_character(row['uid'])
                snapshot=account.get_inventory_snapshot(equipped_only=True)
                values=dict(economy=snapshot['balances'],items=snapshot['items'],location=account.get_location())
            result.append(dict(row,**values))
        return result

    def _cold_roster_views(self,uids,*,roster_db=None):
        if not uids:return {}
        from contextlib import nullcontext

        _prepare_inventory_catalogs()
        from els_server.storage.read_scope import snapshot_connection
        from els_server.storage.initialization_checks import roster_store_ready,inventory_owner_ready
        from els_server.storage.local_state import saved_location,saved_location_view
        from els_server.storage.inventory_state import load_equipped_items
        from els_server.storage.reward_state import validate_balances
        from els_server.storage.erp_support_quest_scope import _table_snapshot
        views={}
        with (snapshot_connection(self.characters.path) if roster_db is None else nullcontext(roster_db)) as db:
            if roster_db is None:
                db.execute('BEGIN')
            with _table_snapshot(db):
                ready=roster_store_ready(db)
                states={}
                if ready and roster_db is not None:
                    marks=','.join('?' for _ in uids)
                    states={row[0]:row[1:] for row in db.execute(
                        f"""SELECT l.uid,l.town,l.board,l.progress,l.x,l.y,l.z,l.revision,b.ed,b.experience,b.revision
                        FROM location l JOIN reward_balances b ON b.uid=l.uid WHERE l.uid IN ({marks})""",uids)}
                for uid in uids:
                    # The native 485 projection checked owner, lifecycle and
                    # bag capacity for these exact rows in this same snapshot.
                    if roster_db is None:
                        self.characters._identity(db,uid)
                    if not ready:continue
                    try:
                        if roster_db is None:
                            location=saved_location(db,uid)
                            balance=db.execute('SELECT ed,experience,revision FROM reward_balances WHERE uid=?',(uid,)).fetchone()
                        else:
                            state=states.get(uid)
                            if state is None:continue
                            location=saved_location_view(state[:7])
                            balance=state[7:]
                        economy=validate_balances(balance)
                    except (ValueError,TypeError):
                        continue
                    if inventory_owner_ready(db,uid):
                        items=load_equipped_items(db,uid,bag_capacities_checked=roster_db is not None)
                        views[uid]=dict(economy=economy,items=items,location=location)
        return views

    def enable_rewards(self):

        if self.store is None:raise ValueError('Persistent rewards require a save file')

        with self.lock:

            if self.reward_store is None:

                from els_server.storage.reward_state import RewardState
                self.reward_store=RewardState(self.store.path,self.uid,account_id=self.account_id)
        return self.reward_store

    def get_reward_balances(self):

        return self.enable_rewards().balances()

    def enable_inventory(self):
        _prepare_inventory_catalogs()
        self.enable_rewards()

        with self.lock:

            if self.inventory_store is None:

                from els_server.storage.inventory_state import InventoryState

                self.inventory_store=InventoryState(self.store.path,self.uid)

        return self.inventory_store

    def get_inventory_snapshot(self,*,equipped_only=False,item_uid=None,item_uids=(),repair_circuits=None,include_temporary=False):

        inventory=self.enable_inventory()

        # Circuit compatibility repair only writes unequipped group 1.
        # Roster and town worn-only packets neither carry nor consume it.
        if repair_circuits is None:
            repair_circuits=not equipped_only or item_uid is not None or bool(item_uids)
        if self.store and repair_circuits:

            from els_server.storage.equipment_circuits import repair_missing

            repair_missing(self.store.path,self.uid)

        from els_server.storage.read_scope import inventory_projection
        if include_temporary:
            load=lambda:inventory.snapshot(include_temporary=True)
            projection='inventory-with-temporary'
        elif item_uid is not None:
            load=lambda:inventory.snapshot(item_uid=item_uid)
            projection=('inventory-item',item_uid)
        elif item_uids:
            load=lambda:inventory.snapshot(item_uids=item_uids)
            projection=('inventory-items',item_uids)
        else:
            load=(lambda:inventory.snapshot(equipped_only=True))if equipped_only else inventory.snapshot
            projection='inventory-equipped'if equipped_only else'inventory'
        return inventory_projection(self,inventory,load,projection=projection)

    def get_skills(self):

        with self.lock:

            self.skills=self.store.load_skills() if self.store else upgraded_slots(self.skills,self.character())

            return self.skills

    def save_skills(self,slots):

        slots=validate_slots(slots,equippable_skills(self.character()),self.character())

        with self.lock:self.skills=self.store.save_skills(slots,account_id=self.account_id if self.characters is not None else None) if self.store else slots

    def equip_skill(self,payload,*,prepare=None):

        if prepare is not None:
            # The room guard reads location through this account's lock.
            slots,ack=self.store.equip_skill(payload,account_id=self.account_id,prepare=prepare)
            with self.lock:self.skills=slots
            return ack

        with self.lock:

            if self.store:
                slots,ack=self.store.equip_skill(payload,account_id=self.account_id if self.characters is not None else None)
            else:
                character=self.character()
                slots,ack=equip_request(payload,upgraded_slots(self.skills,character),equippable_skills(character),character)
            self.skills=slots

            return ack

    def get_bindings(self):
        # Keyboard mappings belong to the authenticated account, including
        # its still-empty roster. Preserve the established 28/399 send timing.
        from els_server.storage.account_key_bindings import load,account_identity
        account_identity(self.account_id)
        path=getattr(self.root,'path',None) or (self.store.path if self.store else None)
        if path is not None and self.characters is not None:
            with self.root.lock:return load(path,self.account_id)
        with self.lock:return self.bindings

    def save_bindings(self,payload):
        from els_server.storage.account_key_bindings import save,account_identity
        account_identity(self.account_id)
        payload=validate_bindings(payload)
        path=getattr(self.root,'path',None) or (self.store.path if self.store else None)
        if path is not None and self.characters is not None:
            with self.root.lock:self.bindings=save(path,self.account_id,payload)
        else:
            with self.lock:self.bindings=self.store.save_bindings(payload) if self.store else payload

    def get_layout(self):

        with self.lock:return self.layout

    def save_layout(self,payload):

        values=decode_layout(payload)

        with self.lock:self.layout=self.store.save_layout(values) if self.store else values

    def get_location(self):

        with self.lock:return dict(self.location)

    def save_location(self,map_id,board,progress,xyz,*,position_writer=None):

        validate_location(map_id,board,progress,xyz)

        with self.lock:
            if self.store:
                if position_writer is not None and (map_id,board,progress)==(self.location['map'],self.location['board'],self.location['progress']):
                    position_writer.defer(self.store.path,self.uid,(map_id,board,progress,*xyz))
                    self.location={**self.location,'xyz':tuple(xyz)}
                    return
                if position_writer is None:
                    from els_server.performance import clock_stage
                    with clock_stage('town_location_buffer_barrier'):
                        self._flush_position()
                self.location=self.store.save(map_id,board,progress,xyz,position_writer=position_writer)
                writer=getattr(self.root,'_town_position_writer',None)
                if writer is not None and position_writer is None:writer.town.saved(self.uid,self.location)
            else:self.location={**self.location,'map':map_id,'board':board,'progress':progress,'xyz':xyz}

    def flush_position(self):
        with self.lock:self._flush_position()

    def _flush_position(self):
        writer=getattr(self.root,'_town_position_writer',None)
        if writer is None or self.store is None:return
        row=writer.flush(self.store.path,self.uid,consume=True)
        if row is not None:self.location=row

    def accept_terms(self):

        with self.root.lock:
            self.root.terms_accepted=True
            holder=getattr(self.root,'_account_terms',None)
            if holder is not None:holder[0]=True

    def has_terms(self):

        with self.root.lock:
            holder=getattr(self.root,'_account_terms',None)
            return self.root.terms_accepted or (holder is not None and holder[0])



def _room_bag_guard(session, event):
    if (event.performers not in ((), (0,)) or event.uid != 2**64-1
            or event.target_uid != 2**64-1 or event.payload_mode != 0):
        raise ValueError('Social room bag action envelope')
    from els_server.domain.social_lobby import room_authority

    validate, membership = room_authority(session)

    def guard(db):
        validate()
        membership(db)

    return guard


def _result_bag_guard(session, event):
    from els_server.domain.dungeon_equipment_loot_flow import current_lease
    from els_server.domain.dungeon_retry import result_ready

    if (event.performers not in ((), (0,)) or event.uid != event.target_uid
            or event.uid != 2**64 - 1 or event.payload_mode != 0):
        raise ValueError('Dungeon result bag action envelope')
    account, run, reward = session.account, session.dungeon_run, session.reward_run_id

    def guard(_db):
        if (not current_lease(session) or not result_ready(session) or session.dungeon_failed
                or session.account is not account or session.dungeon_run is not run
                or session.reward_run_id != reward):
            raise ValueError('Dungeon result changed during bag action')

    guard(None)
    return guard


class LocalSession:

    def __init__(self,account=None,enter_town=False,enter_dungeon=False,client_build='legacy',npc_slot_test=False,gate_test=False,population_test=False,clear_test=False,reward_probe=False,reward_test=False,item_test=False,drop_probe=False,drop_test=False,boss_gauge_test=False,shop_test=False,ice_test=False,port_probe_port=1,attribute_enchant_enabled=False,normal_equipment_moves_enabled=False,equipment_repair_enabled=False,activity2026_awards=None,*,channel_name=DEFAULT_CHANNEL_NAME):

        self.activity2026_awards=activity2026_awards
        if client_build not in ('legacy','dx11_260923'):raise ValueError('Unknown client schema')

        self.client_build=client_build
        self.channel_name=channel_name

        self.port_probe_port=port_probe_port

        self.account=account if account is not None else LocalAccount()

        self.role=None

        self.phase='new'

        self.completed=set()

        self.enter_town=enter_town

        self.active_map=None;self.pending_map=None

        self.enter_dungeon=enter_dungeon;self.dungeon_requested=False

        self.dungeon_id=30000;self.requested_dungeon_id=None;self.requested_dungeon_mode=None;self.dungeon_run=None

        self.dungeon_substage_synced=False

        self.dungeon_clock=DungeonClock()

        self.summon_next_key=16;self.summon_requests={}

        self.summon_keys=set();self.summon_deaths={}

        self.dungeon_end_payload=None

        if npc_slot_test and (client_build!='dx11_260923' or not enter_dungeon):raise ValueError('NPC slot experiment requires DX11 dungeon')

        self.npc_slot_test=npc_slot_test;self.defeated_npcs={};self.part_end_notified=False

        if gate_test and not npc_slot_test:raise ValueError('Gate test requires isolated NPC slot experiment')

        self.gate_test=gate_test

        if population_test and not gate_test:raise ValueError('Population test requires isolated gate profile')

        self.population_test=population_test

        if boss_gauge_test and not population_test:raise ValueError('Boss gauge test requires isolated original population')

        self.boss_gauge_test=boss_gauge_test

        if clear_test and not population_test:raise ValueError('Clear test requires isolated population profile')

        self.clear_test=clear_test;self.clear_notified=False;self.dungeon_failed=False

        if reward_probe and not clear_test:raise ValueError('Reward probe requires isolated clear profile')

        self.reward_probe=reward_probe

        if reward_test and (not clear_test or reward_probe):raise ValueError('Persistent reward test requires clear profile without diagnostic markers')

        self.reward_test=reward_test;self.reward_run_id=None;self.reward_receipt=None;self.clear_items_synced=False

        if reward_test:self.account.enable_rewards()

        if item_test and not reward_test:raise ValueError('Item test requires isolated persistent reward profile')

        self.item_test=item_test;self.inventory_town_sync_sent=False

        if type(attribute_enchant_enabled) is not bool or attribute_enchant_enabled and (not item_test or client_build!='dx11_260923'):raise ValueError('Attribute enchant requires verified DX11 inventory')

        self.attribute_enchant_enabled=attribute_enchant_enabled

        if type(normal_equipment_moves_enabled) is not bool or normal_equipment_moves_enabled and (not item_test or client_build!='dx11_260923'):raise ValueError('Equipment moves require verified DX11 inventory')

        self.normal_equipment_moves_enabled=normal_equipment_moves_enabled

        if type(equipment_repair_enabled) is not bool or equipment_repair_enabled and (not item_test or client_build!='dx11_260923'):raise ValueError('Repair requires verified DX11 inventory')

        self.equipment_repair_enabled=equipment_repair_enabled

        self.dungeon_return_pending=False
        self.housing_dungeon_origin=None
        self.guild_agit_dungeon_origin=None

        if item_test:self.account.enable_inventory()

        if shop_test and (not item_test or not enter_town or client_build!='dx11_260923'):

            raise ValueError('Shop test requires isolated DX11 saved inventory and Town')

        self.shop_test=shop_test;self.shop_available_pending=False

        self.shop_session_id=str(uuid.uuid4());self.ed_catalog_loaded=False

        self.npc_history_id=self.shop_session_id

        self.fixed_cube_preview_template=None

        self.fixed_cube_operations={}

        if ice_test and (not item_test or not enter_town or client_build!='dx11_260923'):raise ValueError('Ice test requires isolated DX11 Town inventory')

        self.ice_test=ice_test;self.ice_preview_ready=False

        if drop_probe and not item_test:raise ValueError('World drop probe requires isolated inventory profile')

        self.drop_probe=drop_probe;self.world_drop_sequence=910001;self.world_drop_issued=None;self.world_drops={}

        if drop_test and not drop_probe:raise ValueError('Persistent pickup test requires isolated ground-spawn profile')

        self.drop_test=drop_test;self.pickup_receipt=None

        self.gate_stage=0;self.gate_stage_loading=False

        self.expiration_checked=None
        self.luciel_dungeon_hp_source=None;self.luciel_dungeon_hp_max=None



    def saved_user_sync(self,*,clear_reward_only=False,resonance_snapshot=None,repair_circuits=None):
        # ERP sends an absolute Unit without acquisition updates. Its
        # original reader only needs the worn input groups.
        if self.item_test:
            snapshot=self.account.get_inventory_snapshot(
                equipped_only=resonance_snapshot is not None and not clear_reward_only,
                repair_circuits=repair_circuits)
        else:
            snapshot={'balances':self.account.get_reward_balances() if self.reward_test else None,'items':None}
        return self._saved_user_sync(snapshot,clear_reward_only=clear_reward_only,resonance_snapshot=resonance_snapshot)

    def _saved_user_sync(self,snapshot,*,clear_reward_only=False,resonance_snapshot=None,arriving=False):

        # Existing inventory is restored by the native login map (2A).

        # D9 is an acquisition delta: unchanged rows become NEW and, in a

        # dungeon, zero-count result entries. Never use it as a full bag sync.

        updates=[]

        if clear_reward_only and not self.clear_items_synced:

            # D9 -> 1AB0A20 -> 197DAD0 is a delta updater with result

            # counting enabled. Re-sending an unchanged stackable coupon

            # adds a zero-count coupon to Game+16D8 and the result UI.

            # Keep full items for unit/equipment serialization, but only

            # update the bag slots awarded by this run, at CURRENT counts.

            awarded={i['uid'] for i in (self.reward_receipt or {}).get('items',[])}

            updates=[i for i in snapshot['items'] or [] if i['uid'] in awarded]
        character=self.account.arrival_unit() if arriving else self.account.character()
        if resonance_snapshot is not None:
            if character is None:raise ValueError('ERP sync requires owned character')
            character=dict(character,resonance=resonance_snapshot)
        return dungeon_messages.return_user_sync(self.account.get_location(),self.account.get_skills(),snapshot['balances'],snapshot['items'],character,inventory_updates=updates)



    def _periodic_idle(self):
        box=getattr(self,'mailbox',None)
        return box is None or not box.messages and not box.moves

    def periodic_notifications(self):
        steps=self._local_periodic_steps()
        while True:
            try:next(steps)
            except StopIteration as done:
                from els_server.domain.online_rest_buffs import periodic as rest_periodic
                return rest_periodic(self,done.value)

    def _local_periodic_steps(self):

        from els_server.performance import clock_stage
        from els_server.domain.fishing_attempt import periodic as fishing_periodic
        from els_server.domain.pet_expedition_flow import periodic as expedition_periodic
        with clock_stage('periodic_fishing_and_pet'):
            fishing_notices=fishing_periodic(self)+expedition_periodic(self)
        quiet=not fishing_notices
        if quiet and self._periodic_idle():yield
        from els_server.domain.dungeon_flow import periodic

        from els_server.domain.quest_flow import observe

        from els_server.domain.mount_flow import periodic as mount_periodic

        from els_server.domain.title_flow import periodic as title_periodic

        with clock_stage('periodic_local_expiry'):
            messages=fishing_notices+self.expiration_notifications()
        quiet=quiet and not messages
        if quiet and self._periodic_idle():yield
        with clock_stage('periodic_local_state'):
            messages+=self._periodic_notifications()+periodic(self)+mount_periodic(self)+title_periodic(self)
        quiet=quiet and not messages
        if quiet and self._periodic_idle():yield
        with clock_stage('periodic_local_quests'):
            answer=messages+observe(self,messages)
        quiet=quiet and not answer
        if quiet and self._periodic_idle():yield
        from els_server.domain.resonance_flow import synchronize as resonance_sync
        answer=resonance_sync(self,answer)
        from els_server.domain.raid_life_observation import successful_native_revival
        successful_native_revival(self,answer)
        from els_server.domain.raid_reward_flow import synchronize as raid_reward_sync
        answer=raid_reward_sync(self,answer)
        from els_server.domain.feta_limit_flow import synchronize as feta_limit_sync
        answer=feta_limit_sync(self,answer)
        from els_server.domain.flask_flow import periodic as flask_periodic
        answer+=flask_periodic(self)
        quiet=quiet and not answer
        if quiet and self._periodic_idle():yield
        from els_server.domain.equipment_cartridge_flow import synchronize as cartridge_sync
        answer=cartridge_sync(self,answer)
        with clock_stage('periodic_local_activity'):
            answer=self.activity2026_awards.finalize(self,answer) if self.activity2026_awards is not None else answer
        quiet=quiet and not answer
        if quiet and self._periodic_idle():yield
        from els_server.domain.growth_guide_flow import synchronize as growth_guide_sync
        answer=growth_guide_sync(self,answer,periodic=True)
        quiet=quiet and not answer
        if quiet and self._periodic_idle():yield
        from els_server.domain.secret_dungeon_sweep import synchronize_counts
        answer=synchronize_counts(self,answer)
        from els_server.domain.ariel_attendance_preview import project as ariel_preview
        from els_server.domain.normal_fatigue_flow import synchronization as normal_fatigue_sync
        from els_server.domain.pending_part_end import finish as finish_part_end
        from els_server.domain.hot_time import synchronize as hot_time_sync
        from els_server.domain.modern_ice_flow import synchronize as ice_sale_sync
        return finish_part_end(self,ice_sale_sync(self,hot_time_sync(self,normal_fatigue_sync(self,ariel_preview(self,answer),upkeep=self.phase=='town_ready'))))



    def _capture_luciel_dungeon_hp(self,payload,spans):
        self.luciel_dungeon_hp_source=None;self.luciel_dungeon_hp_max=None
        character=self.account.character()
        if character is None:
            if self.account.characters is None:return
            raise ValueError('Missing owned character HP snapshot')
        if character['unit_type']!=10:return
        import struct
        if set(spans)!=set(('0x198','0x1b4','0x1d1','0x5ec')):raise ValueError('LuCiel admitted member spans')
        self.luciel_dungeon_hp_source=(self.account.uid,payload,dict(spans))
        self.luciel_dungeon_hp_max=struct.unpack_from('>f',payload,spans['0x198'][0])[0]

    def expiration_notifications(self):

        if not (self.item_test and self.client_build=='dx11_260923' and self.role=='game' and self.phase in ('town_ready','guild_agit_ready','dungeon_active','housing_ready')):return []

        import time

        now=int(time.time());key=(self.account.uid,now)

        if key==self.expiration_checked:return []

        import logging,sqlite3
        deferred=False
        def cleanup(remove,**options):
            nonlocal deferred
            try:return remove(self.account.store.path,self.account.uid,timeout=0,**options)
            except sqlite3.OperationalError as error:
                code=getattr(error,'sqlite_errorcode',None)
                if type(code) is not int or code & 255 not in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED):raise
                # Each remover has rolled back/closed before this boundary.
                # Preserve prior committed notices and retry on the existing
                # next observation; use/trade guards still enforce deadlines.
                deferred=True
                logging.getLogger(__name__).debug('Automatic expiry cleanup deferred by SQLite lock: %s',remove.__module__)
                return None

        from els_server.storage.item_expiration import remove_due

        prepared_hp=[]
        def prepare_luciel_slots(items,remaining):

            # load_items already validates every admitted owned instance.

            # All current worn slots need removal, including both costume sides.

            worn=[i for i in items if i['group']==9]

            if not worn:return None

            character=self.account.character()

            if character['uid']!=self.account.uid:raise ValueError('Expiration actor mismatch')

            if character['unit_type']!=10:return None

            from els_server.domain.fashion_state import move_ack
            answer=[Event(0x201,kind=0x105,payload=move_ack([((i['group'],i['slot']),None) for i in worn]))]
            source=self.luciel_dungeon_hp_source
            if self.phase=='dungeon_active' and not self.dungeon_return_pending and source is not None and source[0]==self.account.uid:
                from els_server.domain.character_stats import combat_values
                maximum=combat_values(character,remaining)[0]
                if maximum!=self.luciel_dungeon_hp_max:
                    from els_server.protocol.dungeon_messages import luciel_hp_notification
                    from els_server.protocol.luciel_messages import preference
                    answer.append(luciel_hp_notification(source,maximum,preference(character)))
                    prepared_hp.append(maximum)
            return answer

        from els_server.performance import clock_stage
        from els_server.storage.read_scope import snapshot_connection
        from els_server.storage import bank_state,boosting_2026_limited_pet,pet_support_periods,custom_periods,housing_pets
        from els_server.storage.item_expiration import due_ids
        from els_server.domain.attendance_2026_award_flow import retryable_sqlite_lock
        owner=self.account.uid
        path=self.account.store.path
        sweeps=(
            (lambda db:due_ids(db,owner,now),remove_due,dict(now=now,prepare_remaining_refresh=prepare_luciel_slots)),
            (lambda db:bank_state._expiry_due(db,owner,now=int(time.time())),bank_state.remove_due,{}),
            (lambda db:boosting_2026_limited_pet.due_clock(db,owner,now) is not None,boosting_2026_limited_pet.periodic,dict(at=now)),
            (lambda db:pet_support_periods.has_due(db,owner,pet_support_periods.epoch(now)),pet_support_periods.expire,dict(now=now)),
            (lambda db:custom_periods._expired_selections(db,owner,now),custom_periods.expire,dict(now=now)),
            (lambda db:housing_pets.due(db,owner,now),housing_pets.periodic,dict(now=now)),
        )
        try:
            with clock_stage('expiry_shared_preview'),snapshot_connection(path) as db:
                db.execute('BEGIN')
                first=next((i for i,(due,_,_) in enumerate(sweeps) if due(db)),len(sweeps))
        except sqlite3.OperationalError as error:
            if not retryable_sqlite_lock(error):raise
            first=0 # Individual remover guards retain their original deferred notices.

        # A writer can change the next sweep's inputs. Recheck every provider
        # after the first due result in the original order and transaction.
        result=[]
        if first<len(sweeps):
            with clock_stage('expiry_ordered_removers'):
                for _,remove,options in sweeps[first:]:
                    events=cleanup(remove,**options)
                    if events is not None:
                        result+=events
                        if remove is remove_due and prepared_hp:self.luciel_dungeon_hp_max=prepared_hp[-1]

        if not deferred:self.expiration_checked=key

        from els_server.domain.elixir_flow import periodic as world_elixir_periodic
        from els_server.domain.silver_mirror_flow import periodic as mirror_periodic
        from els_server.domain.assembly_flow import periodic as assembly_periodic
        from els_server.domain.random_mission_flow import periodic as mission_periodic
        from els_server.domain.environment_buff_flow import periodic as environment_periodic
        from els_server.domain.elixir_flow import remember
        with clock_stage('expiry_live_effects'):
            with clock_stage('expiry_silver_mirror'):
                result+=mirror_periodic(self)
            with clock_stage('expiry_world_elixirs'):
                result+=world_elixir_periodic(self)
            with clock_stage('expiry_assembly'):
                result+=assembly_periodic(self)
            with clock_stage('expiry_random_mission'):
                result+=mission_periodic(self)
            with clock_stage('expiry_environment'):
                return remember(self,environment_periodic(self,result))



    def _periodic_notifications(self):

        from els_server.domain.black_market_flow import periodic as market_periodic
        market_notices=market_periodic(self)
        from els_server.domain.mailbox_extras import periodic as mail_periodic

        from els_server.domain.luciel_state import periodic as luciel_periodic

        from els_server.domain.server_announcements import periodic as announcement_periodic, dungeon_closing
        from els_server.domain.guild_periodic import periodic as guild_periodic
        mail_notices=market_notices+mail_periodic(self)+luciel_periodic(self)+announcement_periodic(self)+guild_periodic(self)+dungeon_closing(self)
        if getattr(self, '_legacy_gear_grants', None) is not None:
            from els_server.storage.boosting_2026_gear_scroll_policy import periodic as legacy_gear_periodic
            mail_notices.extend(legacy_gear_periodic(self))

        if self.shop_test and self.role=='game' and self.phase=='town_ready' and self.shop_available_pending:

            from els_server.protocol.shop_messages import availability_notice

            self.shop_available_pending=False

            return mail_notices+[availability_notice()]

        # DX11 C25B90 kind9C consumes four bytes, dispatching float timer

        # to Game v350=1045200, which credits 450 updates to Game+a88.

        # Map30000 has no supported timed-dungeon policy: timer is float0.

        # 1AA5B80 stops physical-key conversion

        # when this credit reaches zero. Only an active loaded substage

        # receives the local keepalive; no character/save state is changed.

        from els_server.domain.dungeon_time_sync import context,notification
        if not getattr(self,'_realtime_clock',False)and context(self)is not None:
            return mail_notices+[notification()]

        return mail_notices



    def pickup_world_drop(self,event):

        from els_server.domain.drop_pickup import ground_pickup_request,GROUND_ED,GROUND_FOOD
        from els_server.anti_cheat import dungeon_signal

        from els_server.domain.dungeon_drops import ground_pickup_notice,pickup_inventory_notice

        from els_server.storage.inventory_state import InventoryFull

        self.pickup_receipt=None

        if event.performers!=(0,) or event.uid!=0xffffffffffffffff or event.target_uid!=0xffffffffffffffff or event.payload_mode!=0:return []

        try:request=ground_pickup_request(event.payload)

        except ValueError:
            dungeon_signal(self,'malformed_dungeon_pickup')
            return []

        drop=self.world_drops.get(request['drop_id'])

        if drop is None or drop['run_id']!=self.reward_run_id:return []

        if drop['owner']!=self.account.uid or drop['template']!=request['template']:
            dungeon_signal(self,'mismatched_dungeon_pickup',drop_id=drop['drop_id'])
            return []

        if drop['stage']!=self.gate_stage and not drop.get('pickup_committed'):return []

        from els_server.domain import henir_chaos_flow

        # Experimental local distance checks, not a claim about retail radii.

        from els_server.performance import clock_stage
        with clock_stage('pickup_distance_authority'):
            drop_xyz = request['drop_xyz']
            if (math.dist(request['player_xyz'],drop_xyz)>250
                    or (math.dist(drop_xyz,drop['xyz'])>250
                        and not (drop.get('source') == henir_chaos_flow.POLICY
                                 and henir_chaos_flow.on_reward_floor(drop,drop_xyz)))):

                # Original 1032A90 permits pet pickup across the loaded stage.

                # 1AB5CE0 represents it with a destination within +/-10 on each

                # axis of the player, rather than the issued ground position.

                from els_server.storage.pet_support import remote_pickup_enabled

                if (any(abs(a-b)>10.125 for a,b in zip(request['player_xyz'],request['drop_xyz']))

                        or not remote_pickup_enabled(self.account.store.path,self.account.uid)):return []

        from els_server.domain.raid_mark_drops import POLICY as RAID_MARK_POLICY, claim as raid_mark_claim
        if drop.get('source')==RAID_MARK_POLICY:return raid_mark_claim(self,drop)
        if drop.get('source')==henir_chaos_flow.POLICY:return henir_chaos_flow.pickup(self,drop)
        from els_server.domain.native_script_loot import POLICY as SCRIPT_LOOT_POLICY,claim as script_claim
        if drop.get('source')==SCRIPT_LOOT_POLICY:return script_claim(self,request,drop)
        from els_server.domain.ordinary_misc_loot import POLICY as MISC_POLICY,claim as misc_claim
        if drop.get('source')==MISC_POLICY:return misc_claim(self,request,drop)
        from els_server.domain.fishing_bait_loot import claim as bait_claim
        bait_reply=bait_claim(self,request,drop)
        if bait_reply is not None:return bait_reply
        from els_server.domain.hunter_chest_flow import claim as hunter_claim
        hunter_reply=hunter_claim(self,request,drop)
        if hunter_reply is not None:return hunter_reply

        from els_server.domain.dungeon_equipment_loot_rules import TEMPLATES as EQUIPMENT_LOOT_TEMPLATES

        from els_server.domain.dungeon_source_loot import POLICY as SOURCE_LOOT_POLICY

        if request['template'] in EQUIPMENT_LOOT_TEMPLATES or drop.get('source')==SOURCE_LOOT_POLICY:

            from els_server.domain.dungeon_equipment_loot_flow import claim

            return claim(self,request,drop)

        receipt_id=str(uuid.uuid5(uuid.UUID(self.reward_run_id),f"pickup:{self.account.uid}:{drop['stage']}:{drop['drop_id']}"))

        proof=b'local-world-pickup-v1'+uuid.UUID(self.reward_run_id).bytes+struct.pack('>Qiiii',self.account.uid,drop['stage'],drop['npc_key'],drop['drop_id'],drop['template'])+bytes.fromhex(drop['death_proof_sha256'])+bytes.fromhex(drop['payload_hex'])

        # The server fixes quantity; dynamic request suffixes are not grant keys.

        try:

            immediate=drop['template'] in GROUND_ED|GROUND_FOOD
            committed_pickup=drop.get('pickup_committed') is True

            if drop['template'] in GROUND_ED:

                def encode_coin(balances,economy):

                    from els_server.protocol.local_messages import client_economy_fields

                    client_economy_fields(balances)

                    return ground_pickup_notice(drop['drop_id'],self.account.uid,template=drop['template'],ed=drop['ed'],bonus_ed=economy['bonus_ed']).payload

                dungeon=self.dungeon_run.identity if self.dungeon_run is not None else 30000
                writer=getattr(self,'coin_writer',None)
                with clock_stage('pickup_coin_grant'):
                    if writer is None or committed_pickup:
                        receipt=self.account.reward_store.grant(receipt_id,proof,drop['ed'],0,response_builder=encode_coin,title_economy='ground_ed',title_dungeon=dungeon,committed_pickup=committed_pickup)
                    else:
                        receipt=writer.claim(self.account.reward_store,receipt_id,proof,drop_id=drop['drop_id'],template=drop['template'],ed=drop['ed'],dungeon=dungeon)

            elif immediate:

                # Persist coins atomically with the receipt; food creates only

                # a consumption receipt, never a synthetic inventory item.

                notice=ground_pickup_notice(drop['drop_id'],self.account.uid,template=drop['template'],ed=drop['ed'])

                receipt=self.account.reward_store.grant(receipt_id,proof,drop['ed'],0,response_builder=lambda balances:notice.payload,committed_pickup=committed_pickup)

            else:

                from els_server.domain.reward_rules import item_plan
                plan=item_plan(drop['template'],drop['quantity'])
                notice=ground_pickup_notice(drop['drop_id'],self.account.uid,template=drop['template'])
                receipt=self.account.reward_store.grant(receipt_id,proof,0,0,item_plan=[plan],inventory_response_builder=lambda balances,items:pickup_inventory_notice(items).payload,committed_pickup=committed_pickup)

        except InventoryFull:return [Event(0x201,kind=0xd1,payload=i32(265))]

        drop['pickup_committed']=True

        self.pickup_receipt={'run_id':receipt_id,'dungeon_run_id':self.reward_run_id,'drop_id':drop['drop_id'],**receipt}

        reply=[Event(0x201,kind=0xd1,payload=i32(0))]

        if immediate:

            # D2 is additive for coins and activates food effects. Replaying it

            # would duplicate local ED/healing despite an idempotent DB grant.

            if not receipt['replayed']:reply.append(Event(0x201,kind=0xd2,payload=receipt['response']))

            return reply

        if receipt['replayed']:

            # Absolute slot counts from older receipts can lag other pickups.

            awarded=tuple(sorted({i['uid'] for i in receipt.get('items',[])}))

            current=self.account.get_inventory_snapshot(item_uids=awarded)['items'] if awarded else []
            reply.append(pickup_inventory_notice(current))

        else:

            reply.extend([notice,Event(0x201,kind=0xd3,payload=receipt['response'])])

        return reply



    def handle(self,event,request_sequence=None,*,catalog_only=False,expiry_notices=None,pickup_continues=None):
        from els_server.domain.dungeon_requests import accepts,process
        if accepts(self,event):return process(self,event,request_sequence,pickup_continues=pickup_continues)
        from els_server.domain.field_travel import local_handle as field_travel_handle
        field_reply=field_travel_handle(self,event,request_sequence)
        if field_reply is not None:
            from els_server.domain.mount_flow import observe as observe_mount
            return field_reply+observe_mount(self)

        # Group ticket admission invokes this synthetic 382 while its SQLite
        # writer is open. Expiration's separate writer runs on the normal
        # periodic path; running it here deadlocks behind that same writer.
        from els_server.domain.session_auxiliary import maintenance_request
        position_only=event.kind==0x22b and maintenance_request(self,event)
        # Position changes consume no item or entitlement. The existing
        # one-second upkeep owns expiry removal and its dependent notices;
        # use/trade/equipment writers still check each instance's deadline.
        from els_server.performance import clock_stage
        from contextlib import nullcontext
        identification=event.event_id==0x202 and event.kind==0x438
        arriving=event.event_id==0x202 and event.kind==0x227
        trace=event.kind in (0x64c,0x3be,0x3a4,0x213,0x460,0xdcb) and self.phase=='dungeon_active'
        with clock_stage('town_entry_expiry' if arriving else 'identification_before_expiry' if identification else 'generic_dungeon_expiry') if trace or identification or arriving else nullcontext():
            if expiry_notices is not None:
                notices=self.expiration_notifications(prepared=expiry_notices)
            else:
                notices=[] if position_only or catalog_only or(getattr(self,'_native_group_ticket_prepare',False) and event.kind==0x382)else self.expiration_notifications()

        from els_server.domain.quest_flow import observe

        # Live status/capability reports do not supply quest evidence. Keep
        # quest observations on actual gameplay and the independent tick.
        with clock_stage('town_entry_quest_before' if arriving else 'identification_before_quests' if identification else 'generic_dungeon_quest_before') if trace or identification or arriving else nullcontext():
            before=([] if not notices and event.kind!=0xd0 and maintenance_request(self,event)
                    else observe(self,notices))

        village1012_origin=None
        if self.active_map==1012 and event.event_id==0x202 and event.kind in (0x37f,0x382):
            from els_server.domain.town_travel_flow import capture_village1012_origin
            village1012_origin=capture_village1012_origin(self,event)
        from els_server.domain.environment_buff_flow import requested,bind,synchronize as environment_sync
        requested(self,event)
        previous_run=self.dungeon_run
        from els_server.domain.pending_part_end import remember as remember_part_end
        remember_part_end(self,event,request_sequence)
        with clock_stage('town_entry_dispatch' if arriving else 'generic_dungeon_dispatch') if trace or arriving else nullcontext():
            reply=self._handle(event,request_sequence)
        deferred_identification=False
        if (identification and self.phase=='town_ready' and not self.dungeon_return_pending
                and self.active_map==self.pending_map and {0x28,0x225,0x227}<=self.completed
                and len(reply)==1 and reply[0].event_id==0x201 and reply[0].kind==0x439
                and reply[0].payload[:4]==bytes(4)):
            from els_server.application import FriendsSession
            deferred_identification=(type(self)is FriendsSession and self.application.playing.get(self.identity['id']) is self
                                     and getattr(self.application,'periodic_notify',None) is not None)
        if notices and self.phase=='guild_agit_ready':
            from els_server.domain.guild_appearance import observe as appearance_observe
            appearance_observe(self)
        bind(self,previous_run)
        from els_server.domain.fishing_attempt import invalidate as invalidate_fishing
        invalidate_fishing(self)
        if self.phase!='town_ready' or self.active_map!=20013:
            from els_server.domain.tenebros_storage_flow import abandon as abandon_shadow
            abandon_shadow(self)
        if village1012_origin is not None:
            from els_server.domain.town_travel_flow import finish_village1012_origin
            finish_village1012_origin(self,village1012_origin)

        from els_server.domain.session_auxiliary import maintenance_reply
        if not notices and not before and maintenance_reply(self,event,reply):
            # Native handler/transaction has finished. Expiry and quest
            # observations above remain; independent periodic upkeep performs
            # the unrelated activity, buff and UI projections.
            return reply

        if self.account.characters is not None and any(e.kind==0x2a for e in reply):
            if self.client_build=='dx11_260923':
                from els_server.domain.guidebook_flow import initialization as guidebook_initialization
                from els_server.domain.adventure_checklist_flow import initialization as checklist_initialization
                ready=next((i for i,e in enumerate(reply) if e.kind==0x29),len(reply))
                reply.insert(ready,guidebook_initialization(self))
                reply.extend(checklist_initialization(self))
            from els_server.domain.online_rest_buffs import reset as reset_rest
            reset_rest(self)
            from els_server.domain.elixir_flow import cold as world_elixir_cold
            reply.extend(world_elixir_cold(self))
            from els_server.domain.guild_membership_flow import cold as guild_membership_cold
            reply.extend(guild_membership_cold(self))
            from els_server.domain.avatar_set_flow import initialization as avatar_set_initialization
            reply.extend(avatar_set_initialization(self,reply))

            from els_server.domain.dungeon_rotation import initialization as mirror_initialization

            reply.extend(mirror_initialization(self))

            from els_server.domain.title_flow import enabled as titles_enabled,restore as restore_titles

            if titles_enabled(self):
                # The original selection handler uses 2C for the title book.
                # Restore the owned rows and shortcut settings before 29
                # completes character selection. C23 is the in-world refresh.
                book,equipped,*preferences=restore_titles(self)
                index=next(i for i,e in enumerate(reply) if e.kind==0x2c)
                reply[index:index+1]=[Event(book.event_id,kind=0x2c,payload=book.payload),*preferences]
                reply.append(equipped)

        elif self.account.characters is not None and any(e.kind in (0xd9,0x29f,0xf5) for e in reply):

            from els_server.domain.title_flow import enabled as titles_enabled

            if titles_enabled(self):

                from els_server.storage.titles import state as title_state

                from els_server.protocol.title_messages import equipment as title_equipment

                active=title_state(self.account.store.path,self.account.uid,equipment_only=True)['title']

                if active:reply.append(title_equipment(active))

        from els_server.domain.anvil_flow import synchronize as anvil_sync
        reply=anvil_sync(self,reply)
        from els_server.domain.housing_access_flow import synchronize as housing_access_cold
        reply=housing_access_cold(self,reply)
        from els_server.domain.pet_progression_flow import observe as observe_pet_progression

        from els_server.domain.mount_flow import observe as observe_mount

        from els_server.domain.artifact_flow import observe as observe_artifact

        from els_server.domain.luciel_state import restore as restore_luciel
        with clock_stage('town_entry_observers' if arriving else 'identification_after_observers' if identification else 'generic_dungeon_observers') if trace or identification or arriving else nullcontext():
            answer=notices+before+reply+observe(self,reply)+observe_pet_progression(self,reply)+observe_mount(self)+observe_artifact(self,reply)+restore_luciel(self,event,reply)
        from els_server.domain.resonance_flow import synchronize as resonance_sync
        answer=resonance_sync(self,answer)
        from els_server.domain.raid_life_observation import successful_native_revival
        successful_native_revival(self,answer)
        from els_server.domain.raid_reward_flow import synchronize as raid_reward_sync
        answer=raid_reward_sync(self,answer)
        from els_server.domain.feta_limit_flow import synchronize as feta_limit_sync
        answer=feta_limit_sync(self,answer)
        if self.activity2026_awards is not None:
            with clock_stage('town_entry_activity' if arriving else 'generic_dungeon_activity') if trace or arriving else nullcontext():
                answer=self.activity2026_awards.finalize(self,answer)
        from els_server.domain.growth_guide_flow import synchronize as growth_guide_sync
        with clock_stage('town_entry_growth_guide') if arriving else nullcontext():
            answer=growth_guide_sync(self,answer)
        from els_server.domain.ariel_attendance_preview import project as ariel_preview
        answer=ariel_preview(self,answer)
        from els_server.domain.ariel_attendance_flow import synchronization as ariel_state_sync
        from els_server.domain.normal_fatigue_flow import synchronization as normal_fatigue_sync
        from els_server.domain.black_market_flow import synchronize as market_sync
        from els_server.domain.quick_start_flow import synchronize as quick_start_sync
        from els_server.domain.elixir_flow import remember
        from els_server.domain.pending_part_end import finish as finish_part_end
        from els_server.domain.hot_time import synchronize as hot_time_sync
        with clock_stage('town_entry_after_ui' if arriving else 'identification_after_ui' if identification else 'generic_dungeon_buff_sync') if trace or identification or arriving else nullcontext():
            answer=ariel_state_sync(self,answer)
            # 439 identifies unworn items and may spend ED. Independent
            # guild stays, fatigue renewal and market notices already run on
            # the selected actor's town poll. Keep reply-driven fatigue sync.
            if deferred_identification:
                answer=normal_fatigue_sync(self,answer,periodic_if_unchanged=True)
            else:
                answer=market_sync(self,normal_fatigue_sync(self,answer))
            answer=hot_time_sync(self,remember(self,environment_sync(self,quick_start_sync(self,answer))))
        from els_server.domain.modern_ice_flow import synchronize as ice_sale_sync
        return finish_part_end(self,ice_sale_sync(self,answer))



    def responses(self,kind,*,account_grade=0):

        from els_server.storage.character_slots import snapshot as slot_snapshot
        from els_server.domain.live_operations import channel_name
        slot_capacity=(slot_snapshot(self.account.characters.path,self.account.account_id)
            if kind==0x1e and self.account.characters is not None else 16)
        return responses(kind,self.client_build,account_id=self.account.account_id,

                         account_name=self.account.account_name,

                         character=self.account.character(),channel_name=channel_name(self.channel_name),slot_capacity=slot_capacity,
                         account_grade=account_grade)



    def _adopt_dungeon_start(self,identity,run,run_id,challenge,hp_context,*,participants=None,epoch=None,hot_profile=None):
        from els_server.domain.housing_dungeon import start_origin
        start_origin(self)
        self.active_challenge=challenge;self.challenge_clear_effect=None

        from els_server.domain.challenge_flow import store as challenge_store

        self.challenge_deadline=challenge_store(self).current()['deadline'] if challenge is not None else None

        self.phase='dungeon_loading';self.dungeon_requested=False

        self.dungeon_id=identity;self.dungeon_run=run;self.requested_dungeon_id=None;self.requested_dungeon_mode=None
        # These observations belong to the adopted run. Durable replay
        # receipts stay in SQL; old epochs cannot deduplicate a new run.
        self._quest_seen_events=set();self._quest_run_levels={}

        self.previous_dungeon_part=None

        self.dungeon_clock=DungeonClock()

        self.summon_next_key=16;self.summon_requests={}

        self.summon_keys=set();self.summon_deaths={}

        self.dungeon_substage_synced=False;self.dungeon_end_payload=None

        self.defeated_npcs={};self.part_end_notified=False

        self.gate_stage=run.stage if run is not None else 0;self.gate_stage_loading=False

        self.clear_notified=False

        self.dungeon_failed=False

        self.dungeon_participants=participants if participants is not None else frozenset((self.account.uid,))

        self.reward_run_id=run_id if self.reward_test else None;self.reward_receipt=None;self.clear_items_synced=False

        from els_server.domain.dungeon_result_rules import admission_power
        self.dungeon_result_power=admission_power(self)

        from els_server.domain.pve_economy_flow import bind_story
        bind_story(self)
        from els_server.domain.normal_fatigue_flow import bind as bind_normal_fatigue
        bind_normal_fatigue(self,epoch=epoch,hot_profile=hot_profile)

        self._c1_hp_context=hp_context

        if hp_context is not None:hp_context.activate(run)

        self.world_drops={};self.world_drop_issued=None;self.world_drop_sequence=910001

        self.pickup_receipt=None

    def _receive_temporary_inventory(self, event, *, guard=None, replay_only=False):
        from els_server.protocol.temporary_inventory_messages import receive_ack
        from els_server.storage.temporary_inventory import receive_request

        account = self.account
        scope = (account.uid, account.store, self.shop_session_id, self.phase,
                 self.active_map, self.reward_run_id)
        last_scope, previous = getattr(self, '_temporary_receive_receipt', (None, None))
        if scope != last_scope:
            previous = None
        if replay_only and previous is None:
            return receive_ack(result=21), False
        answer, receipt = receive_request(account.store.path, account.uid, account.account_id, event.payload,
                                          guard=guard, previous=previous, replay_only=replay_only)
        if receipt is not None:
            self._temporary_receive_receipt = scope, receipt
        return answer, receipt is not None

    def _handle(self,event,request_sequence=None):
        if event.event_id==0x202 and event.kind==0x927:
            from els_server.domain.housing_dungeon import handle
            return handle(self,event,request_sequence)
        if self.item_test and self.client_build=='dx11_260923' and event.kind==0x563 and event.event_id==0x202:
            # The wardrobe ticket catalog is immutable. Dispatch its sole
            # consumer directly, before unrelated item and scene handlers.
            from els_server.protocol.wardrobe_messages import ticket_information
            if (self.role!='game' or self.phase not in ('player_initialized','skill_ui_ready','initialization_confirmed','map_loading','square_accepted','town_ready','guild_agit_ready','housing_ready') or event.performers!=(0,)
                    or event.uid!=0xffffffffffffffff or event.target_uid!=0xffffffffffffffff or event.payload_mode!=0):return []
            if self.phase=='guild_agit_ready':
                from els_server.domain.session_auxiliary import guild_wardrobe_actor
                if not guild_wardrobe_actor(self):return []
            if self.phase=='housing_ready' and not room_ready(self):return []
            try:return [ticket_information(event.payload)]
            except ValueError:return []
        if event.event_id==0x202 and event.kind==0x651:
            from els_server.domain.dungeon_retry import solo
            return solo(self,event)
        if event.kind in (0x18f,0x67,0x91,0xb3,0x192,0x225,0x97b) or (
                event.kind in (0x2ce,0xad) and getattr(self,'_npc_training_return',None) is not None):
            from els_server.domain.npc_training_flow import handle as training_handle
            training_reply=training_handle(self,event,request_sequence)
            if training_reply is not None:return training_reply
        # This native notification has one consumer. Keep its original
        # scene gate/parser/save, ahead of unrelated optional item handlers.
        if self.enter_town and self.phase=='town_ready'and event.event_id==0x202 and event.kind==0x22b:
            try:
                board,progress,xyz=movement_location(event.payload,self.client_build)
                self.account.save_location(self.active_map,board,progress,xyz,position_writer=getattr(self,'position_writer',None))
            except ValueError as e:raise SessionOrderError(str(e))from e
            return []
        from els_server.domain.growth_guide_flow import handle as growth_guide_handle
        growth_guide_reply=growth_guide_handle(self,event,request_sequence)
        if growth_guide_reply is not None:return growth_guide_reply
        from els_server.domain.guidebook_flow import handle as guidebook_handle
        guidebook_reply=guidebook_handle(self,event)
        if guidebook_reply is not None:return guidebook_reply
        from els_server.domain.bag_expansion_flow import handle as bag_expansion_handle
        bag_expansion_reply=bag_expansion_handle(self,event,request_sequence)
        if bag_expansion_reply is not None:return bag_expansion_reply
        native_house_exit = False
        if (event.event_id == 0x202 and event.kind == 0x225 and self.phase == 'housing_ready'
                and self.client_build == 'dx11_260923'):
            from els_server.domain.housing_social import context
            _, room = context(self)
            if room is not None and event.payload == i32(room['source_town']) + b'\x01':
                # The native House exit uses an explicit default position for
                # the saved town. Reuse the guarded same-town departure.
                from dataclasses import replace
                event = replace(event, payload=event.payload[:4] + b'\x00')
                native_house_exit = True
        from els_server.domain.session_dispatch import priority_handlers
        priority_reply=priority_handlers(self,event,request_sequence)
        if priority_reply is not None:return priority_reply

        kind=event.kind
        from els_server.domain.pvp_specialization_flow import handle as pvp_specialization_handle
        pvp_specialization_reply=pvp_specialization_handle(self,event,request_sequence)
        if pvp_specialization_reply is not None:return pvp_specialization_reply
        from els_server.domain.equipment_tuning import handle as tuning_handle
        tuning_reply=tuning_handle(self,event,request_sequence)
        if tuning_reply is not None:return tuning_reply
        from els_server.domain.session_dispatch import feature_handlers
        feature_reply=feature_handlers(self,event,request_sequence)
        if feature_reply is not None:return feature_reply

        if self.dungeon_run is not None:

            from els_server.domain.dungeon_flow import handle

            answer=handle(self,event,request_sequence)

            if answer is not None:return answer

        from els_server.domain.dungeon_native_actions import spawn as native_spawn
        native_reply=native_spawn(self,event,request_sequence)
        if native_reply is not None:return native_reply

        # The native character screen also requests its channel list before

        # creating a role. Both phases are still the authenticated roster UI.

        if (self.account.characters is not None and self.role=='game' and self.phase in ('characters_ready','channels_ready')

                and event.event_id==0x202 and kind in (0x48b,0x489)):

            from els_server.protocol.character_messages import name_request,create_request,name_ack,create_ack,creation_error,NAME_TAKEN

            from els_server.storage.characters import DEFAULT_CHARACTER

            if event.performers!=(0,) or event.uid!=0xffffffffffffffff or event.target_uid!=0xffffffffffffffff or event.payload_mode!=0:

                return [name_ack('',1) if kind==0x48b else create_ack(dict(DEFAULT_CHARACTER,account_id=self.account.account_id),1)]

            if kind==0x48b:

                try:

                    name=name_request(event.payload)

                    return [name_ack(name,0 if self.account.characters.name_available(name) else NAME_TAKEN)]

                except (ValueError,UnicodeError) as error:return [name_ack('',creation_error(error))]

            try:

                req=create_request(event.payload)

                if type(request_sequence) is not int or not 1<=request_sequence<2**32:raise ValueError('Creation sequence')

                from els_server.domain.quick_start import selected as quick_start_selected
                quick_start=quick_start_selected(req['options'])
                c=self.account.characters.create(req['name'],req['unit_type'],self.shop_session_id+':'+str(request_sequence),quick_start=quick_start)

                created_account=self.account.for_character(c['uid'])

                return [create_ack(c,items=created_account.get_inventory_snapshot()['items'],location=created_account.get_location(),skip_tutorial=quick_start)]

            except (ValueError,UnicodeError) as error:return [create_ack(dict(DEFAULT_CHARACTER,account_id=self.account.account_id),creation_error(error))]

        if event.event_id==0 and kind==0:return []

        if event.event_id==0x402 and kind==0xd40 and self.phase=='new':return []

        if kind==0x274 and event.event_id==0x402:

            if self.role not in [None,'frontend']:raise SessionOrderError('Authentication request on game connection')

            answer=self.responses(kind);self.role='frontend';self.phase='authenticated';self.completed.add(kind);return answer

        if self.role=='frontend':

            if kind in [0xd33,0x41] and event.event_id==0x402:

                self.completed.add(kind);return self.responses(kind)

            return []

        if self.drop_test and self.role=='game' and self.phase=='dungeon_active' and self.dungeon_substage_synced and event.event_id==0x202 and kind==0xd0:

            return self.pickup_world_drop(event)

        restore_clear_economy=False

        if (self.clear_test and self.clear_notified and self.role=='game' and self.phase=='dungeon_active'

                and event.event_id==0x202 and kind==0x225):

            # Native C1 result continuation191521 returned directly through

            # the original town entry request, without training's reason72/67.

            # Accept only this character's saved town; no rewards are inferred.

            if event.payload!=i32(self.account.get_location()['map'])+b'\0':return []

            self.phase='map_loading';self.pending_map=None

            restore_clear_economy=self.reward_test

        from els_server.domain.dungeon_settlement_commands import legacy_dungeon_event
        dungeon_reply=legacy_dungeon_event(self,event)
        if dungeon_reply is not None:return dungeon_reply

        if self.enter_town and kind==0x397 and event.event_id==0x202 and self.role=='game':
            if self.phase not in ('game_authenticated','port_ready','session_ready','terms_ready','characters_ready','channels_ready','player_initialized','skill_ui_ready','initialization_confirmed','map_loading','square_accepted','town_ready','dungeon_loading','dungeon_active'):
                return [Event(0x201,kind=0x398,payload=i32(1836))]

            try:self.account.save_bindings(event.payload)

            except ValueError:return [Event(0x201,kind=0x398,payload=i32(1836))]

            return [Event(0x201,kind=0x398,payload=i32(0))]

        # Skill slots and HUD layout remain editable inside a dungeon.
        # Keep their original replies so native request waits can finish.
        if (kind in (0x122,0x6eb) and self.enter_town and self.role=='game' and event.event_id==0x202
                and (self.phase in ('player_initialized','skill_ui_ready','initialization_confirmed',
                    'map_loading','square_accepted','town_ready','dungeon_active')
                     or kind==0x122 and self.phase=='guild_agit_ready')):
            if kind==0x122:

                try:
                    from els_server.domain.equipment_chip_flow import current_lease
                    if self.role!='game' or not current_lease(self):
                        raise ValueError('Obsolete skill layout session')
                    if getattr(self,'application',None) is not None and (self.account.characters is None or self.account.store is None or self.account.store.uid!=self.account.uid):
                        raise ValueError('Skill layout character/store binding')
                    if self.phase=='guild_agit_ready':
                        from els_server.domain.social_lobby import room_authority
                        validate,guard=room_authority(self)

                        def prepare(db):
                            validate()
                            guard(db)

                        ack=self.account.equip_skill(event.payload,prepare=prepare)
                    else:
                        ack=self.account.equip_skill(event.payload)

                except ValueError:ack=i32(1836)+i32(-1)+i32(0)+i32(-1)+i32(0)

                from els_server.domain.native_skill_production import record as record_native_skill

                return [record_native_skill(Event(0x201,kind=0x123,payload=ack),self.account.uid)]

            if kind==0x6eb:

                # Native 196b2b0 reads int result and removes the 6ec wait.

                try:self.account.save_layout(event.payload)

                except ValueError:return [Event(0x201,kind=0x6ec,payload=i32(1836))]

                return [Event(0x201,kind=0x6ec,payload=i32(0))]

        if self.item_test and self.client_build=='dx11_260923' and kind==0x55f and event.event_id==0x202:

            from els_server.domain.skill_traits import reset_acknowledgement

            from els_server.storage.skill_traits import reset,saved as saved_traits

            if self.role!='game' or self.phase!='town_ready' or type(request_sequence) is not int or not 1<=request_sequence<2**32:return [reset_acknowledgement(result=-1)]

            from els_server.storage.career_shop import notifications as career_notifications

            character=self.account.character();updates=[]

            def prepare_reset(db):

                refreshed=dict(character,skill_traits=saved_traits(db,self.account.uid))

                updates.extend(career_notifications(db,self.account.uid,refreshed,self.account.get_location(),None,None,True))

            operation='trait-reset:'+self.shop_session_id+':'+str(self.account.uid)+':'+str(request_sequence)

            try:ack=reset(self.account.store.path,self.account.uid,self.account.account_id,event.payload,operation,prepare=prepare_reset)

            except ValueError:return [reset_acknowledgement(result=-1)]

            return [ack]+updates

        if self.item_test and self.client_build=='dx11_260923' and kind==0x55d and event.event_id==0x202:

            from els_server.domain.skill_traits import acknowledgement

            from els_server.storage.skill_traits import choose
            from els_server.domain.skill_trait_reset_flow import guild_trait_authority

            if self.role!='game' or self.phase not in ('town_ready','guild_agit_ready') or type(request_sequence) is not int or not 1<=request_sequence<2**32:return [acknowledgement(result=-1)]

            operation=self.shop_session_id+':'+str(self.account.uid)+':'+str(request_sequence)

            try:
                prepare = guild_trait_authority(self, event) if self.phase == 'guild_agit_ready' else None
                return [choose(self.account.store.path,self.account.uid,self.account.account_id,event.payload,operation,prepare=prepare)]

            except ValueError:return [acknowledgement(result=-1)]

        if self.item_test and self.client_build=='dx11_260923' and kind==0x460 and event.event_id==0x202:
            from els_server.domain.boosting_2026_essence import acknowledgement as essence_ack
            from els_server.storage.boosting_2026_essence import action as essence_action
            if self.role!='game' or self.phase!='dungeon_active' or type(request_sequence) is not int or not 1<=request_sequence<2**32:return [essence_ack(result=1836)]
            from els_server.domain.dungeon_equipment_loot_flow import current_lease
            if (self.account.store is None or self.account.store.uid!=self.account.uid or not current_lease(self)
                or event.performers not in ((),(0,)) or event.uid!=2**64-1 or event.target_uid!=2**64-1 or event.payload_mode!=0):return [essence_ack(result=1836)]
            operation=self.shop_session_id+':'+str(self.account.uid)+':'+str(request_sequence)
            try:return essence_action(self.account.store.path,self.account.uid,self.account.account_id,event.payload,operation)['events']
            except ValueError as error:
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)
                return [essence_ack(result=getattr(error,'result',1836))]
        if self.item_test and self.client_build=='dx11_260923' and kind==0x6ce and event.event_id==0x202:
            from els_server.domain.boosting_2026_force_extraction import acknowledgement as force_extract_ack
            from els_server.storage.boosting_2026_force_extraction import action as force_extract_action
            from els_server.domain.equipment_chip_flow import current_lease
            if self.role!='game' or self.phase!='town_ready' or type(request_sequence) is not int or not 1<=request_sequence<2**32 or self.account.store is None or self.account.store.uid!=self.account.uid or not current_lease(self):return [force_extract_ack(result=-1)]
            operation=self.shop_session_id+':'+str(self.account.uid)+':'+str(request_sequence)
            try:force=force_extract_action(self.account.store.path,self.account.uid,self.account.account_id,event.payload,operation)
            except ValueError:return [force_extract_ack(result=-1)]
            events=force['events']
            if force['replayed']:events.append(self.saved_user_sync())
            return events
        if self.item_test and self.client_build=='dx11_260923' and kind==0x6d0 and event.event_id==0x202:
            from els_server.domain.boosting_2026_force_equipment import acknowledgement as force_slot_ack
            from els_server.storage.boosting_2026_force_equipment import action as force_slot_action
            from els_server.domain.equipment_chip_flow import current_lease
            if self.role!='game' or self.phase not in ('town_ready','dungeon_active') or type(request_sequence) is not int or not 1<=request_sequence<2**32 or self.account.store is None or self.account.store.uid!=self.account.uid or not current_lease(self):return [force_slot_ack(result=-1)]
            operation=self.shop_session_id+':'+str(self.account.uid)+':'+str(request_sequence)
            try:return [force_slot_action(self.account.store.path,self.account.uid,self.account.account_id,event.payload,operation)]
            except ValueError as error:return [force_slot_ack(result=getattr(error,'result',-1))]
        from els_server.domain.guild_recruit import handle as guild_recruit_handle
        guild_recruit_reply=guild_recruit_handle(self,event,request_sequence)
        if guild_recruit_reply is not None:return guild_recruit_reply
        from els_server.domain.guild_banner_flow import handle as guild_banner_handle
        guild_banner_reply=guild_banner_handle(self,event,request_sequence)
        if guild_banner_reply is not None:return guild_banner_reply
        from els_server.domain.guild_system_flow import handle as guild_system_handle
        guild_system_reply=guild_system_handle(self,event,request_sequence)
        if guild_system_reply is not None:return guild_system_reply
        if self.item_test and self.account.characters is not None and kind==0x219 and event.event_id==0x202:

            from els_server.protocol.career_messages import use_ack,career_notice,stage_notice

            from els_server.storage.careers import use_career_item

            if self.role=='game' and self.phase=='guild_agit_ready':
                from els_server.domain.skill_expansion import use_guild_coupon
                try:expansion_reply=use_guild_coupon(self,event,request_sequence)
                except ValueError as error:
                    from els_server.diagnostic_evidence import record_rejection
                    record_rejection(error)
                    return [use_ack(result=-1)]
                if expansion_reply is not None:return expansion_reply

            if self.role!='game' or self.phase!='town_ready' or type(request_sequence) is not int or not 1<=request_sequence<2**32:
                from els_server.diagnostic_evidence import record_observation
                record_observation('item_use','item_use_admission',dict(role=self.role,phase=self.phase))
                return [use_ack(result=-1)]

            operation=self.shop_session_id+':'+str(self.account.uid)+':'+str(request_sequence)
            from els_server.storage.character_slots import use_coupon as use_character_slot_coupon
            try:slot_reply=use_character_slot_coupon(self.account.store.path,self.account.uid,self.account.account_id,event.payload,operation)
            except ValueError as error:
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)
                return [use_ack(result=getattr(error,'result',-1))]
            if slot_reply is not None:return slot_reply
            from els_server.storage.boosting_2026_nested_capacity import use_ticket as use_capacity_ticket
            try:capacity=use_capacity_ticket(self.account.store.path,self.account.uid,event.payload,operation)
            except ValueError as error:
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)
                return [use_ack(result=-1)]
            if capacity is not None:return capacity['events']+([self.saved_user_sync()] if capacity['replayed'] else [])
            from els_server.domain.resonance_2026_allocations import ResonanceRejected
            from els_server.storage.resonance_state import use_book as use_resonance_book
            from els_server.domain.equipment_chip_flow import current_lease
            resonance_account=self.account;resonance_store=self.account.store;resonance_root=self.account.root
            resonance_owner=self.account.uid;resonance_account_id=self.account.account_id;resonance_session_id=self.shop_session_id
            resonance_path=getattr(resonance_store,'path',None);resonance_app=getattr(self,'application',None);resonance_identity=getattr(self,'identity',None)
            def prepare_resonance_book():
                if (self.account is not resonance_account or self.account.store is not resonance_store
                    or self.account.root is not resonance_root or resonance_store is None
                    or resonance_store.path!=resonance_path or getattr(self,'application',None) is not resonance_app
                    or getattr(self,'identity',None) is not resonance_identity
                    or (self.account.uid,self.account.account_id,self.shop_session_id)!=(resonance_owner,resonance_account_id,resonance_session_id)
                    or self.role!='game' or self.phase!='town_ready' or getattr(self,'released',False)
                    or resonance_store.uid!=resonance_owner or not current_lease(self)):
                    raise ValueError('ERP book current actor or lease changed')
            try:resonance=use_resonance_book(self.account.store.path,self.account.uid,self.account.account_id,event.payload,operation,prepare=prepare_resonance_book)
            except ResonanceRejected as error:
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)
                return [use_ack(result=error.result)]
            except ValueError as error:
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)
                return [use_ack(result=-1)]
            if resonance is not None:return resonance['events']+[self.saved_user_sync()]
            from els_server.storage.boosting_2026_force_inventory import use_book as use_force_book
            from els_server.domain.equipment_chip_flow import current_lease
            try:force=use_force_book(self.account.store.path,self.account.uid,self.account.account_id,event.payload,operation,session_authorized=bool(self.account.store is not None and self.account.store.uid==self.account.uid and current_lease(self)))
            except ValueError as error:
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)
                return [use_ack(result=getattr(error,'result',-1))]
            if force is not None:return force['events']+([self.saved_user_sync()] if force['replayed'] else [])
            from els_server.storage.artifact_progression import action as artifact_action

            try:artifact=artifact_action(self.account.store.path,self.account.uid,'potion',event.payload,operation,account_id=self.account.account_id)

            except ValueError as error:
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)
                return [use_ack(result=2005)]

            if artifact is not None:return artifact

            from els_server.storage.titles import use_item as use_title_item,TitleUseError

            from els_server.protocol.title_messages import initialization as title_initialization

            try:title_receipt=use_title_item(self.account.store.path,self.account.uid,event.payload,operation)

            except TitleUseError as error:
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)
                return [use_ack(result=error.result)]

            except ValueError as error:
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)
                return [use_ack(result=-1)]

            if title_receipt is not None:

                from els_server.domain.title_flow import favorites_notice
                return [title_receipt['ack'],title_initialization(title_receipt['state']),favorites_notice(self)]

            from els_server.storage.expansion_items import use_expansion_item

            from els_server.domain.skill_expansion import notice

            try:expansion=use_expansion_item(self.account.store.path,self.account.uid,event.payload,operation)

            except ValueError as error:
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)
                return [use_ack(result=-1)]

            if expansion is not None:

                answer=[Event(0x201,kind=0x21a,payload=expansion['response'])]

                return answer+[notice(self.account.uid,self.account.character())]

            from els_server.storage.skill_unlocks import use_skill_book

            try:unlock=use_skill_book(self.account.store.path,self.account.uid,event.payload,operation)

            except ValueError as error:
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)
                return [use_ack(result=-1)]

            if unlock is not None:

                answer=[Event(0x201,kind=0x21a,payload=unlock['response'])]
                if not unlock['replayed']:answer.append(unlock['notification'])
                return answer+[Event(0x201,kind=0x55b,payload=unlock['initialization'])]+unlock['quest_notifications']
            location=self.account.get_location()
            def prepare_career_refresh(db,receipt):
                from els_server.storage.seal_quests import load_character
                from els_server.storage.career_shop import notifications
                from els_server.protocol.protocol_codec import encode_event
                current=load_character(db,self.account.uid,self.account.account_id)
                before=receipt.get('before');after=receipt.get('after')
                projection=current if receipt['replayed'] else dict(current,**before)
                refresh=notifications(db,self.account.uid,projection,location,before,after,receipt['replayed'])
                balance=db.execute('SELECT ed FROM reward_balances WHERE uid=?',(self.account.uid,)).fetchone()[0]
                # A successful native item acknowledgement still consumes its
                # item identity on retries. Keep the committed template, while
                # omitting stale inventory counts and using current currency.
                if receipt['replayed']:
                    if len(receipt['response'])<36:raise ValueError('Invalid career receipt acknowledgement')
                    template=struct.unpack_from('>i',receipt['response'],-28)[0]
                    if template<=0:raise ValueError('Invalid career receipt item')
                    ack=use_ack(template=template,ed=balance)
                else:ack=Event(0x201,kind=0x21a,payload=receipt['response'])
                events=[ack]+refresh
                for item in events:encode_event(item)
                return events
            try:
                receipt=use_career_item(self.account.store.path,self.account.uid,event.payload,
                    operation,prepare_refresh=prepare_career_refresh)
            except ValueError as error:
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)
                return [use_ack(result=-1)]
            return receipt['prepared_events']
        if self.equipment_repair_enabled and kind==0x18c and event.event_id==0x202:
            from els_server.storage.equipment_repair import repair
            from els_server.protocol.repair_messages import acknowledgement

            from els_server.domain.equipment_chip_flow import current_lease

            if (not current_lease(self) or self.role!='game' or not lobby_ready(self)

                    or self.account is None or self.account.characters is None or self.account.store is None

                    or self.account.store.uid!=self.account.uid

                    or type(request_sequence) is not int or not 1<=request_sequence<2**32

                    or event.performers not in ((),(0,)) or event.uid!=0xffffffffffffffff

                    or event.target_uid!=0xffffffffffffffff or event.payload_mode!=0):

                from els_server.diagnostic_evidence import record_rejection
                record_rejection(ValueError('Repair admission: session, selected owner or native envelope differs'))
                return [Event(0x201,kind=0x18d,payload=acknowledgement(0,result=2))]

            ed=0

            try:

                ed=self.account.get_reward_balances()['ed']

                if not current_lease(self):raise ValueError('Obsolete repair lease')

                from els_server.domain.quest_flow import store as quest_store
                receipt=repair(self.account.store.path,self.account.uid,event.payload,self.shop_session_id+':'+str(self.account.uid)+':'+str(request_sequence),

                               account_id=self.account.account_id,quest_guard=quest_store(self).account_source_guard,
                               include_inventory=False)

            except ValueError as error:
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)

                return [Event(0x201,kind=0x18d,payload=acknowledgement(ed,result=100))]

            answer=[Event(0x201,kind=0x18d,payload=receipt['response'])]+receipt.get('quest_events',[])

            return answer+[self.saved_user_sync()] if receipt['requires_inventory_sync'] else answer

        if self.attribute_enchant_enabled and kind==0x204 and event.event_id==0x202:

            from els_server.storage.attribute_enchant import change_attribute

            from els_server.protocol.enchant_messages import acknowledgement,EnchantRejected,EnchantResult

            if self.role!='game' or self.phase!='town_ready' or type(request_sequence) is not int or not 1<=request_sequence<2**32:

                from els_server.diagnostic_evidence import record_rejection
                record_rejection(ValueError('Enchant admission: role, phase or sequence differs'))
                return [Event(0x201,kind=0x205,payload=acknowledgement(self.account.get_reward_balances()['ed'],result=int(EnchantResult.INVALID_STATE)))]

            try:receipt=change_attribute(self.account.store.path,self.account.uid,event.payload,self.shop_session_id+':'+str(self.account.uid)+':'+str(request_sequence),include_inventory=False)

            except ValueError as error:
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)

                result=error.result if isinstance(error,EnchantRejected) else int(EnchantResult.UNKNOWN)

                return [Event(0x201,kind=0x205,payload=acknowledgement(self.account.get_reward_balances()['ed'],result=result))]

            answer=[Event(0x201,kind=0x205,payload=receipt['response'])]

            return answer+[self.saved_user_sync()] if receipt['requires_inventory_sync'] else answer

        if self.item_test and self.client_build=='dx11_260923' and kind==0x87b and event.event_id==0x202:
            from els_server.domain.henir_flow import use as henir_use
            return henir_use(self,event,request_sequence)

        if self.item_test and self.client_build=='dx11_260923' and kind in (0x113,0x65e) and event.event_id==0x202:
            from els_server.domain.consumable_flow import handle as consumable_handle
            return consumable_handle(self,event,request_sequence)

        if self.item_test and self.client_build=='dx11_260923' and kind==0x8a1 and event.event_id==0x202:

            from els_server.storage.quick_slots import save_request,acknowledgement

            if self.role!='game' or self.phase not in ('town_ready','dungeon_active'):

                return [acknowledgement(result=-1)]

            try:return [save_request(self.account.store.path,event.payload,self.account.uid)]

            except ValueError:return [acknowledgement(result=-1)]

        from els_server.domain.town_growth_exchange import handle as town_growth_exchange
        town_growth_reply=town_growth_exchange(self,event,request_sequence)
        if town_growth_reply is not None:return town_growth_reply

        if self.item_test and self.client_build=='dx11_260923' and kind==0xec and event.event_id==0x202:

            from els_server.protocol.npc_sale_messages import acknowledgement as sale_ack

            from els_server.storage.npc_sale import sell

            self._npc_sale_rejection = None

            def sale_failed(reason):
                self._npc_sale_rejection = reason
                # Native result 152 supplies the NPC sale refusal text.
                return [Event(0x201,kind=0xed,payload=sale_ack(self.account.get_reward_balances()['ed'],result=152))]

            if self.role!='game' or self.phase!='town_ready' or type(request_sequence) is not int or not 1<=request_sequence<2**32:

                return sale_failed({'stage': 'session'})

            operation=self.shop_session_id+':'+str(self.account.uid)+':'+str(request_sequence)

            try:return sell(self.account.store.path,self.account.uid,event.payload,operation,self.npc_history_id)

            except ValueError as error:
                # Keep the failing code location without logging the item, actor or packet.
                from traceback import extract_tb
                frame = extract_tb(error.__traceback__, limit=-1)[0]
                return sale_failed({'file': frame.filename.replace('\\', '/').rsplit('/', 1)[-1],
                                    'function': frame.name, 'line': frame.lineno})

        from els_server.domain.guild_coin_flow import handle as guild_coin_handle
        guild_coin_reply=guild_coin_handle(self,event,request_sequence)
        if guild_coin_reply is not None:return guild_coin_reply
        from els_server.domain.guild_membership_flow import handle as guild_membership_handle
        guild_membership_reply=guild_membership_handle(self,event,request_sequence)
        if guild_membership_reply is not None:return guild_membership_reply
        from els_server.domain.guild_license_flow import handle as guild_license_handle
        guild_license_reply=guild_license_handle(self,event,request_sequence)
        if guild_license_reply is not None:return guild_license_reply
        if self.item_test and self.client_build=='dx11_260923' and kind in (0xea,0x567) and event.event_id==0x202:

            from els_server.protocol.npc_trade_messages import purchase_ack,repurchase_ack

            from els_server.storage.npc_trade import purchase,repurchase,InsufficientED
            from els_server.storage.inventory_state import InventoryFull

            def trade_failed(result=-1):

                ack=purchase_ack if kind==0xea else repurchase_ack

                return [Event(0x201,kind=kind+1,payload=ack(self.account.get_reward_balances()['ed'],result=result if kind==0xea else -1))]

            if self.role!='game' or self.phase!='town_ready' or type(request_sequence) is not int or not 1<=request_sequence<2**32:

                return trade_failed()

            operation=self.shop_session_id+':'+str(self.account.uid)+':'+str(request_sequence)

            try:

                if kind==0xea:
                    town=self.account.get_location()['map']
                    def merchant_context():
                        from els_server.domain.housing_access_flow import capture
                        if (event.performers not in ((),(0,)) or event.payload_mode!=0
                                or event.uid!=event.target_uid or event.uid!=2**64-1
                                or self.active_map!=town):
                            raise ValueError('Scoped NPC purchase envelope')
                        _,guard=capture(self)
                        return guard
                    return purchase(self.account.store.path,self.account.uid,town,
                        event.payload,operation,account_id=self.account.account_id,merchant_context=merchant_context)

                return repurchase(self.account.store.path,self.account.uid,event.payload,operation,self.npc_history_id,self.account.get_location()['map'])

            except InsufficientED:return trade_failed(350)
            except InventoryFull:return trade_failed(351)
            except ValueError:return trade_failed(151)

        from els_server.domain.mount_racing_exchange_flow import handle as racing_exchange_handle
        racing_exchange_result=racing_exchange_handle(self,event,request_sequence)
        if racing_exchange_result is not None:return racing_exchange_result
        from els_server.domain.npc_exchange_flow import handle as npc_exchange_handle
        npc_exchange_reply=npc_exchange_handle(self,event,request_sequence)
        if npc_exchange_reply is not None:return npc_exchange_reply
        from els_server.domain.feta_exchange_flow import handle as feta_handle
        feta_result=feta_handle(self,event,request_sequence)
        if feta_result is not None:return feta_result
        from els_server.domain.cartridge_recipe679_flow import handle as recipe679_handle
        recipe679_reply=recipe679_handle(self,event,request_sequence)
        if recipe679_reply is not None:return recipe679_reply
        from els_server.domain.fish_exchange_flow import handle as fish_exchange_handle
        fish_exchange_reply=fish_exchange_handle(self,event,request_sequence)
        if fish_exchange_reply is not None:return fish_exchange_reply
        from els_server.domain.cartridge_exchange_flow import handle as cartridge_exchange_handle
        cartridge_exchange_reply=cartridge_exchange_handle(self,event,request_sequence)
        if cartridge_exchange_reply is not None:return cartridge_exchange_reply
        from els_server.domain.regional_material_exchange_flow import handle as regional_exchange_handle
        from els_server.domain.pvp_material_exchange_flow import handle as pvp_material_handle
        from els_server.domain.pet_trainer_exchange_flow import handle as pet_trainer_handle
        pet_trainer_reply=pet_trainer_handle(self,event,request_sequence)
        if pet_trainer_reply is not None:return pet_trainer_reply
        pvp_material_reply=pvp_material_handle(self,event,request_sequence)
        if pvp_material_reply is not None:return pvp_material_reply
        regional_exchange_reply=regional_exchange_handle(self,event,request_sequence)
        if regional_exchange_reply is not None:return regional_exchange_reply
        from els_server.domain.secret_fragment_exchange_flow import handle as tree_exchange_handle
        tree_exchange_reply=tree_exchange_handle(self,event,request_sequence)
        if tree_exchange_reply is not None:return tree_exchange_reply
        from els_server.domain.purifier_exchange_flow import handle as purifier_exchange_handle
        purifier_exchange_reply=purifier_exchange_handle(self,event,request_sequence)
        if purifier_exchange_reply is not None:return purifier_exchange_reply
        from els_server.domain.ep_conversion_flow import handle as ep_conversion_handle

        ep_conversion_reply=ep_conversion_handle(self,event,request_sequence)

        if ep_conversion_reply is not None:return ep_conversion_reply

        from els_server.domain.el_shard_flow import handle as el_shard_handle
        el_shard_reply=el_shard_handle(self,event,request_sequence)
        if el_shard_reply is not None:return el_shard_reply


        from els_server.domain.el_shard_identification_flow import handle as shard_identify_handle
        shard_identify_reply=shard_identify_handle(self,event,request_sequence)
        if shard_identify_reply is not None:return shard_identify_reply
        from els_server.domain.equipment_ui_flow import handle as equipment_ui_handle

        equipment_ui_reply=equipment_ui_handle(self,event,request_sequence)

        if equipment_ui_reply is not None:return equipment_ui_reply

        from els_server.domain.bank_view_flow import handle as bank_view_handle

        bank_view_reply=bank_view_handle(self,event)

        if bank_view_reply is not None:return bank_view_reply

        if self.item_test and self.client_build=='dx11_260923' and kind==0x7d7 and event.event_id==0x202:

            from els_server.protocol.bank_messages import money_ack

            from els_server.storage.bank_money import transfer as transfer_bank_money

            failed=[Event(0x201,kind=0x7d8,payload=money_ack(False,result=-1))]

            if self.role!='game' or self.phase!='town_ready' or type(request_sequence) is not int or not 1<=request_sequence<2**32:return failed

            operation=self.shop_session_id+':'+str(self.account.uid)+':bank-money:'+str(request_sequence)

            try:return [Event(0x201,kind=0x7d8,payload=transfer_bank_money(self.account.store.path,self.account.uid,event.payload,operation))]

            except ValueError:return failed

        if self.item_test and self.client_build=='dx11_260923' and kind in (0x26a,0x54f,0x477,0x54b,0x475,0x54d) and event.event_id==0x202:

            from els_server.storage.bank_state import contents,quote,expand

            from els_server.protocol.bank_messages import contents_ack,quote_ack,expansion_ack

            group=8 if kind in (0x26a,0x477,0x475) else 16

            def bank_service_error():

                body=(contents_ack(ed=0,result=-1) if kind==0x54f else contents_ack() if kind==0x26a

                    else quote_ack(group,result=-1) if kind in (0x477,0x54b) else expansion_ack(group,result=-1))

                return [Event(0x201,kind=kind+1,payload=body)]

            if self.role!='game' or self.phase!='town_ready' or event.payload:return bank_service_error()

            if request_sequence is not None and (type(request_sequence) is not int or not 1<=request_sequence<2**32):return bank_service_error()

            if kind in (0x475,0x54d) and request_sequence is None:return bank_service_error()

            if not hasattr(self,'bank_quotes'):self.bank_quotes={}

            key=(self.account.uid,group)

            try:

                if kind in (0x26a,0x54f):return contents(self.account.store.path,self.account.uid,group)

                if kind in (0x477,0x54b):

                    self.bank_quotes[key]=quote(self.account.store.path,self.account.uid,group)

                    return [Event(0x201,kind=kind+1,payload=quote_ack(group,self.bank_quotes[key][1]))]

                operation=self.shop_session_id+':'+str(self.account.uid)+':bank-expand:'+str(request_sequence)

                wire=expand(self.account.store.path,self.account.uid,group,event.payload,operation,self.bank_quotes.get(key))

                self.bank_quotes.pop(key,None)

                return [Event(0x201,kind=kind+1,payload=wire)]

            except ValueError:return bank_service_error()

        if (self.item_test and self.client_build=='dx11_260923' and event.event_id==0x202
                and kind in (0x104,0x555) and len(event.payload)>=6
                and 8 in (event.payload[0],event.payload[5])):
            from els_server.storage.bank_state import transfer
            from els_server.protocol.bank_messages import transfer_ack
            from els_server.domain.equipment_chip_flow import current_lease
            try:
                if (not current_lease(self) or self.role!='game' or self.phase!='town_ready'
                        or self.account is None or self.account.store is None or self.account.store.uid!=self.account.uid
                        or type(request_sequence) is not int or not 1<=request_sequence<2**32
                        or event.performers not in ((),(0,)) or event.uid!=2**64-1
                        or event.target_uid!=2**64-1 or event.payload_mode!=0):
                    raise ValueError('Private bank session envelope')
                operation=f'{self.shop_session_id}:private-bank:{self.account.uid}:{request_sequence}'
                wire=transfer(self.account.store.path,self.account.uid,event.payload,operation,kind=kind)
            except ValueError as error:
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)
                wire=transfer_ack(result=-1,kind=kind)
            return [Event(0x201,kind=kind+1,payload=wire)]

        if self.item_test and self.client_build=='dx11_260923' and kind in (0x551,0x372) and event.event_id==0x202:

            from els_server.protocol.bank_messages import transfer_ack,sort_ack

            from els_server.storage.bank_state import transfer,sort

            def bank_failed():

                group=16 if event.payload==struct.pack('>i',16) else 8

                return [Event(0x201,kind=kind+1,payload=transfer_ack(result=-1) if kind==0x551 else sort_ack(group,result=-1))]

            if self.role!='game' or self.phase!='town_ready' or type(request_sequence) is not int or not 1<=request_sequence<2**32:

                return bank_failed()

            try:

                operation=self.shop_session_id+':'+str(self.account.uid)+':'+str(request_sequence)

                return [Event(0x201,kind=kind+1,payload=(transfer if kind==0x551 else sort)(self.account.store.path,self.account.uid,event.payload,operation))]

            except ValueError:return bank_failed()

        if event.event_id==0x202 and kind==0xc1f:
            from els_server.domain.circuit_dismantle_settings import handle as save_dismantle_settings
            return save_dismantle_settings(self,event,request_sequence)
        from els_server.domain.white_chip_decomposition_flow import handle as white_chip_decompose
        white_chip_reply=white_chip_decompose(self,event,request_sequence)
        if white_chip_reply is not None:return white_chip_reply
        if self.item_test and self.client_build=='dx11_260923' and kind==0x1c0 and event.event_id==0x202:

            from els_server.protocol.inventory_management_messages import decompose_ack

            from els_server.storage.decomposition import decompose

            failed=[Event(0x201,kind=0x1c1,payload=decompose_ack(result=-1))]

            if self.role!='game' or self.phase!='town_ready' or type(request_sequence) is not int or not 1<=request_sequence<2**32:

                return failed

            operation=self.shop_session_id+':'+str(self.account.uid)+':'+str(request_sequence)

            try:return decompose(self.account.store.path,self.account.uid,event.payload,operation)

            except ValueError:return failed

        if self.item_test and self.client_build=='dx11_260923' and kind in (0x270,0x272) and event.event_id==0x202:

            from els_server.protocol.inventory_management_messages import seal_ack

            from els_server.storage.item_seals import change_seal

            # The native 271/273 caller forwards this to the result text table.
            failed=[Event(0x201,kind=kind+1,payload=seal_ack(result=1))]

            if (self.role!='game' or self.phase not in ('town_ready','guild_agit_ready')
                    or type(request_sequence) is not int or not 1<=request_sequence<2**32):
                return failed

            operation=self.shop_session_id+':'+str(self.account.uid)+':'+str(request_sequence)
            try:
                guard=None
                if self.phase=='guild_agit_ready':
                    if (event.performers not in ((),(0,))
                            or event.uid!=0xffffffffffffffff or event.target_uid!=0xffffffffffffffff
                            or event.payload_mode!=0):
                        return failed
                    from els_server.domain.social_lobby import room_authority
                    validate, guild_guard=room_authority(self)

                    def guard(db):
                        validate()
                        guild_guard(db)

                answer=change_seal(self.account.store.path,self.account.uid,event.payload,
                                   operation,sealing=kind==0x270,guard=guard)
            except ValueError:return failed

            return [Event(0x201,kind=kind+1,payload=answer)]

        if self.item_test and self.client_build=='dx11_260923' and kind==0xb37 and event.event_id==0x202:
            from els_server.protocol.inventory_sort_pin_messages import acknowledgement
            from els_server.storage.inventory_sort_pins import change
            if (self.role!='game' or not lobby_ready(self) or type(request_sequence) is not int
                    or not 1<=request_sequence<2**32 or event.performers!=(0,)
                    or event.uid!=0xffffffffffffffff or event.target_uid!=0xffffffffffffffff or event.payload_mode!=0):
                return [acknowledgement(result=-1)]
            operation=self.shop_session_id+':'+str(self.account.uid)+':'+str(request_sequence)
            try:return [change(self.account.store.path,self.account.uid,event.payload,operation)]
            except ValueError:return [acknowledgement(result=-1)]

        if self.item_test and self.client_build=='dx11_260923' and kind==0x370 and event.event_id==0x202:

            from els_server.protocol.inventory_management_messages import category_sort_request,category_sort_ack

            from els_server.storage.inventory_management import sort_category_inventory

            try:category=category_sort_request(event.payload)

            except ValueError:category=0

            def category_failed():return [Event(0x201,kind=0x371,payload=category_sort_ack(category,result=-1))]

            if (self.role!='game' or not lobby_ready(self) or type(request_sequence) is not int

                    or not 1<=request_sequence<2**32 or event.performers!=(0,)

                    or event.uid!=0xffffffffffffffff or event.target_uid!=0xffffffffffffffff or event.payload_mode!=0):

                return category_failed()

            operation=self.shop_session_id+':'+str(self.account.uid)+':'+str(request_sequence)

            try:return sort_category_inventory(self.account.store.path,self.account.uid,event.payload,operation)

            except ValueError:return category_failed()

        if kind==0x51c:
            from els_server.protocol.wardrobe_messages import opening_request
            from els_server.domain.avatar_set_flow import appearance_authority
            from els_server.storage.wardrobe import opening_info
            if (not self.item_test or self.client_build!='dx11_260923' or event.event_id!=0x202
                or self.role!='game' or not lobby_ready(self) or type(request_sequence)is not int
                or not 1<=request_sequence<2**32 or event.performers!=(0,)
                or event.uid!=2**64-1 or event.target_uid!=2**64-1 or event.payload_mode!=0):return []
            if len(event.payload)!=8:return []
            house,selector=struct.unpack('>ii',event.payload)
            if house in NPC_OPENING_HOUSES.get(selector, ()):
                from els_server.domain.npc_exchange_rules import catalog as npc_catalog
                if self.phase!='town_ready' or self.active_map not in npc_catalog()['house_towns'][str(house)]:
                    return []
                from els_server.domain.housing_access_flow import capture
                from els_server.protocol.npc_trade_messages import opening_ack
                try:same,_=capture(self)
                except ValueError:return []
                return [opening_ack(house,selector)] if same() else []
            try:
                opening_request(event.payload);validate_scene,guard=appearance_authority(self)
                return opening_info(self.account.store.path,self.account.uid,self.account.account_id,validate=validate_scene,guard=guard)
            except ValueError:return []
        if self.item_test and self.client_build=='dx11_260923' and kind in (0x4af,0x4b1,0xbee,0x4f4,0x565,0x6d7,0xad6) and event.event_id==0x202:
            from els_server.protocol.wardrobe_messages import acknowledgement
            from els_server.storage.wardrobe import change,WardrobeError
            from els_server.domain.tutorial_accessory import wear_context,validate_wear_context
            failed=[acknowledgement(kind,result=1500 if kind==0x4b1 else 1501 if kind==0x4af else -1)]
            if (self.role!='game' or not lobby_ready(self) or type(request_sequence)is not int
                    or not 1<=request_sequence<2**32 or event.performers!=(0,)
                    or event.uid!=0xffffffffffffffff or event.target_uid!=0xffffffffffffffff or event.payload_mode!=0):
                return failed
            operation=self.shop_session_id+':wardrobe:'+str(self.account.uid)+':'+str(request_sequence)
            try:
                if self.phase!='town_ready':
                    from els_server.domain.avatar_set_flow import appearance_authority
                    validate_scene,guard=appearance_authority(self)
                else:
                    captured=wear_context(self)
                    validate_scene,guard=lambda:validate_wear_context(self,captured),None
                answer=change(self.account.store.path,self.account.uid,self.account.account_id,kind,event.payload,operation,
                    validate=validate_scene,guard=guard)
                return answer if isinstance(answer,list)else[answer]
            except WardrobeError as exc:return [acknowledgement(kind,result=exc.result)]
            except ValueError:return failed
        from els_server.domain.modern_ice_flow import handle as modern_ice_handle
        modern_ice_reply=modern_ice_handle(self,event,request_sequence)
        if modern_ice_reply is not None:return modern_ice_reply

        if self.item_test and self.client_build=='dx11_260923' and kind==0x663 and event.event_id==0x202:

            from els_server.protocol.inventory_management_messages import lock_ack

            from els_server.storage.inventory_management import ItemLockFailure, lock_item

            response_kind=0x664

            def failed(action=0, result=21):

                payload=lock_ack(self.account.get_reward_balances()['ed'],action=action,result=result)

                return [Event(0x201,kind=response_kind,payload=payload)]

            if self.role!='game' or self.phase not in ('town_ready','guild_agit_ready') or type(request_sequence) is not int or not 1<=request_sequence<2**32:

                return failed(result=2)

            operation=self.shop_session_id+':'+str(self.account.uid)+':'+str(request_sequence)

            try:guard=_room_bag_guard(self,event) if self.phase=='guild_agit_ready' else None
            except ValueError:return failed(result=2)
            try:return lock_item(self.account.store.path,self.account.uid,event.payload,operation,guard=guard)

            except ItemLockFailure as error:return failed(error.action,1784 if error.action else 1781)

            except ValueError:return failed()

        if self.item_test and self.client_build=='dx11_260923' and kind==0xd5 and event.event_id==0x202:
            import sqlite3
            from els_server.domain.dungeon_equipment_loot_flow import current_lease
            from els_server.protocol.temporary_inventory_messages import receive_ack
            from els_server.storage.inventory_state import InventoryFull

            if (self.role!='game' or type(request_sequence) is not int
                    or not 1<=request_sequence<2**32 or not current_lease(self)):
                return [receive_ack(result=21)]
            try:
                if self.phase=='dungeon_active' and not self.clear_notified:
                    from els_server.domain.pending_part_end import raid_capacity_recovery, receive_for_raid_capacity
                    wait=raid_capacity_recovery(self,event)
                    if wait is None or not wait[1].temporary_full:
                        answer,_=self._receive_temporary_inventory(event,replay_only=True)
                        return [answer]
                    return receive_for_raid_capacity(self,event,wait)
                if self.phase not in ('town_ready','guild_agit_ready','housing_ready','dungeon_active'):
                    return [receive_ack(result=21)]
                guard = (_room_bag_guard(self, event)
                         if self.phase in ('guild_agit_ready', 'housing_ready') else None)
                answer, _ = self._receive_temporary_inventory(event, guard=guard)
                return [answer]
            except InventoryFull as error:
                return [receive_ack(result=105,template=error.template)]
            except (ValueError, sqlite3.OperationalError) as error:
                from els_server.storage.sqlite_timing import _busy
                if isinstance(error, sqlite3.OperationalError) and not _busy(error):
                    raise
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)
                return [receive_ack(result=21)]

        if self.item_test and self.client_build=='dx11_260923' and kind in (0x555,0x109) and event.event_id==0x202:

            import sqlite3
            from els_server.protocol.inventory_action_messages import split_ack,discard_ack

            from els_server.storage.inventory_actions import split_stack,discard

            response_kind=0x556 if kind==0x555 else 0x10a

            failed=split_ack if kind==0x555 else discard_ack

            capacity_wait=None
            if kind==0x109 and self.phase=='dungeon_active':
                from els_server.domain.pending_part_end import raid_capacity_recovery
                capacity_wait=raid_capacity_recovery(self,event)

            from els_server.domain.dungeon_equipment_loot_flow import current_lease
            room_discard = kind==0x109 and self.phase in ('guild_agit_ready','housing_ready')
            after_clear=(kind==0x109 and capacity_wait is None and
                         self.phase=='dungeon_active' and self.clear_notified)
            result_discard=False
            if after_clear:
                from els_server.domain.dungeon_retry import result_ready
                result_discard=result_ready(self) and not self.dungeon_failed
            if (self.role!='game'
                    or (self.phase!='town_ready' and not room_discard and capacity_wait is None and not after_clear)
                    or type(request_sequence) is not int
                    or not 1<=request_sequence<2**32 or not current_lease(self)):

                from els_server.diagnostic_evidence import record_rejection
                record_rejection(ValueError('Inventory action admission: role, phase or sequence differs'))
                return [Event(0x201,kind=response_kind,payload=failed(result=-1))]

            operation=self.shop_session_id+':'+str(self.account.uid)+':'+str(request_sequence)

            updates=[]

            try:

                if kind==0x555:answer=split_stack(self.account.store.path,self.account.uid,event.payload,operation)

                elif capacity_wait is None:
                    guard=None
                    if room_discard:
                        guard=_room_bag_guard(self,event)
                    elif result_discard:
                        guard=_result_bag_guard(self,event)
                    answer,updates=discard(self.account.store.path,self.account.uid,event.payload,operation,
                                           with_updates=True,temporary_only=after_clear and not result_discard,guard=guard)
                else:
                    from els_server.domain.pending_part_end import discard_for_raid_capacity
                    answer,updates=discard_for_raid_capacity(self,event,operation,capacity_wait)

            except (ValueError, sqlite3.OperationalError) as error:
                if isinstance(error, sqlite3.OperationalError):
                    from els_server.storage.sqlite_timing import _busy
                    if kind!=0x109 or not _busy(error):
                        raise
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)
                answer=failed(result=-1)

            return [Event(0x201,kind=response_kind,payload=answer),*updates]

        if self.item_test and self.client_build=='dx11_260923' and kind==0x104 and event.event_id==0x202 and len(event.payload)==11 and any(g in (22,23) for g in (event.payload[0],event.payload[5])):
            from els_server.domain.fishing_equipment import handle as life_equipment_handle
            return life_equipment_handle(self,event,request_sequence)
        if event.event_id==0x202 and kind in (0xff20,0xff21,0xff23,0xff24):
            from els_server.domain.group_wear import capability
            capability(self,event)
            return []
        if event.event_id==0x202 and kind==0xff22:
            from els_server.domain.group_wear import report
            reply=report(self,event)
            return [] if reply is None else [reply]
        if self.item_test and self.client_build=='dx11_260923' and kind==0x104 and event.event_id==0x202:
            self._wear_rejection=None;group_owner_requests=[]

            from els_server.domain.fashion_state import move_ack,move_failure_code

            if self.role!='game' or self.phase not in ('town_ready','guild_agit_ready','dungeon_active'):
                self._wear_rejection='wear_not_town_ready'
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(ValueError('Wear admission: role or phase differs'))
                return [Event(0x201,kind=0x105,payload=move_ack(result=2005 if len(event.payload)==11 and 24 in (event.payload[0],event.payload[5]) else 2))]

            try:
                if self.phase=='dungeon_active' and (len(event.payload)!=11
                    or 9 not in (event.payload[0],event.payload[5])
                    or 24 in (event.payload[0],event.payload[5])):
                    raise ValueError('Only ordinary equipment wear is available in a dungeon')

                if self.client_build=='dx11_260923' and len(event.payload)==11 and event.payload[0]==event.payload[5] and event.payload[0] in (2,3,4,5,6,21):

                    from els_server.storage.bag_moves import move_bag_items

                    ack=move_bag_items(self.account.store.path,event.payload,self.account.uid)

                elif len(event.payload)==11 and 24 in (event.payload[0],event.payload[5]):
                    from els_server.domain.tutorial_accessory import wear_context,validate_wear_context
                    if (event.performers!=(0,) or event.uid!=0xffffffffffffffff
                        or event.target_uid!=0xffffffffffffffff or event.payload_mode!=0):raise ValueError('Artifact wear envelope')

                    from els_server.storage.artifact_progression import move as move_artifact

                    captured=wear_context(self)
                    artifact_guard=lambda db:None
                    if self.phase=='guild_agit_ready':
                        from els_server.domain.guild_agit_flow import bank_capture
                        _,artifact_guard=bank_capture(self)
                    ack=move_artifact(self.account.store.path,event.payload,self.account.uid,account_id=self.account.account_id,
                        session_id=self.shop_session_id,sequence=request_sequence,validate=lambda:validate_wear_context(self,captured),guard=artifact_guard)

                else:
                    from els_server.domain.tutorial_accessory import wear_context,validate_wear_context
                    if (event.performers!=(0,) or event.uid!=0xffffffffffffffff
                        or event.target_uid!=0xffffffffffffffff or event.payload_mode!=0):raise ValueError('Wear envelope')
                    if len(event.payload)!=11:raise ValueError('Wear request size')
                    from els_server.storage.wear_moves import move as move_wear,ordinary_positions
                    if not self.normal_equipment_moves_enabled:
                        positions=((event.payload[0],struct.unpack_from('>i',event.payload,1)[0]),
                                   (event.payload[5],struct.unpack_from('>i',event.payload,6)[0]))
                        if ordinary_positions(positions):raise ValueError('Ordinary wear route disabled')
                    from els_server.domain.owned_gm_equipment_qa import authorized_equipment

                    captured=wear_context(self,dungeon=True)
                    from els_server.domain.group_wear import prepare,deliver
                    publications=[];wear_guard=lambda db:None
                    if self.phase=='guild_agit_ready':
                        from els_server.domain.guild_agit_flow import bank_capture
                        from els_server.domain.guild_appearance import prepare as appearance_prepare,deliver as appearance_deliver
                        _,wear_guard=bank_capture(self)
                        prepare_wear=lambda db,changes,character:publications.append(appearance_prepare(db,self,changes=changes))
                        deliver_wear=lambda:appearance_deliver(self,publications)
                    else:
                        prepare_wear=lambda db,changes,character:publications.extend(prepare(self,captured,changes,character))
                        deliver_wear=lambda:deliver(self,publications)
                    ack=move_wear(self.account.store.path,event.payload,self.account.uid,account_id=self.account.account_id,

                        session_id=self.shop_session_id,sequence=request_sequence,validate=lambda:validate_wear_context(self,captured,dungeon=True),
                        prepare=prepare_wear,guard=wear_guard,
                        owned_gm_items=lambda:authorized_equipment(self.account))
                    group_owner_requests=deliver_wear()


            except ValueError as error:
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)
                self._wear_rejection=str(error)
                code=2005 if len(event.payload)==11 and 24 in (event.payload[0],event.payload[5]) else move_failure_code(error)
                ack=move_ack(result=code)

            return [Event(0x201,kind=0x105,payload=ack),*group_owner_requests]

        if self.shop_test and event.event_id==0x202 and kind==0xd78:

            from els_server.protocol.shop_messages import catalog_request,empty_catalog_ack

            if self.role!='game' or not lobby_ready(self):return [empty_catalog_ack(False)]

            try:catalog_request(event.payload)

            except ValueError:return [empty_catalog_ack(False)]

            return [empty_catalog_ack()]

        if self.shop_test and event.event_id==0x202 and kind in (0x1f1,0x1f3):
            from els_server.domain.wishlist_flow import handle as wishlist_handle
            return wishlist_handle(self,event)

        if self.shop_test and event.event_id==0x202 and kind==0xd7c:
            # Real cash entitlement and claim sources are not admitted.
            # The native producer still needs its original wait-ending refusal.
            from els_server.protocol.shop_messages import purchased_cash_unavailable_ack
            return [purchased_cash_unavailable_ack()]

        if self.shop_test and event.event_id==0x202 and kind==0xd7a:

            from els_server.protocol.shop_messages import empty_deposit_ack

            if self.role!='game' or not lobby_ready(self):return []

            if event.payload!=bytes.fromhex('0000001500000001'):

                return [empty_deposit_ack(-1)]

            return [empty_deposit_ack()]

        if self.shop_test and event.event_id==0x202 and kind==0x80d:

            from els_server.protocol.shop_messages import ed_catalog_request

            from els_server.storage.shop_state import quantity_catalog_reply

            if self.role!='game' or not lobby_ready(self):return []

            try:self.ed_price_version=ed_catalog_request(event.payload)

            except ValueError:return []

            self.ed_catalog_loaded=True

            unit_type=(self.account.character_identity() or {'unit_type':1})['unit_type']
            from els_server.domain.commerce_updates import current
            commerce=current()
            reply=quantity_catalog_reply(unit_type,self.ed_price_version,
                                         prices=commerce.prices,disabled=commerce.unavailable_skus())
            self._ed_price_quote=(self.shop_session_id,self.account.uid,commerce.prices)
            return [reply]

        if self.shop_test and event.event_id==0x202 and kind==0x80f:

            import sqlite3
            from els_server.protocol.shop_messages import ed_purchase_ack

            from els_server.storage.shop_state import purchase,character_refresh_requirements
            from els_server.performance import clock_stage

            if self.role!='game' or not lobby_ready(self) or not self.ed_catalog_loaded:

                return [ed_purchase_ack(-1,[],0)]

            if request_sequence is not None and (type(request_sequence) is not int or not 1<=request_sequence<2**32):

                return [ed_purchase_ack(-1,[],0)]

            operation=self.shop_session_id+':'+(str(request_sequence) if request_sequence is not None else str(uuid.uuid4()))

            from els_server.domain.armor_coupon_shop import require_price_support
            try:products=require_price_support(self,event.payload)
            except ValueError:return [ed_purchase_ack(-1,[],0)]

            full_before,full_after,skill_notice=character_refresh_requirements(products)
            with clock_stage('shop_character_before'):
                before=self.account.character() if full_before else self.account.character_identity()

            career_updates=[]
            resurrection_updates=[]

            from els_server.storage.career_shop import notifications as career_purchase_notifications

            def prepare_career(db,old,new,replayed):

                career_updates.extend(career_purchase_notifications(db,self.account.uid,before,self.account.get_location(),old,new,replayed))

            from els_server.storage.skill_unlocks import purchase_notifications as skill_book_purchase_notifications

            def prepare_skill_books(db,character,previous,replayed):

                career_updates.extend(skill_book_purchase_notifications(db,self.account.uid,character,previous,replayed))

            try:
                from els_server.domain.social_lobby import room_authority
                _,scene_guard=room_authority(self) if self.phase!='town_ready' else (None,None)
                from els_server.domain.palette_shop import guarded_request,purchase_context
                palette_prepare=purchase_context(self,event,request_sequence)if guarded_request(event.payload)else None
                from els_server.domain.resurrection_purchase import requested as resurrection_request,context as resurrection_context
                resurrection_prepare=resurrection_context(self,event,request_sequence,resurrection_updates)if resurrection_request(event.payload)else None
                from els_server.domain.el_search_collection_flow import purchase_guard as collection_purchase_guard
                quote=getattr(self,'_ed_price_quote',None)
                shown_prices=quote[2] if quote is not None and quote[:2]==(self.shop_session_id,self.account.uid) else ()
                with clock_stage('shop_purchase'):
                    payload=purchase(self.account.store.path,event.payload,operation,self.account.uid,
                        prepare_career=prepare_career,prepare_skill_books=prepare_skill_books,
                        prepare_palette=palette_prepare,prepare_resurrection=resurrection_prepare,
                        prepare_collection=lambda: collection_purchase_guard(
                            self, event, request_sequence, products, room_purchase=scene_guard is not None),
                        scene_guard=scene_guard,shown_prices=shown_prices)

            except (ValueError, sqlite3.OperationalError) as error:
                if isinstance(error, sqlite3.OperationalError):
                    from els_server.storage.sqlite_timing import _busy
                    if not _busy(error):
                        raise
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)
                from traceback import extract_tb
                frame=extract_tb(error.__traceback__,limit=-1)[0]
                self._shop_purchase_rejection=dict(reason=str(error),
                    file=frame.filename.replace('\\','/').rsplit('/',1)[-1],
                    function=frame.name,line=frame.lineno,
                    character={key:before[key]for key in('unit_class','level','transcendence','master')})
                from els_server.domain.character_slots import SlotsFull
                return [ed_purchase_ack(error.result if isinstance(error,SlotsFull) else -1,[],0)]

            answer=[Event(0x201,kind=0x810,payload=payload)]

            from els_server.storage.shop_state import bank_purchase_refresh

            with clock_stage('shop_receipt_refresh'):
                answer+=bank_purchase_refresh(self.account.store.path,event.payload,operation,self.account.uid,payload)

            if full_after:
                from els_server.domain.bag_capacity import expansion_notice
                from els_server.domain.bank_memberships import notice as bank_membership_notice
                with clock_stage('shop_character_after'):
                    after=self.account.character()
                    # Only capacity products can change these two deltas.
                    if full_before:
                        expanded=expansion_notice(before,after)
                        if expanded is not None:answer.append(expanded)
                        bank_expanded=bank_membership_notice(before,after)
                        if bank_expanded is not None:answer.append(bank_expanded)
                    if skill_notice:
                        from els_server.domain.skill_expansion import notice
                        answer.append(notice(self.account.uid,after))

            return answer+career_updates+resurrection_updates

        if self.enter_dungeon and event.event_id==0x202 and kind==0x110:

            # C38760 sends an empty request and waits for 111. C38880 reads

            # result:i32, reserved:i32, map-count:u32, then runs native exit.

            # Keep the scene until its original 225/227 return handshake.

            if self.role!='game' or self.phase!='dungeon_active' or not self.clear_notified or event.payload:return []

            if self.guild_agit_dungeon_origin is not None and self.dungeon_run is not None:
                self.guild_agit_dungeon_origin['exit_ack_run']=self.dungeon_run

            return [Event(0x201,kind=0x111,payload=bytes(12))]

        from els_server.domain.furniture_flow import handle as furniture_handle
        furniture_reply=furniture_handle(self,event,request_sequence)
        if furniture_reply is not None:return furniture_reply
        from els_server.domain.white_armor_flow import handle as white_armor_handle
        white_armor_reply=white_armor_handle(self,event,request_sequence)
        if white_armor_reply is not None:return white_armor_reply
        from els_server.domain.promotion_reward_flow import handle as career_box_handle
        career_box_reply=career_box_handle(self,event,request_sequence)
        if career_box_reply is not None:return career_box_reply
        from els_server.domain.cartridge_selection_box import handle as cartridge_box_handle
        cartridge_box_reply=cartridge_box_handle(self,event,request_sequence)
        if cartridge_box_reply is not None:return cartridge_box_reply
        if self.item_test and self.client_build=='dx11_260923' and event.event_id==0x202 and kind==0x559:

            from els_server.protocol.ice_messages import preview_request,preview_ack

            from els_server.domain.cubes import catalog as fixed_cubes

            self.fixed_cube_preview_template=None

            self.ice_preview_ready=False

            try:cube_request=preview_request(event.payload)

            except ValueError as error:
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)
                return [preview_ack(-1,0)]

            if cube_request.template in fixed_cubes():

                row=fixed_cubes()[cube_request.template]
                portable=row.get('guild_agit_portable',False)
                if self.role!='game' or not(self.phase=='town_ready' or self.phase=='guild_agit_ready' and (cube_request.template==400265 or portable)):return [preview_ack(-1,cube_request.template)]

                try:

                    if (not row.get('retained_local_box')and cube_request.keys not in ((),(0,))) or cube_request.flag1 not in (0,1) or cube_request.flag2 not in (0,1):raise ValueError('Fixed cube preview mode')

                    if cube_request.template==400265:
                        from els_server.domain.guild_system_flow import capture as pouch_capture,_envelope as pouch_envelope
                        pouch_envelope(self,event,request_sequence);pouch_capture(self)
                    elif portable and self.phase=='guild_agit_ready':
                        from els_server.domain.guild_system_flow import _envelope
                        from els_server.domain.social_lobby import room_authority
                        _envelope(self,event,request_sequence)
                        room_authority(self)
                    from els_server.domain.job_reward_boxes import BOXES as job_boxes
                    if cube_request.template in job_boxes or row.get('owned_reward_box') or row.get('mentor_box') or row.get('relationship_box') or row.get('wedding_gift_box') or row.get('pet_trainer_box') or row.get('retained_fixed_box'):
                        from els_server.domain.tenebros_capacity_flow import selected
                        if(event.performers not in((),(0,))or event.uid!=2**64-1 or event.target_uid!=2**64-1 or event.payload_mode!=0):raise ValueError('Job box preview envelope')
                        selected(self)

                    if cube_request.template==715036:
                        from els_server.domain.wardrobe_ticket_box import require_session_context
                        require_session_context(self,event,request_sequence)

                    if cube_request.template==168889:
                        from els_server.domain.equipment_chip_flow import current_lease
                        if self.account.store is None or self.account.store.uid!=self.account.uid or not current_lease(self):raise ValueError('Growing kit preview lease')

                    from els_server.domain.item_expiration import require_current

                    candidates=(i for i in self.account.get_inventory_snapshot()['items']if i['template']==cube_request.template and i['group']==row.get('group',4))
                    if row.get('retained_fixed_box'):
                        from els_server.domain.item_expiration import expired
                        from els_server.domain.item_locks import locked
                        candidates=(i for i in candidates if not expired(i)and not locked(i)and not i.get('sealed',False))
                    item=next(candidates,None)

                    if item is None:raise ValueError('Missing fixed cube')

                    require_current(item)
                    if row.get('retained_fixed_box'):
                        from els_server.domain.retained_box_openings import require_usable
                        from els_server.domain.item_locks import require_unlocked
                        require_unlocked(item);require_usable(cube_request.template,dict(self.account.character_identity(),active_unit=cube_request.flag2),item)
                    if cube_request.template in job_boxes or row.get('owned_reward_box') or row.get('mentor_box') or row.get('wedding_gift_box') or row.get('pet_trainer_box'):
                        from els_server.domain.item_locks import require_unlocked
                        require_unlocked(item)
                    from els_server.domain.regional_boss_cubes_legacy import BOXES as legacy_boxes,pool_for
                    if cube_request.template in legacy_boxes:
                        from els_server.domain.item_locks import require_unlocked
                        require_unlocked(item)
                        role=self.account.character()
                        row=pool_for(row,role['unit_type'],role['unit_class'])

                except ValueError as error:
                    from els_server.diagnostic_evidence import record_rejection
                    record_rejection(error)
                    return [preview_ack(-1,cube_request.template)]

                self.fixed_cube_preview_template=cube_request.template
                if row.get('retained_role_box'):
                    from els_server.domain.retained_box_openings import outputs_for,preview_outputs
                    try:
                        identity=dict(self.account.character_identity(),active_unit=cube_request.flag2)
                        entries=preview_outputs(cube_request.template,identity,cube_request.keys)if row.get('retained_local_box')else outputs_for(cube_request.template,identity)
                        row=dict(row,entries=entries)
                    except ValueError as error:
                        from els_server.diagnostic_evidence import record_rejection
                        record_rejection(error)
                        self.fixed_cube_preview_template=None
                        return [preview_ack(-1,cube_request.template)]
                elif row.get('abyss_campaign_box'):
                    from els_server.domain.abyss_weapon_2026 import preview
                    row=dict(row,entries=preview(cube_request.template,self.account.character_identity()['unit_class']))
                elif row.get('wedding_gift_box'):
                    from els_server.domain.wedding_gifts import outputs_for
                    try:row=dict(row,entries=outputs_for(cube_request.template,self.account.character_identity(),cube_request.flag2))
                    except ValueError as error:
                        from els_server.diagnostic_evidence import record_rejection
                        record_rejection(error)
                        self.fixed_cube_preview_template=None
                        return [preview_ack(1,cube_request.template)]
                elif row.get('owned_reward_box'):
                    from els_server.domain.owned_reward_boxes import outputs_for
                    try:row=dict(row,entries=outputs_for(cube_request.template,self.account.character()))
                    except ValueError as error:
                        from els_server.diagnostic_evidence import record_rejection
                        record_rejection(error)
                        self.fixed_cube_preview_template=None
                        return [preview_ack(1,cube_request.template)]
                elif row.get('growth_guide'):
                    from els_server.domain.growth_guide_boxes import outputs_for
                    try:row=dict(row,entries=outputs_for(cube_request.template,self.account.character()))
                    except ValueError as error:
                        from els_server.diagnostic_evidence import record_rejection
                        record_rejection(error)
                        self.fixed_cube_preview_template=None
                        return [preview_ack(-1,cube_request.template)]
                elif row.get('growing_adventure_kit'):
                    from els_server.domain.growing_adventure_kit import outputs_for
                    try:row=dict(row,entries=outputs_for(self.account.character()['unit_class']))
                    except ValueError as error:
                        from els_server.diagnostic_evidence import record_rejection
                        record_rejection(error)
                        self.fixed_cube_preview_template=None
                        return [preview_ack(-1,cube_request.template)]
                elif row.get('participation_gear'):
                    from els_server.domain.boosting_2026_participation_gear import preview
                    row=dict(row,entries=preview(row,self.account.character()['unit_class']))
                elif row.get('modern_ice_box'):
                    from els_server.domain.modern_ice import preview
                    try:row=dict(row,entries=preview(cube_request.template,self.account.character(),cube_request.flag1))
                    except ValueError as error:
                        from els_server.diagnostic_evidence import record_rejection
                        record_rejection(error)
                        self.fixed_cube_preview_template=None
                        return [preview_ack(-1,cube_request.template)]
                elif row.get('role_fashion90'):
                    from els_server.domain.boosting_2026_fashion_rewards import preview
                    row=dict(row,entries=preview(cube_request.template,self.account.character(),cube_request.flag2))

                self.ice_preview_ready=False

                return [preview_ack(0,cube_request.template,selection_count=row['selection_count'],entries=tuple((e['template'],0,e['quantity']) for e in row['entries']))]

            if not self.ice_test:return [preview_ack(-1,cube_request.template)]

        if self.item_test and self.client_build=='dx11_260923' and event.event_id==0x202 and kind==0x196:

            from els_server.storage.fixed_cubes import open_cube

            from els_server.protocol.cube_messages import result as cube_result

            from els_server.protocol.ice_messages import use_request

            from els_server.domain.cubes import catalog as fixed_cubes

            from els_server.domain.regional_boss_cubes_legacy import BOXES as legacy_cube_boxes
            try:cube_use=use_request(event.payload)

            except ValueError as error:
                from els_server.diagnostic_evidence import record_rejection
                record_rejection(error)
                return cube_result(self.account.get_reward_balances()['ed'],code=-1)

            cube_item=next(iter(self.account.get_inventory_snapshot(item_uid=cube_use.uid)['items']),None)

            cube_template=cube_item['template'] if cube_item and cube_item['template'] in fixed_cubes() else self.fixed_cube_operations.get((self.account.uid,request_sequence),self.fixed_cube_preview_template)

            if cube_template is not None:

                if cube_template==715036:
                    from els_server.domain.wardrobe_ticket_box import require_session_context
                    try:require_session_context(self,event,request_sequence)
                    except ValueError as error:
                        from els_server.diagnostic_evidence import record_rejection
                        record_rejection(error)
                        return cube_result(self.account.get_reward_balances()['ed'],code=-1)

                if cube_template==168889:
                    from els_server.domain.equipment_chip_flow import current_lease
                    if self.account.store is None or self.account.store.uid!=self.account.uid or not current_lease(self):return cube_result(0,code=-1)

                portable=fixed_cubes()[cube_template].get('guild_agit_portable',False)
                if self.role!='game' or not(self.phase=='town_ready' or self.phase=='guild_agit_ready' and (cube_template==400265 or portable)) or type(request_sequence) is not int or not 1<=request_sequence<2**32:

                    return cube_result(self.account.get_reward_balances()['ed'],code=-1)

                operation=self.shop_session_id+':'+str(self.account.uid)+':'+str(request_sequence)

                try:
                    if cube_template==400265:
                        from els_server.domain.guild_system_flow import capture as pouch_capture,_envelope as pouch_envelope
                        pouch_envelope(self,event,request_sequence);_,pouch_guard=pouch_capture(self)
                        answer=open_cube(self.account.store.path,self.account.uid,cube_template,event.payload,operation,account_id=self.account.account_id,prepare=pouch_guard)
                    elif portable and self.phase=='guild_agit_ready':
                        from els_server.domain.guild_system_flow import _envelope
                        from els_server.domain.social_lobby import room_authority
                        _envelope(self,event,request_sequence)
                        validate,guard=room_authority(self)
                        def prepare(db):
                            validate()
                            guard(db)
                        answer=open_cube(self.account.store.path,self.account.uid,cube_template,event.payload,operation,
                                         account_id=self.account.account_id,prepare=prepare)
                    elif cube_template==715036:
                        require_session_context(self,event,request_sequence)
                        answer=open_cube(self.account.store.path,self.account.uid,cube_template,event.payload,operation,account_id=self.account.account_id)
                    elif cube_template in (723612,723673,723680):
                        from els_server.domain.tenebros_capacity_flow import selected
                        if (event.performers not in ((),(0,)) or event.uid!=event.target_uid or event.uid!=2**64-1 or event.payload_mode!=0):raise ValueError('Owned growth cube envelope')
                        gear_path,gear_owner,gear_account,gear_prepare=selected(self)
                        answer=open_cube(gear_path,gear_owner,cube_template,event.payload,operation,account_id=gear_account,prepare=gear_prepare)
                    elif fixed_cubes()[cube_template].get('retained_fixed_box') or fixed_cubes()[cube_template].get('pet_trainer_box') or fixed_cubes()[cube_template].get('wedding_gift_box') or fixed_cubes()[cube_template].get('relationship_box') or fixed_cubes()[cube_template].get('mentor_box') or fixed_cubes()[cube_template].get('modern_ice_box') or fixed_cubes()[cube_template].get('owned_reward_box') or fixed_cubes()[cube_template].get('quick_start_box') or cube_template in (300645,300646,300647,300648):
                        from els_server.domain.tenebros_capacity_flow import selected
                        if(event.performers not in((),(0,))or event.uid!=2**64-1 or event.target_uid!=2**64-1 or event.payload_mode!=0):raise ValueError('Job box use envelope')
                        box_path,box_owner,box_account,box_prepare=selected(self)
                        answer=open_cube(box_path,box_owner,cube_template,event.payload,operation,account_id=box_account,prepare=box_prepare)
                    elif cube_template in legacy_cube_boxes or fixed_cubes()[cube_template].get('pet_expedition') or fixed_cubes()[cube_template].get('secret_fragment_box') or fixed_cubes()[cube_template].get('abyss_campaign_box'):
                        from els_server.domain.tenebros_capacity_flow import selected
                        if (event.performers not in ((),(0,)) or event.uid!=2**64-1
                            or event.target_uid!=2**64-1 or event.payload_mode!=0):
                            raise ValueError('Regional cube native envelope')
                        box_path,box_owner,box_account,box_prepare=selected(self)
                        answer=open_cube(box_path,box_owner,cube_template,event.payload,operation,
                                         account_id=box_account,prepare=box_prepare)
                    else:answer=open_cube(self.account.store.path,self.account.uid,cube_template,event.payload,operation)

                except ValueError as error:
                    from els_server.diagnostic_evidence import record_rejection
                    record_rejection(error)
                    return cube_result(self.account.get_reward_balances()['ed'],code=-1)

                self.fixed_cube_operations[(self.account.uid,request_sequence)]=cube_template

                return answer

        if self.item_test and self.client_build=='dx11_260923' and event.event_id==0x202 and kind==0x196 and not self.ice_test:

            from els_server.protocol.cube_messages import result as cube_result

            return cube_result(self.account.get_reward_balances()['ed'],code=-1)

        if self.ice_test and event.event_id==0x202 and kind==0x559:

            from els_server.protocol.ice_messages import preview_request,preview_ack

            if self.role!='game' or self.phase!='town_ready':return []

            try:

                request=preview_request(event.payload)

                from els_server.domain.ice_rules import role_pools

                pools=role_pools((self.account.character_identity() or {'unit_type':1})['unit_type'])

                if request.template not in pools or request.keys!=(0,):raise ValueError('Unsupported ice preview for this character')

                if not self.account.inventory_store.contains(request.template,group=4):raise ValueError('Missing ice consumable')

            except ValueError:return [preview_ack(-1,0)]

            self.ice_preview_ready=True

            # Legacy random-item UI rejects a successful but empty preview as

            # "This character cannot use this item" (2271D30 -> 227217A).

            # 22977C0 consumes template, duration and quantity per 12-byte row.

            # Display the same role-filtered pool that the transaction draws from.

            from els_server.domain.modern_ice import machines
            extra=[]
            if request.template in machines():
                from els_server.domain.tenebros_capacity_flow import selected
                from els_server.storage.modern_ice import snapshot
                try:
                    path,owner,account_id,prepare=selected(self)
                    extra=snapshot(path,owner,account_id,prepare,initial=True)
                except ValueError:
                    self.ice_preview_ready=False
                    return [preview_ack(-1,request.template)]
            return [preview_ack(0,request.template,entries=tuple((template,0,1) for template,_ in pools[request.template]))]+extra

        if self.ice_test and event.event_id==0x202 and kind==0x196:

            from els_server.protocol.ice_messages import result_ack

            from els_server.storage.ice_state import draw
            from els_server.storage.modern_ice import IceBagError

            if self.role!='game' or self.phase!='town_ready' or not self.ice_preview_ready:return [result_ack(-1,[],0)]

            if type(request_sequence) is not int or not 1<=request_sequence<2**32:return [result_ack(-1,[],0)]

            try:
                if(event.performers not in((),(0,))or event.uid!=2**64-1 or event.target_uid!=2**64-1 or event.payload_mode!=0):raise ValueError('Ice draw native envelope')
                from els_server.domain.tenebros_capacity_flow import selected
                path,owner,account_id,prepare=selected(self)
                replies=draw(path,event.payload,self.shop_session_id+':'+str(request_sequence),uid=owner,account_id=account_id,prepare=prepare,with_state=True)

            except IceBagError as error:return [result_ack(error.code,[],0)]
            except ValueError:return [result_ack(-1,[],0)]

            return replies

        if kind==0x233:

            # Observed native exit request also occurs before 0x225/0x227.

            # Completed requests cannot bypass the current-phase boundary.

            allowed=self.phase=='channels_ready' or (self.enter_town and self.phase in ('initialization_confirmed','map_loading','square_accepted')) or (self.phase=='closing' and kind in self.completed)

            if event.event_id!=0x202 or event.payload or self.role!='game' or not allowed:

                raise SessionOrderError(f'Request {kind:#x} outside phase {self.phase} or invalid exit payload')

            self.pending_map=None;self.shop_available_pending=False

            self.phase='closing';self.completed.add(kind)

            return self.responses(kind)

        rules={0x1a:('new','game_connected'),0x1e:('game_connected','game_authenticated'),

               0x35:('game_authenticated','port_ready'),0x1ef:('port_ready','session_ready'),

               0x39:('session_ready','terms_ready'),0x485:('terms_ready','characters_ready'),

               0x490:('characters_ready','channels_ready')}

        if self.enter_town:

            rules.update({0x28:('characters_ready','player_initialized'),

                          0x6e9:('player_initialized','skill_ui_ready'),

                          0x5bf:('skill_ui_ready','initialization_confirmed'),

                          0x32:('initialization_confirmed','map_loading'),

                          0x225:('map_loading','square_accepted'),

                          0x227:('square_accepted','town_ready')})

        if kind in rules:

            before,after=rules[kind]

            # Client keeps the accepted terms flag across a channel reconnect.

            if kind==0x485 and self.phase=='session_ready' and self.account.has_terms():before='session_ready'

            # The native client can cancel after initialization or square acceptance,
            # before sending scene-ready. Reuse the normal selection teardown.
            returning_to_selection=self.enter_town and kind==0x490 and self.phase in ('initialization_confirmed','square_accepted','town_ready')

            if returning_to_selection:before=self.phase

            if kind==0x490 and self.phase=='closing' and 0x233 in self.completed:before='closing'

            if kind==0x28 and self.phase=='channels_ready':before='channels_ready'

            if kind==0x485 and self.phase=='channels_ready':before='channels_ready'

            if event.event_id!=0x202 or (self.phase!=before and kind not in self.completed):

                raise SessionOrderError(f'Request {kind:#x} outside phase {self.phase}')

            if kind==0x225 and self.phase not in ['map_loading','town_ready','square_accepted']:

                raise SessionOrderError('Town request before initialization')

            if kind==0x227 and self.phase not in ['square_accepted','town_ready']:

                raise SessionOrderError('Scene ready outside current town phase')

            if kind==0x28:

                if (event.performers!=(0,) or event.uid!=2**64-1

                        or event.target_uid!=2**64-1 or event.payload_mode!=0):

                    raise SessionOrderError('Invalid character initialization envelope')

                if self.phase not in ('characters_ready','channels_ready'):

                    # A transport retry can repeat the original initialization

                    # while loading. It cannot switch the selected identity,

                    # reset phases, or repeat companion/receipt recovery writes.

                    if (self.phase in ('player_initialized','skill_ui_ready','initialization_confirmed','map_loading')

                            and event.payload==getattr(self,'player_initialization_request',None)

                            and getattr(self,'player_initialization_reply',None) is not None):

                        return list(self.player_initialization_reply)

                    raise SessionOrderError('Character initialization outside selection or current loading')

                if len(event.payload)<8:raise SessionOrderError('Missing character UID')

                chosen_uid=struct.unpack_from('>Q',event.payload)[0]

                # Selection needs ownership and lifecycle before adopting
                # the role. The full Unit is projected for its actual reply.
                try:next_account=self.account.for_character(chosen_uid,for_selection=True)
                except ValueError as e:raise SessionOrderError(str(e)) from e
                from els_server.domain.tenebros_storage_flow import abandon as abandon_shadow
                abandon_shadow(self)
                try:self.account=next_account

                except ValueError as e:raise SessionOrderError(str(e)) from e

                self.first_story_entry=None

                if self.item_test and self.client_build=='dx11_260923':

                    from els_server.storage.item_expiration import remove_due

                    # A fresh character restore contains only surviving items;

                    # there is no old client inventory to notify at this point.

                    remove_due(self.account.store.path,self.account.uid)

                    from els_server.storage.wedding_ceremonies import maintenance as wedding_deadlines
                    wedding_deadlines(self.account.store.path,self.account.uid,self.account.account_id)

                    self.expiration_checked=None
                    self.luciel_dungeon_hp_source=None;self.luciel_dungeon_hp_max=None

                    from els_server.storage.career_purchase_recovery import recover

                    from els_server.storage.career_shop import notifications as career_notifications

                    def prepare_recovery():
                        character=self.account.character();location=self.account.get_location()
                        return lambda db,before,after,replayed:career_notifications(
                            db,self.account.uid,character,location,before,after,replayed)

                    self.career_purchase_recovery=recover(self.account.store.path,self.account.uid,self.account.account_id,

                        prepare_before_writer=prepare_recovery)

                self.completed.difference_update((0x28,0x6e9,0x5bf,0x32,0x225,0x227))
                self.cartridge_sync_key=None
                self.ed_catalog_loaded=False;self.ice_preview_ready=False

                self.fixed_cube_preview_template=None;self.fixed_cube_operations.clear();self.npc_history_id=str(uuid.uuid4())

                self.shop_available_pending=False

                from els_server.domain.fishing_attempt import initialize_login as initialize_life, login_projection_version
                version=login_projection_version(self)
                saved=self.account.get_inventory_snapshot(include_temporary=self.client_build=='dx11_260923') if self.item_test else None

                from els_server.domain.quest_flow import initialization as quest_initialization
                from els_server.domain.first_story_entry import pending_tutorial

                initial_health_max=100

                character=self.account.character()

                if (self.enter_dungeon and character['unit_type']==10 and character['level']==1

                        and self.account.get_reward_balances()['experience']==0):

                    from els_server.domain.character_stats import combat_values

                    initial_health_max=math.ceil(combat_values(character,saved['items'] if saved else None)[0])

                if self.enter_dungeon and character['unit_type']==10 and character['level']>1:
                    # Current2F restores absolute LuCiel HP; reuse the existing
                    # HP aggregate while native equipment/passive code stays intact.
                    from els_server.domain.character_stats import combat_values
                    initial_health_max=math.ceil(combat_values(character,saved['items'] if saved else None)[0])
                from els_server.protocol.social_settings_messages import DEFAULT as default_social_settings
                from els_server.protocol.stat_favorites_messages import DEFAULT as default_stat_favorites
                from els_server.domain.circuit_dismantle_settings import DEFAULT as default_dismantle_settings
                social_settings,stat_favorites=default_social_settings,default_stat_favorites
                circuit_dismantle_settings=default_dismantle_settings
                profession_changes_remaining=0
                hunter_count=None
                if self.account.characters is not None:
                    from els_server.domain.stat_favorites import snapshot as stat_favorite_snapshot
                    from els_server.domain.circuit_dismantle_settings import snapshot as dismantle_settings_snapshot
                    from els_server.storage.social_settings import snapshot as social_settings_snapshot
                    from els_server.storage.read_scope import snapshot_connection
                    with snapshot_connection(self.account.store.path) as db:
                        db.execute('BEGIN')
                        social_settings=social_settings_snapshot(db,self.account.uid,self.account.account_id)
                        stat_favorites=stat_favorite_snapshot(db,self.account.uid)
                        circuit_dismantle_settings=dismantle_settings_snapshot(db,self.account.account_id)
                        if self.item_test and self.client_build=='dx11_260923' and character['level']>=40:
                            from els_server.storage.profession_switch import remaining_ed_changes
                            profession_changes_remaining=remaining_ed_changes(db,self.account.uid,self.account.account_id)
                            if (character.get('profession') or {}).get('profession')==1:
                                from time import time
                                from els_server.domain.hunter_chest_rules import week
                                from els_server.storage.hunter_chest import weekly_used
                                hunter_count=weekly_used(db,self.account.uid,week(time()))

                from els_server.protocol.local_messages import prepare_player_initialization,player_initialization_from_parts
                location=self.account.get_location()
                enter_dungeon=self.enter_dungeon
                prepared=prepare_player_initialization(location,initialize_attributes=enter_dungeon,
                    economy=saved['balances'] if saved else self.account.get_reward_balances() if self.reward_test else None,
                    items=saved['items'] if saved else None,character=character,restore_equipped=enter_dungeon,
                    temporary_items=saved.get('temporary_items',()) if saved else ())
                initial=(location,saved,character,enter_dungeon)
                answer=[player_initialization_from_parts(prepared),skill_slots_initialization(self.account.get_skills(),self.account.uid,character),quest_initialization(self)]+optional_player_initializations(initialize_health=self.enter_dungeon,uid=self.account.uid,health_max=initial_health_max,luciel_active=(character.get('luciel_active_unit',0) if character['unit_type']==10 else 0),wardrobe=character.get('wardrobe',{}),wardrobe_favorites=character.get('wardrobe_favorites',()),tutorial_pending=pending_tutorial(self),social_settings=social_settings,stat_favorites=stat_favorites,circuit_dismantle_settings=circuit_dismantle_settings,profession_changes_remaining=profession_changes_remaining)+[Event(0x201,kind=0x29,payload=i32(0))]
                if self.enter_dungeon and self.population_test and self.client_build=='dx11_260923':
                    from els_server.domain.region_quests import secret_dungeon_ids
                    # BCB670 replaces the native secret-dungeon availability list.
                    identities = secret_dungeon_ids()
                    payload = u32(len(identities)) + b''.join(i32(identity) for identity in identities)
                    answer.insert(-1, Event(0x201, kind=0x58a, payload=payload))
                if self.item_test and self.client_build=='dx11_260923':
                    from els_server.storage.wardrobe import color_initializations,point_initialization
                    answer+=color_initializations(self.account.store.path,self.account.uid,self.account.account_id)
                    answer.append(point_initialization(self.account.store.path,self.account.uid,self.account.account_id))

                if self.item_test and self.client_build=='dx11_260923':

                    from els_server.storage.quick_slots import initialization

                    answer.insert(1,initialization(self.account.store.path,self.account.uid))

                    from els_server.protocol.paid_enhancement_messages import hammer_initialization

                    answer.insert(2,hammer_initialization())

                    from els_server.storage.companion_state import snapshot as companion_snapshot

                    from els_server.protocol.companion_messages import initialization as companion_initialization

                    companion_save=companion_snapshot(self.account.store.path,self.account.uid,enter_world=True)

                    answer=[companion_initialization(companion_save) if e.kind==0x2d else e for e in answer]

                    from els_server.storage.pet_support import initialization as pet_automatic_initialization

                    answer.append(pet_automatic_initialization(self.account.store.path,self.account.uid))
                    from els_server.storage.housing_pets import initialization as housing_pet_initialization
                    answer.append(housing_pet_initialization(self.account.store.path,self.account.uid,self.account.account_id))

                # Keyboard maps are saved per character; the pre-selection

                # roster map belongs to the account's original root identity.

                answer.insert(1,key_bindings_initialization(self.account.get_bindings()))

                answer=initialize_life(self,answer,previous=(initial,prepared),version=version)
                from els_server.domain.pet_expedition_flow import initialize_login as initialize_expedition
                answer=initialize_expedition(self,answer)
                if self.ice_test:
                    from els_server.domain.modern_ice_flow import restore as restore_modern_ice
                    answer+=restore_modern_ice(self)
                from els_server.domain.tenebros_storage_flow import initialize_login as initialize_shadow_storage
                answer=initialize_shadow_storage(self,answer)
                if hunter_count is not None:
                    from els_server.protocol.profession_switch_messages import hunter_week_status
                    answer.append(hunter_week_status(hunter_count))
                self.player_initialization_request=bytes(event.payload)

                self.player_initialization_reply=tuple(answer)

            elif kind==0x6e9:answer=[Event(0x201,kind=0x6ea,payload=encode_layout(self.account.get_layout()))]

            elif kind==0x5bf:
                # DX11 13E4030 writes two i32 cursors. The current 2A restore
                # sends the complete inventory map; no split rows remain.
                # 138ECC0 consumes result/current/total, then sends 32 only
                # when current == total. Reject invented continuation cursors
                # instead of advancing initialization on malformed input.
                if self.client_build=='dx11_260923' and event.payload!=bytes(8):
                    cursors=struct.unpack('>ii',event.payload)if len(event.payload)==8 else None
                    raise SessionOrderError(f'Invalid inventory split cursors (length={len(event.payload)}, cursors={cursors})')
                answer=[Event(0x201,kind=0x5c0,payload=i32(0)*3)]

            # 138F0E0: local DX11 has no inventory PIN configured; the ACK

            # must mark access ready. False enters 1C7 verification forever

            # instead of continuing to the original first tutorial request.

            elif kind==0x32:answer=[Event(0x201,kind=0x33,payload=i32(0)+bytes([self.client_build=='dx11_260923']))]

            elif kind==0x225:

                if len(event.payload)!=5:raise SessionOrderError('Invalid local town entry')

                # Original NPC15048 confirmation calls B934A0(20010) and sends
                # 225(20010,1). This finite Lithia departure is separate from
                # ordinary town travel; it neither debits58C nor clears a task.
                native_lithia_exit=False
                if (event.payload==i32(20010)+b'\x01'
                    and self.client_build=='dx11_260923' and self.enter_town and self.enter_dungeon
                    and self.role=='game' and self.phase in ('town_ready','square_accepted')
                    and event.performers==(0,) and event.uid==event.target_uid==2**64-1 and event.payload_mode==0
                    and type(request_sequence) is int and 1<=request_sequence<2**32
                    and self.account.characters is not None and self.account.store is not None
                    and TOWN_SCENES.get(20014)==1106 and self.active_map==20014
                    and self.account.get_location()['map']==20014
                    and not self.dungeon_return_pending and self.town_warp_transition is None):
                    from contextlib import closing
                    import sqlite3
                    from els_server.storage.seal_quests import load_character,completed_ids
                    with closing(sqlite3.connect(self.account.store.path,timeout=10)) as db:
                        db.execute('BEGIN')
                        character=load_character(db,self.account.uid,self.account.account_id)
                        native_lithia_exit=(character['unit_type']==15 and character['level']==99
                            and db.execute('SELECT town FROM location WHERE uid=?',(self.account.uid,)).fetchone()==(20014,)
                            and 28690 in completed_ids(db,self.account.uid)
                            and db.execute('SELECT 1 FROM character_quests WHERE owner=? AND quest=28700',(self.account.uid,)).fetchone() is not None)


                from els_server.domain.town_travel_flow import authorize_native_warp_entry, authorize_festival_entry, authorize_festival_return
                native_committed_warp=authorize_native_warp_entry(self,event,request_sequence)
                native_festival_entry=authorize_festival_entry(self,event,request_sequence)
                native_festival_return=authorize_festival_return(self,event,request_sequence)
                from els_server.domain.quick_start_flow import authorize_town_entry
                native_quick_start_entry=authorize_town_entry(self,event,request_sequence)
                if event.payload[4]!=0:

                    # B934A0's explicit native default-position branch sends

                    # 225(town, 1). Only the witnessed Noah source-clear return

                    # may use it; ordinary entry and other callers keep flag 0.

                    story=getattr(self,'first_story_entry',None)

                    character=self.account.character()

                    native_noah_return=(

                        event.payload==i32(20012)+b'\x01'

                        and self.client_build=='dx11_260923' and self.enter_dungeon

                        and self.phase in ('map_loading','square_accepted')

                        and event.performers==(0,) and event.uid==event.target_uid==2**64-1

                        and event.payload_mode==0 and self.dungeon_return_pending and self.clear_notified

                        and story is not None and story.get('map')==34570

                        and story.get('started') is True and story.get('returned') is True

                        and story.get('run') is not None and self.dungeon_run is story['run']

                        and character is not None and character['unit_type']==14 and character['level']==1

                        and self.account.get_reward_balances()['experience']==0)

                    if not (native_noah_return or native_lithia_exit or native_committed_warp or native_quick_start_entry or native_festival_entry or native_festival_return):
                        refused=struct.unpack_from('>i',event.payload)[0]
                        if (self.client_build!='dx11_260923' or event.payload[4]!=1 or refused not in TOWN_SCENES
                            or event.performers!=(0,) or event.uid!=event.target_uid or event.uid!=2**64-1
                            or event.payload_mode!=0):raise SessionOrderError('Invalid local town entry')
                        return [Event(0x201,kind=0x226,payload=i32(515)+i32(refused)+i32(0)*3)]

                requested=struct.unpack_from('>i',event.payload)[0]
                if requested==1011 and not (native_committed_warp or native_festival_return or _mainline1011_entry(self,event,request_sequence)):
                    return [Event(0x201,kind=0x226,payload=i32(515)+i32(requested)+i32(0)*3)]
                # Current ordinary portals20010/608 and1010/1703 reach1009.
                # Native MapData requires99+26640 for all current1..15 types;
                # FindVillage22375 is counted after arrival, not an entry gate.
                native_varnimyr_rest=requested==1009 and (native_festival_return or native_committed_warp)
                if requested==1009 and not native_varnimyr_rest:
                    if (event.payload==i32(1009)+b'\x00'
                        and self.client_build=='dx11_260923' and self.enter_town
                        and self.role=='game' and self.phase in ('map_loading','town_ready','square_accepted')
                        and event.performers==(0,) and event.uid==event.target_uid==2**64-1 and event.payload_mode==0
                        and type(request_sequence) is int and 1<=request_sequence<2**32
                        and self.account.characters is not None and self.account.store is not None
                        and TOWN_SCENES.get(1009)==851 and getattr(self,'town_warp_transition',None) is None):
                        from contextlib import closing
                        import sqlite3
                        from els_server.storage.seal_quests import load_character,completed_ids
                        from els_server.domain.town_travel_flow import _ordinary_actor
                        with closing(sqlite3.connect(self.account.store.path,timeout=10)) as db:
                            db.execute('BEGIN')
                            character=load_character(db,self.account.uid,self.account.account_id)
                            saved=db.execute('SELECT town FROM location WHERE uid=?',(self.account.uid,)).fetchone()
                            bound=bool(_ordinary_actor(self) and saved is not None
                                and self.account.get_location()['map']==saved[0]
                                and getattr(self,'pending_map',None) in (None,saved[0],1009))
                            source=bool(bound and saved in ((20010,),(1010,)) and self.active_map==saved[0]
                                and self.phase in ('town_ready','square_accepted') and not self.dungeon_return_pending)
                            restore=bool(bound and saved==(1009,) and self.active_map in (None,1009))
                            native_varnimyr_rest=(character['unit_type'] in range(1,16) and character['level']==99
                                and 26640 in completed_ids(db,self.account.uid) and (source or restore))
                    if not native_varnimyr_rest:
                        return [Event(0x201,kind=0x226,payload=i32(515)+i32(requested)+i32(0)*3)]

                warp=getattr(self,'town_warp_transition',None)

                if warp is not None and (requested!=warp['destination'] or event.payload[4]!=0 and not native_committed_warp):raise SessionOrderError('Town entry differs from committed warp')

                if requested==1012 and not native_festival_return:
                    from els_server.domain.town_travel_flow import authorize_village1012_entry
                    if not authorize_village1012_entry(self,event,request_sequence):
                        return [Event(0x201,kind=0x226,payload=i32(515)+i32(requested)+i32(0)*3)]
                if requested not in TOWN_SCENES:

                    return [Event(0x201,kind=0x226,payload=i32(515)+i32(requested)+i32(0)*3)]

                # A changed destination still needs the current native town
                # gates. 225 is also used by ordinary scene transitions, so
                # it is not proof of58C travel and does not debit a warp fee.
                # Preserve saved-town login/returns and the bound58C check.
                if self.account.characters is not None and not native_lithia_exit and not native_varnimyr_rest and requested!=self.account.get_location()['map']:
                    from contextlib import closing
                    import sqlite3
                    from els_server.storage.seal_quests import load_character,completed_ids
                    from els_server.domain.town_travel import require_destination,entry_failure_payload
                    try:
                        with closing(sqlite3.connect(self.account.store.path,timeout=10)) as db:
                            db.execute('BEGIN')
                            character=load_character(db,self.account.uid,self.account.account_id)
                            records={r[0] for r in db.execute('SELECT map_id FROM dungeon_records WHERE uid=?',(self.account.uid,))}
                            require_destination(requested,character,completed_ids(db,self.account.uid),records)
                    except ValueError as error:
                        return [Event(0x201,kind=0x226,payload=entry_failure_payload(error))]

                # 0xb78c10 consumes five int32 fields. The requested map is

                # already selected in the native stage manager before this ACK.

                self.pending_map=requested

                self._housing_town_arrival = ((self.account, self.shop_session_id, requested)
                                              if native_house_exit else None)

                if not self.dungeon_return_pending:self.inventory_town_sync_sent=False

                answer=[Event(0x201,kind=0x226,payload=i32(0)+i32(requested)+i32(0)*3)]

                if restore_clear_economy:

                    answer.insert(0,self.saved_user_sync(clear_reward_only=True,repair_circuits=False))
                    self.inventory_town_sync_sent=True

            elif kind==0x227:
                from els_server.performance import clock_stage

                # 1bbac80 -> 1cee770 serializes xyz floats + byte + ushort.

                # 1bbb430 reads int result and clears the original 0x228 wait.

                if self.pending_map is None:raise SessionOrderError('Scene ready without a selected town')

                try:

                    board,progress,xyz=scene_ready_location(event.payload)

                    position_writer = None
                    if (self.phase == 'square_accepted' and not self.dungeon_return_pending
                            and self.active_map == self.pending_map
                            and getattr(self, '_housing_town_arrival', None)
                            == (self.account, self.shop_session_id, self.pending_map)):
                        # The source town is already durable. Save only the
                        # same-location coordinates through its existing buffer.
                        position_writer = getattr(self, 'position_writer', None)
                    with clock_stage('town_entry_save_location'):
                        self.account.save_location(self.pending_map,board,progress,xyz,position_writer=position_writer)

                except ValueError as e:raise SessionOrderError(str(e)) from e

                self.active_map=self.pending_map

                answer=[Event(0x201,kind=0x228,payload=i32(0))]
                from els_server.domain.festival_return_sync import ready as festival_ready
                answer.extend(festival_ready(self))

                worn=None
                if self.item_test and not self.inventory_town_sync_sent:
                    with clock_stage('town_entry_worn'):
                        worn=self.account.get_inventory_snapshot(equipped_only=True)
                    with clock_stage('town_entry_unit_reply'):
                        answer.append(self._saved_user_sync(worn,arriving=True));self.inventory_town_sync_sent=True

                if self.dungeon_return_pending or self.phase=='square_accepted'and self.clear_notified:
                    # The accepted town scene ends this encounter lease. The
                    # durable attempt/progress remain in ChallengeState.
                    self.active_challenge=None;self.challenge_clear_effect=None
                    self.challenge_deadline=None;self.requested_challenge=None
                self.dungeon_return_pending=False
                self.housing_dungeon_origin=None
                self.town_warp_transition=None

                if self.item_test and self.phase=='square_accepted':

                    # 227 proves the actor/scene is ready. Deliver the native

                    # equipment refresh immediately AFTER 228/D9, rather than

                    # waiting behind shop availability on two one-second ticks.

                    from els_server.domain.fashion_state import move_ack

                    if worn is None:
                        with clock_stage('town_entry_worn'):
                            worn=self.account.get_inventory_snapshot(equipped_only=True)
                    items=[i for i in worn['items'] if i['group']==9]

                    if items:answer.append(Event(0x201,kind=0x105,payload=move_ack([((9,i['slot']),i) for i in items])))

                if self.item_test and self.phase=='square_accepted':
                    from els_server.domain.character_custom import restored as custom_restored
                    with clock_stage('town_entry_custom'):
                        characters=self.account.characters
                        view=characters.public_custom(self.account.uid) if characters is not None else self.account.character()
                        answer.extend(custom_restored(view))
                if self.shop_test and self.phase=='square_accepted':self.shop_available_pending=True

            elif kind==0x1a:

                from els_server.protocol.local_messages import connection_ack

                answer=[connection_ack(self.port_probe_port)]

            elif kind==0x485 and self.account.characters is not None:
                from els_server.performance import clock_stage
                from els_server.storage.erp_support_quest_scope import _table_snapshot
                from els_server.storage.read_scope import snapshot_connection

                account=self.account
                with snapshot_connection(account.characters.path) as db:
                    db.execute('BEGIN')
                    with _table_snapshot(db):
                        with clock_stage('roster_character_projection'):
                            rows,selection,capacity=account.characters.selection_roster(
                                include_preferences=self.client_build=='dx11_260923',db=db)
                        with clock_stage('roster_worn_and_location'):
                            cold=[row['uid'] for row in rows if row['uid'] not in account.root.character_accounts]
                            views=account._cold_roster_views(cold,roster_db=db)
                # Legacy initialization may write. Finish the read snapshot
                # before the original fallback or live-actor projection.
                with clock_stage('roster_worn_and_location'):
                    roles=account.character_list(rows=rows,views=views)
                with clock_stage('roster_encode'):
                    answer=[character_list(self.client_build,characters=roles,selection=selection,
                        slot_capacity=capacity)]

            elif kind==0x485 and self.reward_test:answer=[character_list(self.client_build,self.account.get_reward_balances())]

            else:answer=self.responses(kind)

            if returning_to_selection:answer=[character_gate_notice()]+answer

            if self.enter_town and kind==0x485:

                # Character key maps are restored after selection (0x2A). Sending

                # the root map here arms a stale missing-key popup for another role.

                initial=[character_gate_notice()]

                if self.account.characters is None:initial.insert(0,key_bindings_initialization(self.account.get_bindings()))

                answer=initial+answer

            self.role='game'

            if kind not in self.completed or kind in [0x485,0x490,0x225,0x227]:self.phase=after

            if kind==0x227:self._housing_town_arrival=None

            self.completed.add(kind)

            if kind==0x227 and self.phase=='town_ready':
                from els_server.storage.boosting_2026_gear_scroll_policy import reconcile_selected
                from els_server.performance import clock_stage
                with clock_stage('town_entry_legacy_gear'):
                    answer+=reconcile_selected(self)
                self._npc_training_return=None

            if kind==0x39:self.account.accept_terms()

            return answer

        from els_server.domain.dungeon_native_actions import end as native_end
        native_reply=native_end(self,event,request_sequence)
        if native_reply is not None:return native_reply

        from els_server.domain.dungeon_native_actions import loaded as native_loaded
        native_reply=native_loaded(self,event,request_sequence)
        if native_reply is not None:return native_reply

        if self.enter_dungeon and self.phase in ['dungeon_loading','dungeon_active'] and event.event_id==0x202 and kind==0x91:

            # B558D0: result, echoed loading progress, uint. Native removes

            # the 0x92 wait and clears the loading flag at progress >= 100.

            if len(event.payload)!=8:return []

            progress,mode=struct.unpack('>ii',event.payload)

            if not 0<=progress<=100 or mode!=0:return []

            reply=[Event(0x201,kind=0x92,payload=i32(0)+i32(progress)+u32(0)),

                   Event(0x201,kind=0x93,payload=struct.pack('>Q',self.account.uid)+i32(progress))]

            # B55B20 consumes UID/progress. B55EE0 consumes no payload and

            # starts the native scene. One local member, one start notification.

            if progress==100 and self.phase=='dungeon_loading':

                from els_server.protocol.dungeon_messages import initial_substage

                if self.activity2026_awards is not None:self.activity2026_awards.capture(self)
                self.phase='dungeon_active'

                if self.dungeon_run is not None:

                    initial=self.dungeon_run.population_event()

                elif self.population_test:

                    from els_server.domain.dungeon_population import substage

                    initial=substage(0,hp_context=getattr(self,'_c1_hp_context',None))

                else:initial=initial_substage(self.client_build,0 if self.npc_slot_test else None,gate_test=self.gate_test)

                reply.extend([Event(0x201,kind=0x96,payload=b''),initial])

            return reply

        room_entry=(self.phase in ('guild_agit_ready','housing_ready') and kind in (0x7d4,0x37f,0x382))
        if self.enter_town and event.event_id==0x202 and (room_entry or self.phase in (
                'player_initialized','skill_ui_ready','initialization_confirmed','map_loading','square_accepted','town_ready')):

            if self.enter_dungeon and (room_entry or self.phase=='town_ready') and kind==0x7d4:

                from els_server.domain.raid_native_power import admission_request
                try:entry_payload,power_witness=admission_request(self,event.payload,fresh=True)
                except ValueError:entry_payload,power_witness=b'',None

                from els_server.protocol.dungeon_messages import SUPPORTED_DUNGEON

                from els_server.domain.dungeon_routes import route_catalog

                mode,identity=struct.unpack('>ii',entry_payload) if len(entry_payload)==8 else (0,0)

                self._admission_diagnostic=(request_sequence,identity if len(entry_payload)==8 else None)

                if self.population_test and self.client_build=='dx11_260923':identity=route_catalog().entry_identity(identity)

                # 2CC06D0/3782 -> mode 2, then 2D7DE20 selects 37F for

                # DCC_SINGLE_DUNGEON. Mode 2 on ordinary maps is matching,

                # which this single-player path must not admit.

                from els_server.game_data import client_data

                internal=str(identity) in route_catalog()._data.get('internal_routes',{})

                from els_server.domain.challenge_flow import allowed as challenge_allowed

                challenge=challenge_allowed(self,identity) if internal else None

                supported=route_catalog().supports(identity) or internal and challenge is not None

                single=supported and 1 in client_data().dungeon(identity).get('DUNGEON_CHECK_CONDITION',{}).values()

                # 7D5's second i32 chooses the original continuation mode.

                # Ordinary matching uses the existing local solo flow; native

                # single-only maps retain mode 2 and their 37F continuation.

                admitted_mode=1 if mode==2 and not single and self.population_test and self.client_build=='dx11_260923' else mode

                from els_server.protocol.dungeon_errors import DUNGEON_CLOSED,INVALID_DUNGEON_MODE,ENTRY_REQUIREMENTS_NOT_MET

                result=INVALID_DUNGEON_MODE if not (admitted_mode==1 or admitted_mode==2 and single) else DUNGEON_CLOSED

                valid=(admitted_mode==1 or admitted_mode==2 and single) and (identity==SUPPORTED_DUNGEON or

                    self.population_test and self.client_build=='dx11_260923' and supported)

                if valid:

                    from els_server.domain.region_quests import account_dungeon_allowed

                    from els_server.domain.dungeon_requests import entry_inventory_result
                    inventory_result=entry_inventory_result(self) if account_dungeon_allowed(self.account,identity) else ENTRY_REQUIREMENTS_NOT_MET
                    valid=inventory_result==0

                    from els_server.domain.raid_party import entry_size
                    if not internal and valid:valid=entry_size(self,identity)

                    from els_server.domain.raid_native_power import allowed as native_power_allowed
                    if valid:valid=native_power_allowed(self,identity,witness=power_witness)

                    result=inventory_result or ENTRY_REQUIREMENTS_NOT_MET

                from els_server.domain.event_dungeons import is_reviewed

                if valid and is_reviewed(identity):

                    from els_server.domain.event_admission import eligible

                    valid=admitted_mode==2 and eligible(self.account,identity)

                if valid and identity in (35100,35360):
                    from els_server.domain.native_ticket_rules import enabled as ticket_enabled
                    from els_server.domain.native_ticket_admission import eligible as ticket_eligible
                    valid=admitted_mode==1 and ticket_enabled() and ticket_eligible(self.account,identity)

                from els_server.domain.daily_ticket_rules import MAPS as daily_ticket_maps
                if valid and identity in daily_ticket_maps:
                    from els_server.domain.daily_ticket_rules import enabled as aurora_enabled
                    from els_server.domain.aurora_admission import eligible as aurora_eligible
                    valid=admitted_mode==1 and aurora_enabled(identity) and aurora_eligible(self.account,identity)

                extra=[]

                if valid and room_entry:
                    from els_server.domain.dungeon_requests import entry_authorized
                    valid=entry_authorized(self)

                if valid and not internal:

                    from els_server.domain.challenge_flow import ordinary_entry

                    valid,extra=ordinary_entry(self)

                if valid:
                    from els_server.domain.normal_fatigue_flow import admission_result as fatigue_result
                    result=fatigue_result(self,identity)
                    valid=result==0

                self.dungeon_requested=valid

                self.requested_dungeon_id=identity if valid else None

                self.requested_dungeon_mode=admitted_mode if valid else None

                self.requested_challenge=challenge if valid else None

                return extra+[Event(0x201,kind=0x7d5,payload=i32(0 if valid else result)+i32(admitted_mode))]

            if self.enter_dungeon and (room_entry or self.phase=='town_ready') and kind in (0x37f,0x382):

                from els_server.protocol.dungeon_messages import SUPPORTED_DUNGEON,dungeon_start

                # Current 2E09A80 -> 2E0DE00 -> virtualized 2B48B60:

                # the native 18-byte record is

                # transformed, plus a variable opaque string inserted at a

                # variable field boundary. The map

                # comes from the already authenticated, clear 7d4 request.

                # Inner encoding/checksum remains experimental, not verified.

                from els_server.domain.raid_native_power import ordinary_single_confirmation,admission_request
                ordinary_single=kind==0x37f and ordinary_single_confirmation(self)
                henir_mode=None
                try:
                    opaque,power_witness=admission_request(self,event.payload,bind=not ordinary_single)
                    if self.requested_dungeon_id==38100:
                        from els_server.domain.henir_flow import entry as henir_entry
                        opaque,henir_mode=henir_entry(self,opaque)
                except ValueError:opaque,power_witness=b'',None

                # 2D62090 and 2D6D830 use the same 18-byte DTO and the

                # same 2E09A80 -> 2E0DE00 -> 2B48B60 writer.
                ack=0x380 if kind==0x37f else 0x383
                def admission_ack(result):
                    # Native79B330 maps -1 to empty text; preserve refusal
                    # with defined native2 (invalid player state).
                    if result==-1:result=2
                    from els_server.protocol.dungeon_messages import entry_ack
                    return entry_ack(ack,result)
                valid=self.dungeon_requested and self.requested_dungeon_mode==(2 if kind==0x37f else 1) and 23<=len(opaque)<=86 and any(struct.unpack_from('>I',opaque,o)[0]==len(opaque)-22 for o in range(19))

                group_start=getattr(self,'_prepared_party_start',None)
                if valid:
                    from els_server.domain.dungeon_retry import solo_entry_result
                    from els_server.protocol.dungeon_errors import TEMPORARY_INVENTORY_BLOCKS_ENTRY
                    if power_witness is None and group_start is not None:
                        power_witness=group_start[2]
                    result=solo_entry_result(self,self.requested_dungeon_id,getattr(self,'requested_challenge',None),
                                             power_witness=power_witness)
                    if result==TEMPORARY_INVENTORY_BLOCKS_ENTRY:return [admission_ack(result)]
                    valid=result==0

                if (valid and room_entry and group_start is None
                        and not getattr(self,'_native_group_ticket_prepare',False)):
                    from els_server.domain.dungeon_requests import entry_authorized
                    valid=entry_authorized(self)

                if not valid:return [admission_ack(-1)]

                from els_server.domain.normal_fatigue_flow import admission_result as fatigue_result
                from els_server.runtime_updates import for_dungeon
                hot_profile=for_dungeon(self.requested_dungeon_id)
                result=fatigue_result(self,self.requested_dungeon_id,hot_profile=hot_profile)
                if result:return [admission_ack(result)]

                identity=self.requested_dungeon_id

                from els_server.domain.challenge_flow import allowed as challenge_allowed

                challenge=getattr(self,'requested_challenge',None)

                if challenge is not None and challenge_allowed(self,identity)!=challenge:return [admission_ack(-1)]

                from els_server.domain.dungeon_routes import DungeonRun

                run_id=str(uuid.uuid4())

                # Compile the initial packet before changing connection state.

                from els_server.domain.dungeon_hp_c1 import prepare as prepare_hp_c1

                hp_context=prepare_hp_c1(self,event,identity,run_id,challenge)

                run=DungeonRun(identity,run_id,internal=challenge is not None,hp_context=hp_context,henir_mode=henir_mode if identity==38100 else 1) if identity!=SUPPORTED_DUNGEON else None

                from els_server.domain.event_dungeons import is_reviewed

                if is_reviewed(identity):

                    from els_server.domain.event_admission import start as start_event

                    if kind!=0x37f:return [admission_ack(-1)]

                    return start_event(self,identity,run_id,run,opaque,admission_ack)

                from els_server.domain.silver_mirror_flow import admit as mirror_admit
                try:mirror_start=mirror_admit(self,run)
                except ValueError:return [admission_ack(-1)]

                ticket_reply=None
                if identity in (35100,35360) and not getattr(self,'_native_group_ticket_prepare',False):
                    from els_server.domain.native_ticket_rules import enabled as ticket_enabled
                    if not ticket_enabled():return [admission_ack(-1)]
                    if kind!=0x382 or challenge is not None or mirror_start:return [admission_ack(-1)]
                    from els_server.domain.native_ticket_admission import start as ticket_start
                    world=getattr(getattr(self,'application',None),'world',None)
                    room=world.party_of.get(self,{}) if world else (getattr(self,'solo_challenge_party',None) or {})
                    try:
                        if hp_context is not None:hp_context.check(run)
                        inventory_before=self.account.get_inventory_snapshot()['items'] if self.item_test else None
                        ticket_reply=ticket_start(self,identity,run_id,opaque,admission_ack,inventory_before,room.get('id',10001) if room.get('solo_challenge') else 10001)
                    except ValueError:return [admission_ack(-1)]
                    if ticket_reply is None:return [admission_ack(-1)]

                from els_server.domain.daily_ticket_rules import MAPS as daily_ticket_maps
                if identity in daily_ticket_maps and not getattr(self,'_native_group_ticket_prepare',False):
                    from els_server.domain.daily_ticket_rules import enabled as aurora_enabled
                    if not aurora_enabled(identity) or kind!=0x382 or challenge is not None or mirror_start:
                        return [admission_ack(-1)]
                    from els_server.domain.aurora_admission import start as aurora_start
                    world=getattr(getattr(self,'application',None),'world',None)
                    room=world.party_of.get(self,{}) if world else (getattr(self,'solo_challenge_party',None) or {})
                    try:
                        if hp_context is not None:hp_context.check(run)
                        inventory_before=self.account.get_inventory_snapshot()['items'] if self.item_test else None
                        ticket_reply=aurora_start(self,identity,run_id,opaque,admission_ack,inventory_before,room.get('id',10001) if room.get('solo_challenge') else 10001)
                    except ValueError:return [admission_ack(-1)]
                    if ticket_reply is None:return [admission_ack(-1)]

                chaos_start=[]
                from els_server.domain.henir_chaos_flow import DUNGEON as CHAOS_DUNGEON,admit as chaos_admit
                if identity==CHAOS_DUNGEON:
                    if challenge is not None:return [admission_ack(-1)]
                    try:chaos_start=chaos_admit(self,run)
                    except (ValueError,__import__('sqlite3').Error):return [admission_ack(-1)]

                self._adopt_dungeon_start(identity,run,run_id,challenge,hp_context,hot_profile=hot_profile)

                world=getattr(getattr(self,'application',None),'world',None)

                room=world.party_of.get(self,{}) if world else (getattr(self,'solo_challenge_party',None) or {})

                if ticket_reply is not None:
                    reply=ticket_reply
                elif group_start is not None:
                    packet,member_snapshot,_=group_start
                    self._capture_luciel_dungeon_hp(*member_snapshot)
                    reply=[admission_ack(0),packet]
                else:
                    reply=[admission_ack(0),dungeon_start(self.account.get_skills(),self.account.character(),self.account.get_inventory_snapshot(equipped_only=ordinary_single)['items'] if self.item_test else None,dungeon_id=identity,room_id=room.get('id',10001) if room.get('solo_challenge') else 10001,account_id=self.account.account_id,bootstrap_port=self.port_probe_port,member_capture=self._capture_luciel_dungeon_hp,henir_mode=henir_mode,scene_id=getattr(getattr(run,'catalog',None),'hero_scene',None))]

                reply.extend(mirror_start)
                reply.extend(chaos_start)

                if challenge is not None:

                    from els_server.domain.challenge_flow import notification

                    reply.append(notification(self))

                return reply

            if kind==0x1b2:
                # B8FE10 sends only an ID; B92570 reads the 29-byte cash ACK.
                # This profile has no cash/billing source; ED is independent.
                if self.client_build=='dx11_260923' and event.payload:
                    raise SessionOrderError('Cash balance query has no request body')

                # result, legacy balance, only-type flag, type index, four cash values.

                return [Event(0x201,kind=0x1b3,payload=i32(0)+u32(0)+b'\x00'+i32(-1)+u32(0)*4)]

            if kind==0xb6f:
                # Current DX11 B6F is a CustomEvent reply, not this old query.
                if self.client_build=='dx11_260923':
                    raise SessionOrderError('Legacy auxiliary request is not valid for DX11')

                return [Event(0x201,kind=0xb70,payload=i32(0)+u32(0)*3)]

            if kind==0x231:return [Event(0x201,kind=0x232,payload=i32(0))]

        if kind==0x48d:

            if self.role!='game' or self.phase in ['new','game_connected']:raise SessionOrderError('Role metadata before game login')

            # The original48F uses only the authenticated account identifier.
            return responses(kind,self.client_build,account_id=self.account.account_id)

        # Undecoded auxiliary notices are observed but do not advance the phase.

        return []



def _mainline1011_entry(s,event,sequence):
    """Finite source1011 entry: paid warp, saved reader, or real adjacency."""
    from els_server.domain.town_travel_flow import _ordinary_actor,_ordinary_binding
    from contextlib import closing
    import sqlite3
    try:
        if (not _ordinary_actor(s) or s.role!='game' or not s.enter_town or not s.item_test
            or s.client_build!='dx11_260923' or s.account.characters is None
            or event.event_id!=0x202 or event.kind!=0x225 or event.payload!=struct.pack('>iB',1011,0)
            or event.performers!=(0,) or event.uid!=event.target_uid or event.uid!=2**64-1
            or event.payload_mode!=0 or type(sequence) is not int or not 1<=sequence<2**32
            or s.phase not in ('map_loading','square_accepted','town_ready')):
            return False
        from els_server.storage.seal_quests import load_character
        with closing(sqlite3.connect(s.account.store.path.resolve().as_uri()+'?mode=ro',uri=True,timeout=10))as db:
            db.execute('BEGIN');load_character(db,s.account.uid,s.account.account_id)
            row=db.execute('SELECT town FROM location WHERE uid=?',(s.account.uid,)).fetchone()
        if row is None or s.account.get_location()['map']!=row[0]:return False
        saved=row[0];pending=getattr(s,'town_warp_transition',None)
        if pending is not None:
            # Ordinary58C commits the paid position before225/227. Reuse that
            # exact actor/session transition rather than charging a second fee.
            return bool(saved==1011 and isinstance(pending,dict)
                and pending.get('actor_binding')==_ordinary_binding(s)
                and pending.get('destination')==1011 and isinstance(pending.get('payload'),bytes)
                and pending['payload'][:4]==struct.pack('>i',1011)
                and s.phase in ('map_loading','square_accepted') and not s.dungeon_return_pending)
        if saved==1011:
            if not s.dungeon_return_pending:
                return s.active_map in (None,1011)
            # Retain only the existing same-origin solo clear return reader.
            payload=getattr(s,'dungeon_end_payload',None)
            run=getattr(s,'reward_run_id',None)
            return bool(s.active_map==1011 and s.phase=='map_loading'
                and getattr(s,'dungeon_participants',None)==frozenset((s.account.uid,))
                and isinstance(payload,bytes) and 100<=len(payload)<=8192
                and payload[:4]==struct.pack('>i',0x72)
                and isinstance(run,str) and str(uuid.UUID(run))==run and uuid.UUID(run).version==4)
        # Same-build Village edges:20013 Start804->1011/1707;
        #1011 Start1710<->1012/1712. Existing destination gates still run below.
        return bool(saved in (20013,1012) and s.active_map==saved
            and s.phase in ('town_ready','square_accepted') and not s.dungeon_return_pending
            and getattr(s,'pending_map',None) in (None,saved,1011))
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
        return False
