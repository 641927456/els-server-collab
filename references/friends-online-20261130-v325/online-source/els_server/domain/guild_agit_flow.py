"""Native finite GuildAgit admission; ordinary saved login town stays durable.

Every stage rereads actual guild membership and binds the current selected
actor/application graph. No administrative joins or client success injection.
"""
from contextlib import closing,nullcontext
from pathlib import Path
import math,sqlite3,struct
from els_server.domain.housing_room_flow import identity as room_identity,world_state,scene
from els_server.performance import clock_stage
from els_server.protocol import guild_agit_messages as wire
from els_server.protocol.protocol_codec import Event,encode_event
from els_server.storage.guild_membership_state import snapshot as membership,snapshot_connection
from els_server.domain.town_travel import SPA_PORTALS
from els_server.storage.local_state import TOWN_SCENES

def identity(s):
 context=getattr(s,'guild_agit',None)
 return room_identity(s,arrived=not(context and context.get('login')))

def _town_entry_capture(s):
 from els_server.domain.housing_access_flow import capture
 same,guard=capture(s)
 source=s.active_map
 scene(s,source,None)
 return same,guard,source

def _entry_member(db,s,guard):
 if (getattr(s,'town_warp_transition',None)is not None
     or (s.phase!='housing_ready' and getattr(s,'housing_own_room',None)is not None)):
  raise ValueError('GuildAgit competing transition')
 guard(db)
 saved=membership(db,s.account.uid,s.account.account_id)
 if saved is None:raise ValueError('GuildAgit actual membership required')
 return saved

def authorize_town_warp(s):
 # 58D for map25000 makes the client send 4FB, which performs admission.
 # Keep the actor in its source town and leave ED and the saved location alone.
 if s.phase=='housing_ready':
  from els_server.domain.housing_room_flow import capture as housing_capture
  _,guard,*_=housing_capture(s)
 else:
  _,guard,_=_town_entry_capture(s)
 with snapshot_connection(s.account.store.path) as db:
  db.execute('BEGIN')
  _entry_member(db,s,guard)

def _direct_dungeon_return(s,origin):
 run=s.dungeon_run;receipt=s.reward_receipt
 return (s.phase=='dungeon_active' and not s.dungeon_return_pending and s.dungeon_end_payload is None
     and not s.dungeon_failed and s.clear_notified and run is not None
     and origin.get('exit_ack_run') is run and s.reward_run_id is not None
     and receipt is not None and receipt.get('run_id')==s.reward_run_id)

def _dungeon_return_capture(s,origin):
 # 4FB precedes 225 on both native return paths. A cleared solo actor may
 # take the direct path after the same run's 111 acknowledgement.
 refs,values=origin['refs'],origin['values']
 # Ordinary town return can retain a prior DungeonRun in the admission.
 # The current run and its completed exit are checked separately below.
 refs=(*refs[:-1],None)
 source,login=origin['source'],origin['login']
 run,end=s.dungeon_run,s.dungeon_end_payload
 direct=_direct_dungeon_return(s,origin)
 pending=s.pending_map
 world=s.application.world
 def same():
  if direct:
   exiting=_direct_dungeon_return(s,origin) and pending in (None,source) and s.pending_map==pending
  else:
   exiting=(s.dungeon_return_pending and s.phase=='map_loading' and s.pending_map is None
       and end is not None and s.dungeon_end_payload is end)
  if(not exiting or s.active_map!=source or s.guild_agit_dungeon_origin is not origin
     or s.dungeon_run is not run or getattr(s,'guild_agit',None) is not None
     or world.dungeons.transport_room(s) is not None):return False
  try:
   current_refs,current_values=room_identity(s,arrived=not login,dungeon_return=True)
   scene(s,source,origin)
  except ValueError:return False
  return current_values==values and all(a is b for a,b in zip(current_refs,refs,strict=True))
 def guard(db):
  if not same():raise ValueError('GuildAgit dungeon return actor changed')
  from els_server.storage.item_actor import require_active_character
  owner,account=values[:2]
  require_active_character(db,owner)
  if(db.execute('SELECT account_id FROM character_owners WHERE uid=?',(owner,)).fetchone()!=(account,)
     or db.execute('SELECT town FROM location WHERE uid=?',(owner,)).fetchone()!=(source,)):
   raise ValueError('GuildAgit dungeon return owner or source changed')
 return same,guard,refs,values,source,login

