"""Camilla's free training uses a client-owned room and the normal town return."""
import math
import struct
from els_server.domain.camilla_force import CAMILLA_TOWNS
from els_server.domain.housing_access_flow import capture
from els_server.domain.npc_training_combat import TrainingCombat
from els_server.domain.summons import summon_ack
from els_server.domain.town_travel_flow import _ordinary_actor
from els_server.protocol.dungeon_messages import begin_substage,end_ack,initial_part,initial_population
from els_server.protocol.npc_training_messages import acknowledgement,TRAINING_TEMPLATE
from els_server.protocol.protocol_codec import Event,encode_event
from els_server.protocol.pvp_loading_messages import progress_request,progress_ack,progress_notice

# Dungeon_Training_Free.lua, STAGE0/SUB_STAGE0/NPC_GROUP[1].
# Static index 0 is separate from the selectable targets allocated from 16.
ROOM_CONTROLLER = (0, 139)
TRAINING_REQUEST = struct.pack('>i', TRAINING_TEMPLATE)

def room_population():
    from els_server.domain.dungeon_npcs import encode_npc, resource_dto
    from els_server.domain.dungeon_routes import route_catalog
    raw = bytearray.fromhex(route_catalog()._data['spawn_seed'])
    key, template = ROOM_CONTROLLER
    struct.pack_into('<iii', raw, 0, key, template, -1)
    struct.pack_into('<i', raw, 0x28, 7)
    raw[0x2c] = raw[0x2d] = 1
    struct.pack_into('<3f', raw, 0x30, 0, 0, 0)
    struct.pack_into('<i', raw, 0x3c, 10)
    wire = encode_npc(resource_dto(raw), 0)
    spawns = struct.pack('>IiII', 1, 0, 0, 1) + wire
    return initial_population(spawns, bytes(4))

def _envelope(event,sequence):
    return (event.performers in((),(0,)) and event.uid==event.target_uid==2**64-1
        and event.payload_mode==0 and type(sequence)is int and 1<=sequence<2**32)

def active(s):
    room=getattr(s,'_npc_training_return',None)
    return (room is not None and room[0]is s.account and room[1]==s.shop_session_id
        and room[3]=='active' and s.phase=='map_loading' and not s.dungeon_return_pending)


def handle(s,event,sequence):
    if event.event_id!=0x202:return None
    if event.kind in (0x2ce,0xad) and getattr(s,'_npc_training_return',None) is not None:
        account,_,town,_=s._npc_training_return
        if (not active(s) or not _envelope(event,sequence) or s.role!='game'
                or s.client_build!='dx11_260923' or not _ordinary_actor(s)
                or account.get_location()['map']!=town):
            return [summon_ack(2)] if event.kind==0x2ce else []
        if event.kind==0x2ce:return s._npc_training_combat.spawn(account,event,sequence)
        return s._npc_training_combat.retire(account.uid,event)
    if event.kind==0x97b:
        # Training UI 2196DF0 -> 2198240 -> 21BBB50 sends one signed
        # zero-based selection index; 2198360 consumes the result-only 97C.
        from els_server.game_data import client_data
        from els_server.domain.elixir_flow import enabled
        values=client_data().dungeon(39000)['m_fDevildomDebuffLevel']
        index=struct.unpack('>i',event.payload)[0]if len(event.payload)==4 else -1
        if not active(s)or not enabled(s)or not _envelope(event,sequence)or str(index+1)not in values or values[str(index+1)]is None:
            return [Event(0x201,kind=0x97c,payload=struct.pack('>i',500))]
        s._training_environment_index=index
        from els_server.domain.environment_buff_flow import synchronize
        return synchronize(s,[Event(0x201,kind=0x97c,payload=bytes(4))])
    returning=getattr(s,'_npc_training_return',None)
    if event.kind == 0x18f and returning is not None and s.phase == 'map_loading':
        account, session, town, stage = returning
        confirmation = getattr(s, '_npc_training_admission', None)
        if (stage == 'loading' and confirmation is not None and account is s.account
                and session == s.shop_session_id and s.active_map == town and not s.dungeon_return_pending
                and _envelope(event, sequence) and event.payload == TRAINING_REQUEST
                and _ordinary_actor(s) and account.get_location()['map'] == town):
            return [confirmation]
        return []
    if returning is not None and event.kind in (0x67,0x91,0xb3,0x192,0x225):
        account,session,town,stage=returning
        owned=(account is s.account and session==s.shop_session_id and _envelope(event,sequence)
               and account.get_location()['map']==town)
        if event.kind==0x225:
            if owned and event.payload==struct.pack('>iB',town,0):return None
            return [Event(0x201,kind=0x226,payload=struct.pack('>5i',515,town,0,0,0))]
        if not owned or s.phase!='map_loading':return []
        if event.kind==0x192:
            # 31B8010 sends a bool when the native training settings change.
            if stage!='active' or event.payload not in (b'\0',b'\1'):return []
            return [Event(0x201,kind=0x193,payload=bytes(4))]
        if event.kind==0x67:
            if not 100<=len(event.payload)<=8192 or event.payload[:4]!=struct.pack('>i',0x72):return []
            if stage=='returning':return [end_ack()]
            if stage!='active':return []
            reply=[end_ack(),s.saved_user_sync()]
            s._npc_training_return=(account,session,town,'returning')
            s._npc_training_combat=None
            s.pending_map=None
            s.dungeon_return_pending=True
            s.inventory_town_sync_sent=True
            return reply
        if event.kind==0xb3:
            if stage not in ('substage','active') or len(event.payload)!=9 or event.payload[:5]!=bytes(5):return []
            value=struct.unpack_from('>f',event.payload,5)[0]
            if not math.isfinite(value) or not 0<=value<=1e9:return []
            reply=[Event(0x201,kind=0xb4,payload=bytes(4)),
                   Event(0x201,kind=0xb5,payload=struct.pack('>iQ',0,account.uid))]
            if stage=='substage':
                s._npc_training_return=(account,session,town,'active')
                reply.extend((Event(0x201,kind=0xb6,payload=bytes(16)),initial_part(),
                              begin_substage(npc_entries=(ROOM_CONTROLLER,))))
            return reply
        try:progress=progress_request(event.payload)
        except ValueError:return []
        reply=[progress_ack(progress),progress_notice(account.uid,progress)]
        if stage == 'loading':
            # Native loading progress establishes that the entry reply arrived.
            s._npc_training_admission = None
        if progress==100 and stage=='loading':
            s._npc_training_return=(account,session,town,'substage')
            # C2BCD0 reads B2 before the original client can load part zero.
            reply.extend((Event(0x201,kind=0x96,payload=b''),room_population()))
        return reply
    if event.kind!=0x18f:return None
    try:same,_=capture(s)
    except ValueError:return []
    account=s.account
    # A completed town return can retain the old dungeon for its reply.
    allowed=(_envelope(event,sequence)and event.payload==TRAINING_REQUEST
        and s.active_map in CAMILLA_TOWNS
        and (s.dungeon_run is None or s.dungeon_end_payload is not None or s.clear_notified))
    character=account.character()
    snapshot=account.get_inventory_snapshot(equipped_only=True)
    response=acknowledgement(character,account.get_skills(),snapshot['items'],s.port_probe_port,
        result=0 if allowed else -1)
    encode_event(response)
    if not same():return []
    if allowed:
        s._training_environment_index=0
        s._npc_training_return=(account,s.shop_session_id,s.active_map,'loading')
        s._npc_training_admission=response
        s._npc_training_combat=TrainingCombat()
        s.phase='map_loading'
        s.completed.difference_update((0x225,0x227))
    return [response]
