"""Bounded native input; coalesce only consecutive validated town positions."""
import asyncio
import hashlib
import json
import time
from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass
from els_server.input_report_tunnel import PACKED_BIT, TOWN_REPORT, dungeon_report, envelope, expand_report
from els_server.protocol.protocol_codec import ProtocolError,decode_frame,decode_event
from els_server.protocol.social_messages import has_custom_motion
from els_server.status_report_tunnel import REFERENCE_BIT, REFERENCE_BYTES, report_length, town_report
from els_server.storage.local_state import movement_location,validate_location


@dataclass(frozen=True)
class Request:
    sequence:int
    event:object
    size:int
    received:float
    position:bool
    consumed_auxiliary_before:int=0


def position(event):
    if not(event.event_id==0x202 and event.kind==0x22b and event.performers==(0,)
            and event.uid==event.target_uid==2**64-1 and event.payload_mode==0):return False
    try:
        board,progress,xyz=movement_location(event.payload,'dx11_260923')
        validate_location(20000,board,progress,xyz)
    except ValueError:return False
    return not has_custom_motion(event.payload,12)


class NativeInbox:
    def __init__(self,read,keys,session,metrics,*,auxiliary=None,independent=None,status_references=None,packed_version=4):
        self.read=read;self.keys=keys;self.session=session;self.metrics=metrics
        self.pending=deque();self.bytes=0;self.condition=asyncio.Condition()
        self.error=None;self.moving=False
        self._pickup_burst_end=None
        self.auxiliary=auxiliary
        self.status_references=status_references
        self.packed_version=packed_version
        self.independent=independent;self.current=None;self.current_done=None
        self.task=asyncio.create_task(self._read(),name='native-input')

    def town(self):
        s=self.session
        return s.client_build=='dx11_260923'and s.role=='game'and s.phase=='town_ready'

    def merge(self):
        self.metrics['town_moves_coalesced']+=1

    def consume_auxiliary(self,event):
        if self.auxiliary is None or not self.auxiliary(event):
            return False
        self.metrics['auxiliary_coalesced']+=1
        return True

    async def _read(self):
        from els_server.domain.social_actions import report as social_action_report
        sequence=1;secure_sequences={};last_authenticated=None;consumed_auxiliary=0
        try:
            while True:
                wire=await self.read()
                references=self.status_references
                short=references is not None and wire[3] & (REFERENCE_BIT >> 24)
                packed=references is not None and wire[3] & (PACKED_BIT >> 24)
                if packed:
                    packed_size=len(wire)
                    wire,frame,event=expand_report(wire,references,expected_sequence=sequence,version=self.packed_version)
                elif short:
                    wire,frame=references.expand(wire,expected_sequence=sequence)
                else:
                    frame=decode_frame(wire,self.keys,expected_sequence=sequence)
                sequence+=1
                # The outer sequence is outside the MAC. Preserve the native
                # per-SPI counter, including its nonzero uint32 wrap rule.
                previous=secure_sequences.get(frame.spi,0)
                if (not frame.secure_sequence or frame.secure_sequence==previous
                        or frame.secure_sequence<previous and previous!=0xffffffff):
                    # Keep only the preceding frame's digests in memory. Emit
                    # equality flags, never a packet, fingerprint, IV or key.
                    adjacent=last_authenticated is not None and last_authenticated[:2]==(frame.spi,previous)
                    try:rejected=decode_event(frame.plaintext)
                    except ProtocolError:rejected=None
                    detail=dict(compared_adjacent=adjacent,
                        same_authenticated_body=(hashlib.sha256(memoryview(wire)[8:]).digest()==last_authenticated[2])if adjacent else None,
                        same_plaintext=(hashlib.sha256(frame.plaintext).digest()==last_authenticated[3])if adjacent else None,
                        previous_kind=last_authenticated[4]if adjacent else None,
                        received_kind=rejected.kind if rejected is not None else None,
                        received_plaintext_bytes=len(frame.plaintext))
                    raise ProtocolError(f'Unexpected secure sequence (spi={frame.spi}, previous={previous}, received={frame.secure_sequence}, outer={frame.sequence}); correlation='+json.dumps(detail,separators=(',',':')))
                secure_sequences[frame.spi]=frame.secure_sequence
                if not packed:event=decode_event(frame.plaintext)
                self.metrics['requests']+=1
                if packed:
                    self.metrics['packed_input_saved_bytes']=self.metrics.get('packed_input_saved_bytes',0)+len(wire)-packed_size
                elif short:
                    self.metrics['status_reference_bytes_saved']=self.metrics.get('status_reference_bytes_saved',0)+len(wire)-REFERENCE_BYTES
                elif references is not None:
                    references.remember(frame,event,len(wire))
                last_authenticated=(frame.spi,frame.secure_sequence,
                    hashlib.sha256(memoryview(wire)[8:]).digest(),
                    hashlib.sha256(frame.plaintext).digest(),event.kind)
                # Loading reports use the phase after all predecessors
                # retire, including a 225 or 227 already in this inbox.
                # A queued action can also change the snapshot used to
                # recognize a duplicate. Let get() check after it retires.
                ordered_action = ((self.current is not None or self.pending)
                                  and social_action_report(self.session, event))
                if (not ordered_action and self.session.phase not in ('map_loading','square_accepted')
                        and self.consume_auxiliary(event)):
                    consumed_auxiliary+=1
                    if sequence%16==0:await asyncio.sleep(0)
                    continue
                request=Request(frame.sequence,event,len(wire),time.perf_counter(),position(event),consumed_auxiliary)
                # A non-auxiliary frame still ends the run if the independent
                # lane takes it instead of leaving it in this inbox.
                consumed_auxiliary=0
                # Neither encrypted wire nor duplicate plaintext escapes here.
                del wire,frame
                if self.independent is not None and await self.independent(request,self):continue
                async with self.condition:
                    if (request.position and self.moving and self.town()and self.pending
                            and all(p.position for p in self.pending)):
                        prior=self.pending.pop();self.bytes-=prior.size;self.merge()
                    else:
                        # Authenticate a bounded lookahead so a potion behind
                        # a combat burst can reach its independent lane.
                        await self.condition.wait_for(lambda:len(self.pending)<128 and self.bytes+request.size<=1024*1024)
                    self.pending.append(request);self.bytes+=request.size;self.condition.notify_all()
                if sequence%16==0:await asyncio.sleep(0)
        except asyncio.CancelledError:raise
        except Exception as error:
            async with self.condition:self.error=error;self.condition.notify_all()

    async def get(self):
        async with self.condition:
            while True:
                await self.condition.wait_for(lambda:self.pending or self.error is not None)
                if not self.pending:raise self.error
                request=self.pending.popleft();self.bytes-=request.size
                # A scene-loading barrier may have kept an otherwise unused
                # report in the queue. Recheck the same live authorization
                # and envelope after the previous request retires.
                if not self.consume_auxiliary(request.event):
                    break
                self.condition.notify_all()
            self.moving=request.position and self.town()
            while self.moving and self.pending and self.pending[0].position:
                request=self.pending.popleft();self.bytes-=request.size;self.merge()
            self.current=request
            self.current_done=asyncio.get_running_loop().create_future()
            self.condition.notify_all();return request

    def pickup_follows(self,request):
        """Finish the queued pickups across reports already consumed by the reader."""
        end=self._pickup_burst_end
        if end is not None:
            if request.sequence<end:
                return True
            self._pickup_burst_end=None
            return False
        if self.current is not request or not self.pending:
            return False
        end=request.sequence
        for following in self.pending:
            event=following.event
            if (following.sequence-following.consumed_auxiliary_before!=end+1
                    or event.event_id!=0x202 or event.kind!=0xd0
                    or event.performers!=(0,) or event.uid!=event.target_uid or event.uid!=2**64-1
                    or event.payload_mode!=0):
                break
            end=following.sequence
        if end==request.sequence:
            return False
        self._pickup_burst_end=end
        return True

    def completed(self,request):
        if self.current is request:
            self.current=None
            if self.current_done is not None:self.current_done.set_result(None)
            self.current_done=None

    async def merge_town_status(self, current):
        """Keep first and last of an already queued, byte-identical town run."""
        event = current.event
        if not self.town():
            return 0
        if event.kind == 0x38e and report_length(current.size) and town_report(event):
            metric = 'town_status_coalesced'
        elif event.kind == 0x640 and current.size == 80 and envelope(event) == TOWN_REPORT:
            metric = 'town_640_coalesced'
        else:
            return 0
        return await self._merge_report(current,metric,self._ordinary_town_report)

    def _ordinary_town_report(self, event):
        s = self.session
        app = s.application
        world = app.world
        return (app.dungeon_workers.town_report(s.handle,(event,))
                and app.playing.get(s.identity['id']) is s
                and s not in world.party_of and s not in world.racing.queue and s not in world.racing.offers
                and not s.dungeon_requested and not s.dungeon_return_pending)

    async def merge_dungeon_report(self, current):
        if (self.session.phase!='dungeon_active' or current.event.kind!=0x3e6
                or not dungeon_report(current.event,current.size)):
            return 0
        return await self._merge_report(current,'dungeon_3e6_coalesced',
                                        self._stable_dungeon_report,dungeon=True)

    def _stable_dungeon_report(self,event):
        from uuid import UUID, uuid5
        from els_server.domain.dungeon_equipment_loot_flow import current_lease
        from els_server.domain.dungeon_requests import accepts
        from els_server.domain.session_auxiliary import maintenance_request
        s=self.session
        app=s.application
        world=app.world
        run=s.dungeon_run
        if (not current_lease(s) or run is None or run.encounter is not None
                or not accepts(s,event)
                or not s.dungeon_substage_synced or s.gate_stage_loading
                or s.dungeon_return_pending or s.clear_notified or s.dungeon_failed
                or s.coop_error or s.social_overflow
                or any(getattr(s,name,None) for name in ('active_challenge','reward_transaction',
                                                         'pending_native_part_end','_consumable_pending'))
                or any(manager.room(s) is not None for manager in
                    (world.pvp,world.racing,world.field_bosses,world.pet_battles))):
            return False
        party=world.party_of.get(s)
        room=world.dungeons.room(s)
        if party is None and room is None:
            return (s.reward_run_id==run.run_id and (maintenance_request(s,event)
                    or app.dungeon_workers.post_part_report(s.handle,(event,))))
        if (party is None or room is None or room.phase!='active' or room.aborted
                or room.owner_party is not party or room.party.get('run') is not room
                or getattr(room,'pending_native_part_ends',None)
                or run.run_id!=room.seed or run.identity!=room.identity
                or s not in room.members or tuple(party['members'])!=tuple(room.members)):
            return False
        participants=frozenset(member.account.uid for member in room.members)
        # A shared run has one seed and a distinct reward generation per owner.
        seed=UUID(room.seed)
        return all(member.phase=='dungeon_active' and member.dungeon_substage_synced
                   and member.dungeon_participants==participants
                   and member.reward_run_id==str(uuid5(seed,'reward:'+str(member.account.uid)))
                   and member.dungeon_run is not None and member.dungeon_run.encounter is None
                   and member.dungeon_run.run_id==run.run_id
                   and (member.dungeon_run.identity,member.dungeon_run.stage,member.dungeon_run.part,
                        member.dungeon_run.visits)==(run.identity,run.stage,run.part,run.visits)
                   and member.gate_stage==s.gate_stage
                   and maintenance_request(member,event)
                   and current_lease(member) and not member.dungeon_return_pending
                   and not member.coop_error and not member.social_overflow
                   for member in room.members)

    def _try_dungeon_scope(self,locks):
        workers=self.session.application.dungeon_workers
        if not workers.catalog_lock.acquire(blocking=False):
            return False
        # Keep a new party worker from creating a domain during the check.
        locks.callback(workers.catalog_lock.release)
        domain=workers.domains.get(workers.key(self.session))
        if domain is None:
            return True
        if not domain.lock.acquire(blocking=False):
            return False
        locks.callback(domain.lock.release)
        return True

    async def _merge_report(self,current,metric,eligible,*,dungeon=False):
        """Keep the first and last copies without crossing a native sequence gap."""
        session=self.session
        app=session.application
        async with self.condition:
            if len(self.pending)<2 or self.pending[0].event!=current.event:
                return 0
            with ExitStack() as locks:
                if not app.world_lock.acquire(blocking=False):
                    return 0
                locks.callback(app.world_lock.release)
                if dungeon and not self._try_dungeon_scope(locks):
                    return 0
                if not eligible(current.event):
                    return 0
                mailbox=session.mailbox
                if not mailbox.lock.acquire(blocking=False):
                    return 0
                locks.callback(mailbox.lock.release)
                if mailbox.messages or mailbox.moves:
                    return 0
                count=0
                while (len(self.pending)>1 and self.pending[0].event==current.event
                       and self.pending[1].event==current.event
                       and self.pending[0].sequence==current.sequence+count+1
                       and self.pending[1].sequence==current.sequence+count+2):
                    self.bytes-=self.pending.popleft().size
                    count+=1
            if count:
                self.metrics[metric]=self.metrics.get(metric,0)+count
                self.condition.notify_all()
            return count

    async def close(self):
        self.task.cancel();await asyncio.gather(self.task,return_exceptions=True)
        self.pending.clear();self.bytes=0;self.error=None
        self.current=None;self.current_done=None;self.independent=None