def entry_capture(s):
 # A completed native challenge may return directly through4FB. The old
 # admission is retained as a source-bound return intent, never as a fake
 # first login or synthesized ordinary225/227.
 app=getattr(s,'application',None)
 duels=None if app is None else app.world.pvp.duels
 if duels is not None:duels.retire_town_return(s)
 origin=None if duels is None else duels.return_source(s)
 if origin is not None:
  from els_server.domain import pvp_actor
  old=origin.context;refs,values=old['refs'],old['values'];source=old['source']
  actor_guard=pvp_actor.capture(app.world,s);intent=duels.returning[s]
  def same():
   try:actor_guard();return duels.returning.get(s)is intent and duels.return_source(s)is origin
   except(ValueError,AttributeError,KeyError,TypeError):return False
  def guard(db):
   if not same():raise ValueError('GuildAgit completed duel return retired')
   from els_server.storage.item_actor import require_active_character
   require_active_character(db,s.account.uid)
   if(db.execute('SELECT account_id FROM character_owners WHERE uid=?',(s.account.uid,)).fetchone()!=(s.account.account_id,)
      or db.execute('SELECT town FROM location WHERE uid=?',(s.account.uid,)).fetchone()!=(source,)):
    raise ValueError('GuildAgit completed duel source owner/town changed')
  return same,guard,refs,values,source,old['login']
 dungeon_origin=s.guild_agit_dungeon_origin
 if dungeon_origin is not None and (s.dungeon_return_pending or _direct_dungeon_return(s,dungeon_origin)):
  return _dungeon_return_capture(s,dungeon_origin)
 if s.phase=='town_ready':
  same,guard,source=_town_entry_capture(s);refs,values=room_identity(s)
  return same,guard,refs,values,source,False
 if s.phase=='housing_ready':
  from els_server.domain.housing_room_flow import capture as housing_capture
  return housing_capture(s)
 # The client's saved default entry option sends4FB as its first map request.
 # Keep the actual completed initialization; do not synthesize225/227 or a town.
 refs,values=room_identity(s,arrived=False);wr,wv=world_state(s);source=s.account.get_location()['map']
 if(s.phase!='map_loading'or 0x225 in s.completed or 0x227 in s.completed
    or source not in TOWN_SCENES):raise ValueError('GuildAgit first-map initialization/source')
 scene(s,source,{})
 phase=s.phase;active=s.active_map;pending=s.pending_map
 def same():
  try:r,v=room_identity(s,arrived=False);r2,v2=world_state(s)
  except(ValueError,AttributeError,KeyError,TypeError):return False
  return(v==values and len(r)==len(refs)and all(a is b for a,b in zip(r,refs))
   and v2==wv and all(a is b for a,b in zip(r2,wr))
   and(s.phase,s.active_map,s.pending_map)==(phase,active,pending)and getattr(s,'guild_agit',None)is None)
 def guard(db):
  if not same():raise ValueError('GuildAgit first-map actor changed')
  from els_server.storage.item_actor import require_active_character
  require_active_character(db,values[0])
  if db.execute('SELECT town FROM location WHERE uid=?',(values[0],)).fetchone()!=(source,):raise ValueError('GuildAgit saved first-map return changed')
 return same,guard,refs,values,source,True

def _capture(s,*,bank=False,returning=False):
 refs,values=identity(s);wr,wv=world_state(s);context=getattr(s,'guild_agit',None)
 if(context is None or len(context['refs'])!=len(refs)or any(a is not b for a,b in zip(context['refs'],refs))or context['values']!=values
    or s.phase not in('guild_agit_admitted','guild_agit_loaded','guild_agit_ready','guild_agit_returning')
    or s.active_map!=25000 or s.pending_map!=25000):raise ValueError('GuildAgit current native admission')
 if bank and s.phase!='guild_agit_ready':raise ValueError('GuildAgit warehouse before native505')
 if getattr(s,'application',None)is None:
  from els_server.domain.housing_room_flow import local_application
  app=local_application(s);world=app.world
  if world.dungeons.room(s)is not None or s in world.members or any(s in room for room in world.towns.values()):raise ValueError('GuildAgit standalone cannot borrow friends world')
 else:scene(s,context['source'],context)
 phase=s.phase
 def same():
  try:r,v=identity(s);r2,v2=world_state(s)
  except(ValueError,AttributeError,KeyError,TypeError):return False
  return(v==values and len(r)==len(refs)and all(a is b for a,b in zip(r,refs))
   and v2==wv and all(a is b for a,b in zip(r2,wr))and getattr(s,'guild_agit',None)is context
   and(s.phase,s.active_map,s.pending_map)==(phase,25000,25000))
 def guard(db):
  if not same():raise ValueError('GuildAgit actor generation changed')
  if db.execute('SELECT town FROM location WHERE uid=?',(values[0],)).fetchone()!=(context['source'],):raise ValueError('GuildAgit source town changed')
  from els_server.storage.item_actor import require_active_character
  require_active_character(db,values[0]);saved=membership(db,values[0],values[1])
  if saved is None or saved['id']!=context['guild']:
   from els_server.storage.guild_system_state import exists
   departure=db.execute('SELECT account_id,guild_id FROM native_guild_departures_v2 WHERE owner=?',(values[0],)).fetchone()if exists(db,'native_guild_departures_v2')else None
   if not returning or bank or departure!=(values[1],context['guild']):raise ValueError('GuildAgit membership changed')
  return saved
 return same,guard

