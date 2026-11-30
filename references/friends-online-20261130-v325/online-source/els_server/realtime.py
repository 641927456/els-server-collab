"""Completed-worker routing views; no game database work in the data path."""
import asyncio,json,time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass,field
from threading import Lock
from types import MappingProxyType
from els_server.domain.dungeon_time_sync import context
from els_server.protocol.protocol_codec import Event

LEGACY=object()
PENDING=object()
SESSION_CLOSED=object()
EMPTY=b'\1null'

@dataclass(frozen=True)
class View:
    manifests:object
    routes:object
    clocks:object
    required:object
    bindings:object
    auxiliary:object
    legacy:frozenset
    ereda_runs:object=field(default_factory=lambda:MappingProxyType({}))

def empty():return View(*[MappingProxyType({})for _ in range(6)],frozenset())

def ignores_native_publication(event):
    return (isinstance(event,Event)
            and (event.event_id in (0,0x402) or event.event_id==0x202 and event.kind==0x7d0))


class RealtimeState:
    def __init__(self):
        self.view=empty();self.next_periodic=0.;self.published=0;self.last_state=None;self.state_rows={};self.solo_manifests={};self.last_enabled=None;self.reused=0
        self._ereda_lock=Lock()
        self._retired_ereda=frozenset()

    def revoke_ereda_seat(self, account, epoch):
        """Retire an admitted seat before publishing the changed room roster."""
        with self._ereda_lock:
            self._retired_ereda=self._retired_ereda|{(account,epoch)}

    def _install_view(self, view, *, ended=frozenset()):
        with self._ereda_lock:
            self.view=view
            if ended:self._retired_ereda=self._retired_ereda-ended

    def transport_state(self,app,*,exclude=frozenset()):
        rows=[]
        previous=self.state_rows
        for account,s in app.playing.items():
            if account in exclude:
                if account in previous:rows.append(previous[account])
                continue
            rows.append(self.transport_row(app,account,s))
        return tuple(rows)
    def transport_row(self,app,account,s):
        from els_server.domain.equipment_chip_flow import current_lease
        from els_server.domain.session_auxiliary import friends_auxiliary_session
        d=app.world.dungeons;r=d.room(s)
        room=(id(r),r.seed,r.phase,r.party.get('run')is r,app.world.party_of.get(s)is r.party,
            s in r.party['members'],tuple(id(m)for m in r.members),tuple(id(m)for m in r.party['members']),
            tuple(d.transport_room(m)is r for m in r.members))if r is not None else None
        photo=getattr(s,'photo_zone',None)
        photo=None if photo is None else photo['room']
        photo_state=None if photo is None else (id(photo),photo['epoch'],tuple((id(p),photo['ports'][p])for p in photo['members']))
        wedding=app.world.weddings.room(s)
        wedding_state=None if wedding is None else app.world.weddings.signature(wedding)
        ereda=getattr(app.world,'ereda',None)
        contest=None if ereda is None else ereda.room(s)
        contest_state=None if contest is None else (id(contest),contest.scene.run.run_id,contest.scene.phase,
            tuple(ereda.room(member)is contest for member in contest.scene.members))
        return (account,id(s),s.account.uid,current_lease(s),s.role,s.phase,s.released,s.coop_error,s.social_overflow,s.client_build,
            s.enter_dungeon,s.dungeon_return_pending,s.reward_run_id,getattr(s,'dungeon_participants',None),context(s),room,
            id(app.world.pvp.room(s)),id(app.world.field_bosses.room(s)),photo_state,wedding_state,
            s.shop_session_id,s.account.account_id,s.identity['id'],s in app.world.party_of,
            friends_auxiliary_session(s),id(app.world.racing.room(s)),id(app.world.pet_battles.room(s)),
            getattr(s,'photo_zone',None)is not None,contest_state)

    def unchanged_scope(self,app,members):
        return time.monotonic()<self.next_periodic and self.same_scope(app,members)

    def same_scope(self,app,members):
        # Compare the members' rows under their existing world/domain scope.
        if len(self.state_rows)!=len(app.playing):return False
        for s in members:
            account=s.identity['id']
            if app.playing.get(account)is not s or self.state_rows.get(account)!=self.transport_row(app,account,s):return False
        return True

    def publish(self,app,function,args,*,failed=False,periodic=False,exclude=frozenset(),timing=None):
        if app.config.mode!='friends'or app.registry is None:return
        name=getattr(function,'__name__','')
        if not failed and name in('manifest','relay_target'):return
        if not failed and name=='handle'and args and ignores_native_publication(args[0]):return
        now=time.monotonic()
        retired_before=self._retired_ereda
        try:
            projection_started=time.perf_counter() if timing is not None else None
            state=self.transport_state(app,exclude=exclude)
            if timing is not None:timing['publication_projection_ms']=(time.perf_counter()-projection_started)*1000
            if not failed and (periodic or name=='periodic_notifications')and now<self.next_periodic and state==self.last_state:return
            dungeons=app.world.dungeons
            ereda=getattr(app.world,'ereda',None)
            from els_server.domain.session_auxiliary import friends_auxiliary_session
            # Evaluate the original predicates against a fresh registry read.
            # The saved flag tuple is only compared with this new read when
            # deciding whether the existing immutable view can be reused.
            auth_started=time.perf_counter() if timing is not None else None
            with app.registry.enabled_snapshot() as flags:
                enabled=tuple((account,flags.get(account,False))for account in app.playing)
                if timing is not None:timing['publication_registry_ms']=(time.perf_counter()-auth_started)*1000
                # Every ordinary solo/town output is determined by these
                # current transport rows and fresh enabled flags. Mixed or
                # shared rooms still call their original publication providers.
                if (not failed and not exclude and state==self.last_state and enabled==self.last_enabled
                        and all(dungeons.room(s)is None and app.world.pvp.room(s)is None
                            and app.world.field_bosses.room(s)is None and app.world.racing.room(s)is None
                            and app.world.pet_battles.room(s)is None and app.world.weddings.room(s)is None
                            and getattr(s,'photo_zone',None)is None
                            and (ereda is None or ereda.room(s)is None) for s in app.playing.values())):
                    self.next_periodic=now+.1;self.reused+=1;return
                build_started=time.perf_counter() if timing is not None else None
                if exclude:
                    old=self.view
                    manifests={k:v for k,v in old.manifests.items()if k in exclude}
                    routes={k:v for k,v in old.routes.items()if k[0]in exclude}
                    clocks={k:v for k,v in old.clocks.items()if v[0]in exclude}
                    required={k:v for k,v in old.required.items()if k in exclude}
                    bindings={k:v for k,v in old.bindings.items()if k in exclude}
                    auxiliary={k:v for k,v in old.auxiliary.items()if v in exclude}
                    legacy=set(old.legacy&exclude)
                    ereda_runs={k:v for k,v in old.ereda_runs.items()if k in exclude}
                    solo_manifests={k:v for k,v in self.solo_manifests.items()if k in exclude}
                else:
                    manifests,routes,clocks,required={},{},{},{}
                    bindings,auxiliary,solo_manifests={},{},{}
                    legacy=set()
                    ereda_runs={}
                room_views={}
                for account,session in app.playing.items():
                    if account in exclude:continue
                    bindings[account]=session.shop_session_id
                    room=dungeons.room(session)
                    members=[s for s in room.members if room.phase!='clear'or dungeons.room(s)is room]if room is not None else[session]
                    contest=None if ereda is None else ereda.room(session)
                    if contest is not None and contest.scene.phase in ('loading','substage','active'):
                        members=contest.scene.members
                    photo=getattr(session,'photo_zone',None)
                    if photo is not None and photo['room']is not None:members=photo['room']['members']
                    wedding=app.world.weddings.room(session)
                    if wedding is not None:members=tuple(wedding.members)
                    required[account]=tuple(s.account.account_id for s in members)
                    if not flags.get(account,False):continue
                    if app.world.pvp.room(session)is not None or app.world.field_bosses.room(session)is not None:
                        legacy.add(account);continue
                    if (not session.released and not session.social_overflow and not session.coop_error
                            and friends_auxiliary_session(session)):
                        auxiliary[session.shop_session_id]=account
                    key=context(session)
                    if key is not None and not session.released and not session.coop_error:
                        from els_server.domain.equipment_chip_flow import current_lease
                        if current_lease(session):clocks[session.shop_session_id]=(account,key)
                    routing=None
                    if wedding is not None:
                        routing=wedding,app.world.weddings.routing
                    elif photo is not None and photo['room']is not None:
                        from els_server.domain.photo_zone_flow import routing as photo_routing
                        routing=photo['room'],photo_routing
                    elif contest is not None:
                        routing=contest,ereda.routing
                    else:
                        racing=app.world.racing.room(session)
                        if racing is not None:routing=racing,app.world.racing.routing
                        elif room is not None and app.world.pet_battles.room(session)is None:
                            routing=room,dungeons.routing
                    if routing is not None:
                        routing_room,produce=routing;key=id(routing_room)
                        if key not in room_views:room_views[key]=produce(app,routing_room)
                        value=room_views[key].get(account)
                        if value is not None:
                            manifest,room_routes=value
                            manifests[account]=b'\1'+json.dumps(manifest,separators=(',',':')).encode()
                            routes.update(room_routes)
                            if routing_room is contest:ereda_runs[account]=manifest['epoch']
                        continue
                    # Only the ordinary solo/empty-room manifest is reusable.
                    # Re-read all original actor/scene predicates and reject
                    # every special-room provider before using its wire bytes.
                    # Account enabled was SELECTed by this publication's fresh
                    # registry snapshot; no authorization result is cached.
                    solo_key=None
                    if (room is None and photo is None and wedding is None
                            and app.world.racing.room(session)is None
                            and app.world.pet_battles.room(session)is None
                            and app.world.pvp.room(session)is None
                            and app.world.field_bosses.room(session)is None):
                        solo_key=(id(session),session.shop_session_id,session.account.uid,
                            session.account.account_id,session.identity['id'],session.released,
                            session.coop_error,session.role,session.phase,session.enter_dungeon,
                            session.dungeon_return_pending,session.reward_run_id,
                            session in app.world.party_of,getattr(session,'dungeon_participants',None))
                        previous=self.solo_manifests.get(account)
                        if previous is not None and previous[0]==solo_key:
                            solo_manifests[account]=previous
                            if previous[1]is not None:manifests[account]=previous[1]
                            continue
                    manifest=dungeons.manifest(app,account)
                    if solo_key is not None:
                        payload=None if manifest is None else b'\1'+json.dumps(manifest,separators=(',',':')).encode()
                        solo_manifests[account]=(solo_key,payload)
                    if manifest is None:continue
                    manifests[account]=b'\1'+json.dumps(manifest,separators=(',',':')).encode()
                    for peer in manifest['peers']:
                        route=dungeons.relay_target(app,account,manifest['epoch'],peer['uid'])
                        if route is not None:routes[account,manifest['epoch'],peer['uid']]=route
            self.solo_manifests=solo_manifests
            self.last_enabled=enabled
            ended=frozenset()
            if retired_before and not exclude:
                # Only an unexcluded completed world view can retire markers.
                # A room can still exist when its relay provider returns no routes.
                live={row[-1][1] for row in state if row[-1] is not None
                      and row[-1][2] in ('loading','substage','active')}
                ended={seat for seat in retired_before if seat[1] not in live}
            view=View(*[MappingProxyType(m)for m in(manifests,routes,clocks,required,bindings,auxiliary)],
                      frozenset(legacy),MappingProxyType(ereda_runs))
            self._install_view(view,ended=ended)
        except BaseException:
            self._install_view(empty());self.solo_manifests={};self.last_enabled=None
            self.last_state=None;self.state_rows={};self.next_periodic=0.
            raise
        self.next_periodic=now+.1;self.published+=1;self.last_state=state;self.state_rows={row[0]:row for row in state}
        if timing is not None:timing['publication_build_ms']=(time.perf_counter()-build_started)*1000

@dataclass(frozen=True)
class RelayRecovery:
    binding:str
    epoch:str
    deadline:float
    task:asyncio.Task


class RealtimeAccess:
    """One registry reader for the listener, independent of the asset worker."""
    def __init__(self,app,log):
        self.app=app;self.log=log;self.enabled=frozenset();self.checked=0.;self.task=None;self.closed={};self.lost_relays={}
        self.ereda_recoveries={}
        self.updated=asyncio.Event()
        self.executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix='els-realtime-auth')
    async def refresh(self):
        def read():
            from els_server.storage.read_scope import committed_reads
            with committed_reads(connections=self.app.read_connections):
                return self.app.registry.enabled_flags(),time.monotonic()
        flags,checked=await asyncio.get_running_loop().run_in_executor(self.executor,read)
        self.enabled=frozenset(account for account,enabled in flags.items() if enabled);self.checked=checked
        registered=flags.keys();self.closed={a:s for a,s in self.closed.items()if a in registered or a in self.app.realtime.view.bindings}
        self.lost_relays={a:s for a,s in self.lost_relays.items()if a in registered or a in self.app.realtime.view.bindings}
        for account,recovery in tuple(self.ereda_recoveries.items()):
            if self.ereda_epoch(account,recovery.binding)!=recovery.epoch:
                self.ereda_recoveries.pop(account)
                recovery.task.cancel()
        self.updated.set();self.updated.clear()
    async def start(self):
        await self.refresh()
        async def poll():
            while True:
                await asyncio.sleep(.1);await self.refresh()
        self.task=asyncio.create_task(poll(),name='realtime-account-registry')
        def done(task):
            self.updated.set();self.updated.clear()
            if not task.cancelled()and task.exception():
                self.enabled=frozenset();self.log('realtime_registry_failed',error=type(task.exception()).__name__)
        self.task.add_done_callback(done)
    def denial(self,account,view):
        members=view.required.get(account,(account,))
        epoch=view.ereda_runs.get(account)
        retired=self.app.realtime._retired_ereda
        if epoch is not None and retired:
            if account in self.closed and self.closed[account]==view.bindings.get(account):return 'session_closed'
            if (account,epoch) in retired:return 'ereda_seat_retired'
            members=tuple(member for member in members if (member,epoch) not in retired)
        for member in members:
            if member in self.closed and self.closed[member]==view.bindings.get(member):return 'session_closed'
            if member in self.lost_relays and self.lost_relays[member]==view.bindings.get(member):return 'relay_lost'
        if self.task is not None and self.task.done():
            return 'registry_reader_failed'
        if time.monotonic()-self.checked>.5:return 'registry_snapshot_expired'
        if account not in self.enabled:return 'account_disabled'
        if any(member not in self.enabled for member in members):return 'member_disabled'
        return None
    async def wait_current(self,account):
        # The caller bounds this wait and retains only its current frame.
        # No stale authorization, packet replay or business-worker polling.
        while self.denial(account,self.app.realtime.view)=='registry_snapshot_expired':
            await self.updated.wait()

    def allowed(self,account,view):
        return self.denial(account,view)is None
    def close_session(self,session):
        account=session.identity['id']
        if self.app.realtime.view.bindings.get(account)==session.shop_session_id:self.closed[account]=session.shop_session_id
    def binding(self,account):return self.app.realtime.view.bindings.get(account)
    def ereda_epoch(self,account,binding):
        state=self.app.realtime;view=state.view
        epoch=view.ereda_runs.get(account)
        if view.bindings.get(account)==binding and (account,epoch) not in state._retired_ereda:return epoch
        return None
    def relay_open(self,account):
        view=self.app.realtime.view
        binding=view.bindings.get(account)
        epoch=self.ereda_epoch(account,binding)
        recovery=self.ereda_recoveries.get(account)
        if recovery is not None:
            if (recovery.binding,recovery.epoch)==(binding,epoch) and time.monotonic()>=recovery.deadline:
                # The authority worker may still be settling the expired seat.
                return PENDING
            self.ereda_recoveries.pop(account)
            recovery.task.cancel()
        self.lost_relays.pop(account,None)
        return binding if epoch is not None else None
    def relay_closed(self,account,binding,*,ereda_epoch=None):
        epoch=self.ereda_epoch(account,binding)
        if ereda_epoch is not None and epoch!=ereda_epoch:return
        if binding is not None:self.lost_relays[account]=binding
        if epoch is not None:self._begin_ereda_recovery(account,binding,epoch)
    async def handle_relay_loss(self,account,binding,*,ereda_epoch=None):
        from els_server.friends_relay import relay_lost_current
        epoch=self.ereda_epoch(account,binding)
        if ereda_epoch is not None and epoch!=ereda_epoch:return
        if epoch is None:
            await self.app.call(relay_lost_current,self.app,account,binding)
            return
        self._begin_ereda_recovery(account,binding,epoch)

    def _begin_ereda_recovery(self,account,binding,epoch):
        from els_server.domain.traffic_updates import current
        previous=self.ereda_recoveries.get(account)
        if previous is not None:
            if (previous.binding,previous.epoch)==(binding,epoch):return
            previous.task.cancel()
        deadline=time.monotonic()+current().relay_reconnect_seconds
        task=asyncio.create_task(self._expire_ereda_relay(account,binding,epoch,deadline),
                                 name='ereda-relay-recovery')
        self.ereda_recoveries[account]=RelayRecovery(binding,epoch,deadline,task)

    async def _expire_ereda_relay(self,account,binding,epoch,deadline):
        from els_server.friends_relay import relay_lost_current
        try:
            await asyncio.sleep(max(0.,deadline-time.monotonic()))
            recovery=self.ereda_recoveries.get(account)
            if (recovery is not None and recovery.task is asyncio.current_task()
                    and self.ereda_epoch(account,binding)==epoch):
                await self.app.call(relay_lost_current,self.app,account,binding,ereda_epoch=epoch)
        except Exception as error:
            self.log('ereda_relay_recovery_failed',error=type(error).__name__)
        finally:
            recovery=self.ereda_recoveries.get(account)
            if (recovery is not None and recovery.task is asyncio.current_task()
                    and self.ereda_epoch(account,binding)!=epoch):
                self.ereda_recoveries.pop(account)

    def target_enabled(self,account):
        return self.allowed(account,self.app.realtime.view)
    def manifest(self,account):
        view=self.app.realtime.view
        reason=self.denial(account,view)
        # Never forward with stale authorization. Await the independent refresh
        # without turning temporary reader/scheduler delay into a lost session.
        if reason=='registry_snapshot_expired':return PENDING
        if reason=='ereda_seat_retired':return EMPTY
        if reason=='relay_lost' and account in view.ereda_runs:return PENDING
        if reason=='session_closed':return SESSION_CLOSED
        if reason is not None:raise ValueError('Realtime account authorization unavailable: '+reason)
        return LEGACY if account in view.legacy else view.manifests.get(account,EMPTY)
    def route(self,account,epoch,target,*,view=None):
        state=self.app.realtime
        if view is None:view=state.view
        elif view is not state.view and view.ereda_runs.get(account)==epoch:return None
        retired=state._retired_ereda
        if (account,epoch) in retired:return None
        if not self.allowed(account,view):return None
        if account in view.legacy:return LEGACY
        route=view.routes.get((account,epoch,target))
        if route is None or route[0]not in self.enabled or (route[0],epoch) in retired:return None
        return route
    def enqueue_ereda(self,account,epoch,target,route,destination,packet):
        # Linearize a queued datagram with the worker retiring its seat.
        # PacketQueue.put is synchronous and never performs network I/O.
        state=self.app.realtime
        with state._ereda_lock:
            view=state.view
            if (view.ereda_runs.get(account)!=epoch or self.route(account,epoch,target,view=view)!=route
                    or not self.allowed(route[0],view)):
                return False
            destination.put(packet)
            return True
    def clock(self,session):
        view=self.app.realtime.view;row=view.clocks.get(session.shop_session_id)
        return row[1]if row is not None and self.allowed(row[0],view)else None
    def auxiliary(self,session,event):
        from els_server.domain.session_auxiliary import auxiliary_envelope,dungeon_report_noop,preentry_auxiliary
        if event.kind == 0x7d0:
            from els_server.domain.social_actions import report
            if report(session,event):
                if not self.app.world.social_actions.skip(session,event.payload):
                    return False
                view=self.app.realtime.view
                account=session.identity['id']
                return (view.bindings.get(account)==session.shop_session_id
                        and self.allowed(account,view))
        if session.phase in ('map_loading','square_accepted'):
            if not preentry_auxiliary(session,event):
                return False
            view=self.app.realtime.view
            account=session.identity['id']
            binding=view.bindings.get(account)
            return binding is not None and binding==session.shop_session_id and self.allowed(account,view)
        if not (auxiliary_envelope(event) or dungeon_report_noop(session,event)):
            return False
        view=self.app.realtime.view;account=view.auxiliary.get(session.shop_session_id)
        return account is not None and self.allowed(account,view)
    async def close(self):
        if self.task:self.task.cancel();await asyncio.gather(self.task,return_exceptions=True)
        recoveries=tuple(recovery.task for recovery in self.ereda_recoveries.values())
        for recovery in recoveries:recovery.cancel()
        if recoveries:await asyncio.gather(*recoveries,return_exceptions=True)
        self.executor.shutdown(wait=True,cancel_futures=True)