def bank_capture(s):return _capture(s,bank=True)


def dungeon_admission(s):
 from els_server.domain.dungeon_requests import entry_ready
 if not entry_ready(s):return False
 try:
  _,guard=_capture(s,bank=True)
  with snapshot_connection(s.account.store.path) as db:
   db.execute('BEGIN')
   guard(db)
  return True
 except (ValueError,sqlite3.Error):return False

def _peers(s,guild):
 app=getattr(s,'application',None)
 if app is None:return []
 result=[]
 for p in tuple(app.playing.values()):
  if p is s or p.phase!='guild_agit_ready':continue
  context=getattr(p,'guild_agit',None)
  if context is None or context['guild']!=guild or context.get('revoked'):continue
  if Path(p.account.store.path).resolve()!=Path(s.account.store.path).resolve():raise ValueError('GuildAgit different databases')
  same,guard=_capture(p,bank=True)
  result.append((p,same,guard))
 return result

def departure_boxes(s,db):
 from els_server.domain.local_session import SessionOrderError
 from els_server.domain.party_commands import _prepared_boxes
 peers=_peers(s,s.guild_agit['guild'])
 boxes={}
 for peer,notices in departing_members(s,peers):
  try:boxes.update(_prepared_boxes([(peer,notices)],[],defer_wake=True))
  except SessionOrderError:boxes[peer]=None
 for _,_,guard in peers:guard(db)
 return boxes

def departing_members(s,peers):
 if s.phase!='guild_agit_ready':return []
 notices=s.application.world.two_seats.departure_notice(s)+[wire.removed(s.account.uid)]
 return [(peer,notices)for peer,_,_ in peers]

def publish_departure(s,boxes):
 for peer,box in boxes.items():
  if box is None:peer.social_overflow=True
  else:peer.mailbox=box
 s.application.world.two_seats.retire(s,announced=True)
 for box in boxes.values():
  if box is not None and box.on_pending is not None:box.on_pending(False)

def _row(s,location=None):
 character=s.account.character()
 if character['unit_type']==11:
  from els_server.domain.guild_rose import preference
  character=dict(character,guild_rose_weapon=preference(s.account.store.path,character['uid']))
 return character,location or s.guild_agit['location'],s.account.get_inventory_snapshot()['items']

def disconnect(s):
 # Normal Application and FriendsWorld teardown; idempotent, no SQL writes.
 context=getattr(s,'guild_agit',None)
 if context is None:return
 app=getattr(s,'application',None)
 # Revoke the departing actor's context even if encoding/a peer fails.
 s.guild_agit=None
 if app is not None and s.phase in ('guild_agit_ready','dungeon_loading'):
  from els_server.cleanup import cleanup_all
  notice=wire.removed(context['values'][0]);encode_event(notice)
  peers=[p for p in tuple(app.playing.values()) if p is not s and p.phase=='guild_agit_ready'
      and getattr(p,'guild_agit',None) is not None and p.guild_agit['guild']==context['guild']]
  cleanup_all(lambda:app.world.two_seats.retire(s),
              *(lambda p=p:app.world.send(p,notice) for p in peers))

def handle(s,event,sequence):
 context=getattr(s,'guild_agit',None)
 if event.event_id!=0x202 or(event.kind not in(0x4fb,0x502,0x504,0x4fe)and not(context is not None and event.kind in(0x225,0x227,0x490,0x233,0x67,0x58c))):return None
 try:
  if(event.performers!=(0,)or event.uid!=event.target_uid or event.uid!=2**64-1 or event.payload_mode!=0
     or type(sequence)is not int or not 1<=sequence<2**32):raise ValueError('GuildAgit native envelope')
  if context is None:
   if event.kind!=0x4fb:raise ValueError('GuildAgit entry required')
   position=wire.entry_request(event.payload)
   same,guard,refs,values,source,login=entry_capture(s)
   app=getattr(s,'application',None)
   duels=None if app is None else app.world.pvp.duels
   origin=None if duels is None else duels.return_source(s)
   dungeon_origin=s.guild_agit_dungeon_origin if s.dungeon_return_pending or s.phase=='dungeon_active' else None
   # Admission is linearized by the actual single business worker and this
   # read snapshot; it is not an external-writer commit fence. Every next
   # stage rechecks membership. Bank economic writers use their own immediate
   # transactions and fresh membership guard, never this read snapshot.
   with closing(sqlite3.connect(Path(s.account.store.path).resolve().as_uri()+'?mode=ro',uri=True))as db:
    db.execute('BEGIN');saved=_entry_member(db,s,guard)
    if origin is not None and saved['id']!=origin.scene[1]:raise ValueError('GuildAgit duel return membership changed')
    if dungeon_origin is not None and saved['id']!=dungeon_origin['guild']:raise ValueError('GuildAgit dungeon return membership changed')
    answer=[wire.entered(position)]
    for e in answer:encode_event(e)
    guard(db)
    s.housing_own_room=None
    s.guild_agit=dict(refs=refs,values=values,source=source,guild=saved['id'],login=login,operation=(sequence,event.payload),location=dict(map=25000,board=0,progress=0,xyz=list(position)))
    if origin is not None:
     s.dungeon_return_pending=False;duels.returning.pop(s)
    if dungeon_origin is not None:
     s.guild_agit_dungeon_origin=None;s.dungeon_return_pending=False
     s.dungeon_run=None;s.dungeon_end_payload=None
     s.active_challenge=None;s.challenge_clear_effect=None
     s.challenge_deadline=None;s.requested_challenge=None
    s.phase='guild_agit_admitted';s.active_map=25000;s.pending_map=25000
    return answer
  # Login advertises a saved spring as its paired village. Both that
  # village and the original spring remain exact returns for this visit.
  return_maps=(context['source'],SPA_PORTALS.get(context['source'],context['source']))
  returning_town=event.kind==0x225 and any(event.payload==struct.pack('>iB',town,0)for town in return_maps)
  leaving=event.kind in(0x4fe,0x490,0x233,0x67,0x58c)or returning_town
  same,guard=_capture(s,returning=leaving);phase=s.phase
  if event.kind==0x504:
   if phase not in('guild_agit_admitted','guild_agit_loaded','guild_agit_ready'):raise ValueError('GuildAgit ready without current admission')
   from els_server.storage.local_state import scene_ready_location
   board,progress,xyz=scene_ready_location(event.payload)
   if not 0<=board<255 or not 0<=progress<=100 or any(not math.isfinite(v)or abs(v)>1000000 for v in xyz):raise ValueError('GuildAgit original504 position')
   if phase=='guild_agit_ready'and context['readiness']!=(sequence,event.payload):raise ValueError('GuildAgit already ready generation')
   location=dict(map=25000,board=board,progress=progress,xyz=list(xyz));ready_peers=_peers(s,context['guild'])
   from els_server.storage.read_scope import snapshot_version
   ready_path=Path(s.account.store.path).resolve()
   with clock_stage('guild_agit_ready_own_row'),snapshot_connection(ready_path)as observer:
    ready_version=snapshot_version(observer)
    ready_own_row=_row(s,location)
   with clock_stage('guild_agit_ready_peer_rows'):
    ready_peer_rows=[_row(p)for p,_,_ in ready_peers]
  if event.kind==0x58c:
   if phase not in('guild_agit_ready','guild_agit_returning'):raise ValueError('GuildAgit warp before ready')
   peers=_peers(s,context['guild'])
   from els_server.domain.party_commands import _prepared_boxes
   boxes=_prepared_boxes(departing_members(s,peers),[])
   with snapshot_connection(s.account.store.path)as db:
    db.execute('BEGIN');guard(db)
    for p,ps,pg in peers:pg(db)
   from els_server.domain.town_travel_flow import handle as town_warp
   answer=town_warp(s,event,sequence,origin=same)
   if s.phase=='map_loading':
    publish_departure(s,boxes)
    s.guild_agit=None;s.active_map=context['source']
   return answer
  with closing(sqlite3.connect(Path(s.account.store.path).resolve().as_uri()+('?mode=rw'if event.kind==0x504 else'?mode=ro'),uri=True))as db:
   db.execute('PRAGMA foreign_keys=ON')
   with clock_stage('guild_agit_ready_writer_acquire')if event.kind==0x504 else nullcontext():
    db.execute('BEGIN IMMEDIATE'if event.kind==0x504 else'BEGIN')
   saved=guard(db)
   if event.kind in(0x490,0x233):
    if event.payload:raise ValueError('GuildAgit native selection/exit payload')
    peers=_peers(s,context['guild']);answer=[]
    from els_server.domain.party_commands import _prepared_boxes
    boxes=_prepared_boxes(departing_members(s,peers),answer)
    for p,ps,pg in peers:pg(db)
    guard(db)
    publish_departure(s,boxes)
    s.guild_agit=None;s.active_map=context['source'];s.pending_map=context['source']
    # Delegate the existing 490 channel response/lease transition, or the
    # original233 exit path already allowed while map_loading. No role is
    # selected and no client state is fabricated by this finite cleanup.
    s.phase='town_ready'if event.kind==0x490 else'map_loading'
    return None
   if event.kind==0x4fb:
    if phase!='guild_agit_admitted'or context['operation']!=(sequence,event.payload):raise ValueError('GuildAgit duplicate changed request')
    answer=[wire.entered(context['location']['xyz'])]
   elif event.kind==0x225:
    if returning_town and phase in('guild_agit_ready','guild_agit_returning'):
     peers=_peers(s,context['guild']);answer=[]
     from els_server.domain.party_commands import _prepared_boxes
     boxes=_prepared_boxes(departing_members(s,peers),answer)
     for p,ps,pg in peers:pg(db)
     guard(db)
     publish_departure(s,boxes)
     destination=struct.unpack_from('>i',event.payload)[0]
     s.guild_agit=None;s.phase='map_loading'if context.get('login')else'town_ready'
     s.active_map=None if context.get('login')and destination!=context['source'] else context['source']
     s.pending_map=destination
     return None
    if event.payload not in(struct.pack('>iB',25000,0),struct.pack('>iB',25000,1))or phase not in('guild_agit_admitted','guild_agit_loaded'):raise ValueError('GuildAgit original225 admission')
    answer=[wire.loaded()]
   elif event.kind==0x504:
    # Original504 is the actual visit. Persist eligibility before this actor
    # can return to Town; a short visit must not depend on the next idle tick.
    from els_server.domain.guild_services import visit
    from els_server.domain.guild_farm import rows as farm_rows
    from els_server.protocol.guild_farm_messages import updated as farm_update
    import time
    now=int(time.time())
    with clock_stage('guild_agit_ready_visit'):
     visit(db,saved,now)
    peers=ready_peers;own_row=ready_own_row;peer_rows=ready_peer_rows
    from els_server.domain.guild_rose import notification as rose_notice
    # The stock farm update also populates the map objects before the farm UI opens.
    answer=[wire.ready(peer_rows),farm_update(farm_rows(db,saved,now))]
    answer+=[rose_notice(c['uid'],c['guild_rose_weapon'])for c,_,_ in(own_row,*peer_rows)if c['unit_type']==11]
    from els_server.domain.guild_banner_flow import restored as banner_restored
    for p,_,_ in peers:answer+=banner_restored(p,p.guild_agit)
    from els_server.domain.party_commands import _prepared_boxes
    own_notices=[wire.added(own_row)]+([rose_notice(own_row[0]['uid'],own_row[0]['guild_rose_weapon'])]if own_row[0]['unit_type']==11 else[])
    boxes=_prepared_boxes([(p,own_notices)for p,_,_ in peers]if phase!='guild_agit_ready'else[],answer)
    from els_server.domain.guild_appearance import projection
    # The complete visible-member read already validated the bag,
    # including any circuit repair. Reuse it only after the writer
    # fences concurrent commits and no local write or time tick
    # invalidates that view. The title remains a writer read.
    if (ready_version is not None and db.total_changes==0
        and db.execute('PRAGMA main.schema_version').fetchone()[0]==ready_version.schema
        and ready_version.current_read(ready_path)):
     with clock_stage('guild_agit_ready_appearance_reuse'):
      appearance=projection(db,s,items=own_row[2])
    else:
     with clock_stage('guild_agit_ready_appearance_read'):
      appearance=projection(db,s)
    for p,ps,pg in peers:pg(db)
    guard(db)
    with clock_stage('guild_agit_ready_commit'):
     db.commit()
    for p,box in boxes.items():p.mailbox=box
    context['location']=location;context['readiness']=(sequence,event.payload);s.phase='guild_agit_ready'
    context['appearance']=appearance
    if phase!='guild_agit_ready':
     answer.extend(s.application.world.social_actions.snapshot(s,(p for p,_,_ in peers)))
    if s.shop_test and phase!='guild_agit_ready':
     from els_server.protocol.shop_messages import availability_notice
     answer.append(availability_notice())
    return answer
   elif event.kind==0x502:
    if phase!='guild_agit_ready':raise ValueError('GuildAgit movement before ready')
    from els_server.storage.local_state import movement_location
    board,progress,xyz=movement_location(event.payload,s.client_build)
    if not 0<=board<255 or not 0<=progress<=100 or any(not math.isfinite(v)or abs(v)>1000000 for v in xyz):raise ValueError('GuildAgit native movement location')
    seats=s.application.world.two_seats
    peers=_peers(s,context['guild']);notice=wire.moved(s.account.uid,event.payload,partner_uid=seats.partner_uid(s));encode_event(notice)
    from els_server.domain.party_commands import _prepared_boxes
    boxes=_prepared_boxes([(p,[])for p,_,_ in peers],[])
    for box in boxes.values():box.append(notice,s.account.uid)
    for p,ps,pg in peers:pg(db)
    guard(db)
    for p,box in boxes.items():p.mailbox=box
    context['location']=dict(map=25000,board=board,progress=progress,xyz=list(xyz))
    return []
   elif event.kind in(0x4fe,0x67):
    if phase not in('guild_agit_ready','guild_agit_returning'):raise ValueError('GuildAgit leave before ready')
    if event.kind==0x67:
     if not 100<=len(event.payload)<=8192 or event.payload[:4]!=struct.pack('>i',0x72):raise ValueError('GuildAgit native scene-exit body')
     from els_server.protocol.dungeon_messages import end_ack
     answer=[end_ack()]
    else:
     if event.payload not in(b'',wire.LEAVE_REQUEST):raise ValueError('GuildAgit original leave')
     answer=[Event(0x201,kind=0x4ff,payload=bytes(4))]
    peers=_peers(s,context['guild'])
    from els_server.domain.party_commands import _prepared_boxes
    boxes=_prepared_boxes(departing_members(s,peers),answer)
    for p,ps,pg in peers:pg(db)
    guard(db)
    publish_departure(s,boxes)
    s.phase='guild_agit_returning';return answer
   else:raise ValueError('GuildAgit uses504, ordinary227 cannot ready it')
   for e in answer:encode_event(e)
   guard(db)
   if event.kind==0x225:s.phase='guild_agit_loaded'
   return answer
 except(ValueError,sqlite3.Error,OverflowError,KeyError,AttributeError,TypeError):
  if 'same'in locals()and not same():return []
  if event.kind in(0x490,0x233,0x502,0x67):return []
  if event.kind==0x58c:
   from els_server.protocol.town_travel_messages import acknowledgement
   destination=struct.unpack_from('>i',event.payload)[0]if len(event.payload)>=4 else 0
   from els_server.domain.guild_license_flow import reply_capture,guarded_reply
   return guarded_reply(reply_capture(s),lambda:[acknowledgement(destination,s.account.get_reward_balances()['ed'],result=0xb28)])
  # Rejections never mutate source town, membership, inventory or admission.
  answer=[wire.entered((0.,0.,0.),result=0xb28)]if event.kind==0x4fb else[wire.ready(result=0xb28)]if event.kind==0x504 else[wire.loaded(result=0xb28)]if event.kind==0x225 else[Event(0x201,kind=0x4ff if event.kind==0x4fe else 0x228,payload=struct.pack('>i',0xb28))]
  for e in answer:encode_event(e)
  return answer
