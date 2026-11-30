"""Friends-only town membership and bounded, authenticated cross-session mail.

All methods run in Application's single worker. The transport owns encryption,
sequence numbers and socket writes; no foreign session's packet is pre-encoded.
"""
from collections import deque
from threading import RLock
import time
from els_server.protocol import social_messages as wire
from els_server.domain.local_session import SessionOrderError
from els_server.domain.social_lobby import party_actor


def _invite_actor(session):
    return (session.account,session.account.uid,session.shop_session_id)


def _invite_actors_current(invite,target):
    return invite['inviter_actor']==_invite_actor(invite['inviter']) and invite['target_actor']==_invite_actor(target)


class Mailbox:
    MAX_EVENTS = 256
    MAX_BYTES = 256 * 1024

    def __init__(self,on_pending=None):
        self.messages=deque()
        self.moves={}
        self.bytes=0
        self.lock=RLock()
        self.on_pending=on_pending
        self.prophecy_events=0
        self.prophecy_bytes=0

    def append(self,message,move_uid=None):
        ordered=(move_uid is not None and message.kind in (0x22e,0x503)
                 and wire.has_custom_motion(message.payload,24))
        transient=move_uid is not None and not ordered
        with self.lock:
            empty=not self.messages and not self.moves
            first_message=not transient and not self.messages
            first_move=transient and not self.moves
            self._append(message,move_uid,ordered=ordered)
        if (empty or first_message or first_move)and self.on_pending is not None:self.on_pending(transient)

    def _append(self,message,move_uid,*,ordered=False):
        size=len(message.payload)
        old=self.moves.get(move_uid) if move_uid is not None else None
        count=len(self.messages)+len(self.moves)+(0 if old is not None else 1)
        total=self.bytes+size-(len(old.payload) if old is not None else 0)
        # Admission is atomic: a failed replacement retains the original move
        # object, queue order and byte accounting for the teardown path.
        if (count-self.prophecy_events>self.MAX_EVENTS or total-self.prophecy_bytes>self.MAX_BYTES):
            if move_uid is not None or not self._reserve_prophecy(message,size):
                raise SessionOrderError('Social consumer is too slow')
        if move_uid is not None and not ordered:self.moves[move_uid]=message
        else:
            # The action supersedes an older position for this actor. A
            # later position can still drain after the action in queue order.
            if old is not None:del self.moves[move_uid]
            self.messages.append(message)
        self.bytes=total

    def _reserve_prophecy(self,message,size):
        from els_server.gameplay_progress import AlphaMissileRetirement, ProphecyCircleNotice, ProphecyCircleRetirement

        if self.prophecy_events>=self.MAX_EVENTS or self.prophecy_bytes+size>self.MAX_BYTES:
            return False
        if not isinstance(message,(AlphaMissileRetirement,ProphecyCircleRetirement)):
            if not isinstance(message,ProphecyCircleNotice) or not any(
                    isinstance(event,ProphecyCircleRetirement) and event.origin[:5]==message.origin[:5]
                    for event in self.messages):
                return False
        # Keep original retirement notices and their related updates in this FIFO.
        self.prophecy_events+=1
        self.prophecy_bytes+=size
        return True

    def try_extend(self, messages):
        with self.lock:
            size = sum(len(message.payload) for message in messages)
            if (len(self.messages) + len(self.moves) + len(messages) - self.prophecy_events > self.MAX_EVENTS
                    or self.bytes + size - self.prophecy_bytes > self.MAX_BYTES):
                return False
            first_message = not self.messages
            self.messages.extend(messages)
            self.bytes += size
        if first_message and messages and self.on_pending is not None:
            self.on_pending(False)
        return True

    def drain(self):
        with self.lock:return self._drain()

    def _drain(self):
        values=list(self.messages)+list(self.moves.values())
        self.messages.clear()
        self.moves.clear()
        self.bytes=0
        self.prophecy_events=0
        self.prophecy_bytes=0
        return values


def _invite_target(world, session, uid, name):
    app = getattr(session, 'application', None)
    if app is None:
        return next((peer for peer, key in world.members.items()
                     if uid in (0, peer.account.uid) and party_actor(world, peer)
                     and world.towns[key][peer][0]['name'] == name), None)
    from els_server.storage.friend_state import character
    from els_server.storage.read_scope import snapshot_connection
    try:
        with snapshot_connection(session.account.store.path) as db:
            actor = character(db, uid=uid or None, name=name)
    except ValueError:
        return None
    peer = app.playing.get(actor['account_id'])
    if (peer is not None and peer.account.uid == actor['uid'] and actor['name'] == name
            and party_actor(world, peer) and app.registry.enabled(actor['account_id'])):
        return peer
    return None


class FriendsWorld:
    def __init__(self):
        self.towns={};self.members={};self.parties={};self.party_of={}
        self.public_equipment={}
        self.invitations={};self.next_party=900001
        from els_server.domain.player_trade_flow import PlayerTrades
        self.player_trades=PlayerTrades(self)
        self.recruitment_candidates={};self.recruitment_cleanup_errors=deque(maxlen=32)
        from els_server.domain.friends_dungeon import FriendsDungeons
        self.dungeons=FriendsDungeons(self)
        from els_server.domain.field_boss import FieldBosses
        self.field_bosses=FieldBosses(self)
        from els_server.domain.friends_pvp import FriendsPVP
        self.pvp=FriendsPVP(self)
        self.ereda=None
        from els_server.domain.pet_battle_flow import PetBattles
        self.pet_battles=PetBattles(self)
        from els_server.domain.friends_racing import FriendsRacing
        self.racing=FriendsRacing(self)
        from els_server.domain.mentor_flow import Mentors
        self.mentors=Mentors(self)
        from els_server.domain.wedding_rooms import Weddings
        self.weddings=Weddings(self)
        from els_server.domain.relationship_summon import Summons
        self.relationship_summons=Summons(self)
        from els_server.domain.two_seat_flow import TwoSeats
        self.two_seats=TwoSeats(self)
        from els_server.domain.social_actions import SocialActions
        self.social_actions=SocialActions(self)

    def disconnect(self,session):
        from els_server.cleanup import cleanup_all
        from els_server.domain.housing_social import disconnect as housing_disconnect
        from els_server.domain.guild_agit_flow import disconnect as guild_disconnect
        from els_server.domain.photo_zone_flow import disconnect as photo_disconnect
        from els_server.domain.friend_flow import disconnect as friend_disconnect
        ereda=getattr(self,'ereda',None)
        cleanup_all(lambda:housing_disconnect(session),lambda:self.weddings.disconnect(session),lambda:self.player_trades.disconnect(session),lambda:photo_disconnect(session),lambda:friend_disconnect(session),lambda:self.mentors.disconnect(session),lambda:self.racing.disconnect(session),lambda:self.pet_battles.disconnect(session),lambda:self.pvp.disconnect(session),lambda:guild_disconnect(session), lambda:self.field_bosses.detach(session),
            lambda:ereda.disconnect(session)if ereda is not None else None,
            lambda:self.leave(session),lambda:self.leave_party(session),lambda:self.clear_party_invites(session))

    def clear_party_invites(self,session):
        self.invitations={target:invite for target,invite in self.invitations.items()
            if target is not session and invite['inviter'] is not session}

    def party_snapshot(self,party,reset=False):
        from els_server.domain.normal_party import roster_events
        notices=roster_events(party,reset=reset)
        for member in list(party['members']):
            for notice in notices:self.send(member,notice)

    def bind_initial_party_invites(self,party,accepted):
        # Other invitations already sent by this leader for the same selection
        # belong to the newly created room once the first player accepts.
        for target,pending in self.invitations.items():
            if (pending['inviter'] is party['leader'] and pending['party'] is None
                and _invite_actors_current(pending,target)
                and pending['ordinary_selection']==accepted['ordinary_selection']
                and pending['raid_dungeon']==accepted['raid_dungeon']
                and pending.get('union_selection')==accepted.get('union_selection')):
                pending['party']=party

    def leave_party(self,session):
        from els_server.cleanup import cleanup_all
        from els_server.domain.party_recruitment import invalidate
        from els_server.domain.union_party import active_roster,close_inactive_attempt
        current=self.party_of.get(session)
        preserve=bool(current and active_roster(current))
        def challenge():
            if current and current.get('union_runs'):
                for room in tuple(current['union_runs'].values()):
                    self.dungeons.interrupt_striker(room,session)
            if current and current.get('union_party') and current.get('challenge'):
                if preserve:
                    current.pop('challenge_cancel_pending',None)
                    current.pop('union_selections',None)
                else:close_inactive_attempt(current)
                return
            if current and (current.get('challenge') or current.get('challenge_pending')):
                from els_server.domain.group_challenge import cancel
                cancel(self,current)
        def membership():
            from els_server.domain.party_recruitment import leave as leave_recruitment
            handled=not preserve and leave_recruitment(self,session,forced=True)
            if handled:return
            party=self.party_of.pop(session,None)
            if party is None:return
            party['members'].remove(session);party['ready'].discard(session)
            from els_server.domain.normal_party import ordinary
            if ordinary(party):party['ready'].clear();party.pop('admission',None)
            remaining=list(party['members'])
            # Complete the original membership changes before optional notices.
            dissolved=not remaining or len(remaining)<2 and not preserve
            if dissolved:
                for other in remaining:self.party_of.pop(other,None)
                self.parties.pop(party['id'],None)
            else:
                if party['leader'] is session:party['leader']=remaining[0]
                if party.get('union_party'):
                    from els_server.domain.union_party import reconcile
                    reconcile(party)
            def removed(member):self.send(member,wire.party_removed(session.account.uid))
            notices=[lambda:removed(session)]
            if dissolved:notices.extend(lambda other=other:removed(other) for other in remaining)
            else:notices.append(lambda:self.party_snapshot(party,reset=True))
            cleanup_all(*notices)
        from els_server.domain.party_entry_consent import cancel
        if current:cancel(self.dungeons,current,failed=session)
        cleanup_all(lambda:invalidate(self,session), challenge,
            lambda:self.dungeons.detach(session), membership)

    def party_request(self,session,event,*,display_power=None):
        if event.event_id==0x202 and event.kind==0x38e:
            from els_server.domain.normal_party import observe_town_vitals
            observe_town_vitals(self,session,event)
        if event.event_id==0x202 and event.kind==0xa45:
            from els_server.domain.party_type import change
            return change(self,session,event)

        def invite_failed(result=210):
            return [wire.party_invite_ack(result=result)]

        def join_failed(result=216):
            return [wire.party_join_failed(result)]

        # Pet invitations use this same original PartyManager. They are routed
        # before ordinary party requests and exclusively own its UI lifecycle.
        if event.kind in (0x136,0x139) and self.pet_battles.busy(session):
            return invite_failed() if event.kind==0x136 else join_failed()
        from els_server.domain import party_recruitment
        result=party_recruitment.handle(self,session,event,display_power=display_power)
        if result is not None:return result
        kind=event.kind
        current=self.party_of.get(session,{})
        result_leave=False
        if (event.event_id==0x202 and kind==0x13f and current and event.payload==wire.i32(0x72)
            and session.client_build=='dx11_260923' and session.phase=='map_loading'
            and session.clear_notified and session.dungeon_return_pending
            and session.dungeon_end_payload is not None
            and event.performers in ((),(0,)) and event.uid==event.target_uid==2**64-1
            and event.payload_mode==0):
            # The result-screen leave-party request follows the native 67/68
            # exit and precedes 225/227, before the actor is back in town.
            from els_server.domain.equipment_chip_flow import current_lease
            result_leave=current_lease(session)
        if event.event_id==0x202 and current.get('recruitment') and not (current.get('union_party') and current.get('challenge')):
            if kind==0x13f and not result_leave:
                if len(event.payload)!=4:return []
                return party_recruitment.leave(self,session)
            if kind==0x145:return party_recruitment.select(self,session,event)
        if event.event_id==0x202 and kind==0xaa1:
            from els_server.domain.union_party import edit
            return edit(self,session,event)
        if event.event_id==0x202 and kind in (0x14e,0x151):
            from els_server.domain.party_commands import handle
            return handle(self,session,event)
        if event.event_id==0x202 and kind==0x145:
            if self.party_of.get(session,{}).get('union_party'):
                from els_server.domain.union_party import select
            else:
                from els_server.domain.party_selection import select
            return select(self,session,event)
        if kind not in (0x136,0x139,0x13f,0x14c):return None
        if not result_leave and not party_actor(self,session):
            return invite_failed() if kind==0x136 else join_failed() if kind==0x139 else []
        if self.party_of.get(session,{}).get('solo_challenge') and kind in (0x136,0x139):
            return invite_failed() if kind==0x136 else join_failed()
        if kind==0x136:
            now=time.monotonic()
            while session.invite_times and now-session.invite_times[0]>=30:session.invite_times.popleft()
            if len(session.invite_times)>=5:return invite_failed()
            try:
                request=wire.party_invite_request(event.payload,settings=True)
                uid,name,requested=(request[k] for k in ('uid','name','dungeon'))
            except (ValueError,UnicodeError):return invite_failed()
            target = _invite_target(self, session, uid, name)
            party=self.party_of.get(session)
            from els_server.domain.raid_party import raid_definition,capacity
            raid=raid_definition(requested) if request['kind']!=6 and not (party and party.get('union_party')) else None
            if raid is None and party and party.get('raid_party'):
                requested=party['dungeon']
                raid=raid_definition(requested)
            if request['kind']==3 and raid is None and not (party and party.get('raid_party')):
                return invite_failed()
            if party is not None:
                if party['leader'] is not session:return invite_failed(225)
                if (party['run'] is not None or party.get('challenge_pending')
                    or party.get('challenge') and not (request['kind']==6 and party.get('union_party'))):return invite_failed()
                if raid and party.get('recruitment') and not party.get('raid_party'):return invite_failed()
            # A request naming a current raid can create/promote that room;
            # ordinary invitations keep their existing four-player bound.
            if raid and (party is None or party['leader'] is session and party['run'] is None):
                existing=party['members'] if party else [session]
                if not all(party_actor(self,s) for s in existing):return invite_failed()
                if party is not None and party.get('raid_party') and party['dungeon']!=requested:return invite_failed()
            else:raid=None
            maximum=raid['maximum'] if raid and not (party and party.get('raid_party')) else capacity(party) if party else 4
            if party is not None and len(party['members'])>=maximum:return invite_failed(215)
            if target is None:return invite_failed()
            if target in self.party_of:return invite_failed(1100)
            pending=self.invitations.get(target)
            if (target is session or self.pet_battles.busy(target)
                or pending and pending['expires']>now and _invite_actors_current(pending,target)):return invite_failed()
            ordinary_selection=None;union_selection=None
            if request['kind']==6 or party and party.get('union_party'):
                from els_server.domain.union_party import invite_selection
                union_selection=invite_selection(self,session,target,party,request)
                if union_selection is None:return invite_failed()
            elif not raid and not (party and party.get('raid_party')):
                from els_server.domain.normal_party import invite_selection
                ordinary_selection=invite_selection(self,session,target,party,request)
                if ordinary_selection is None:return invite_failed()
            from els_server.domain.raid_native_power import remember_party_display
            from els_server.gm_runtime import prepare_mailbox,publish_mailboxes
            from els_server.protocol.protocol_codec import encode_event
            response=[wire.party_invite_ack(target.account.character())]
            notice=wire.party_invited(session.account.character(),target.account.character(),
                kind=3 if raid or party and party.get('raid_party') else request['kind'])
            with target.mailbox.lock:
                if target.released or target.social_overflow:return invite_failed()
                try:
                    encode_event(response[0])
                    box=prepare_mailbox(target,[notice])
                    remember_party_display(session,display_power)
                except ValueError:return invite_failed()
                session.invite_times.append(now)
                self.invitations[target]={'inviter':session,'inviter_actor':_invite_actor(session),'target_actor':_invite_actor(target),
                    'expires':now+30,'party':party,'raid_dungeon':requested if raid else None,'ordinary_selection':ordinary_selection,'union_selection':union_selection,
                    'rejoin_attempt':party['challenge']['attempt'] if party and union_selection is not None and party.get('challenge') else None}
                publish_mailboxes([(target,box)])
            return response
        if kind==0x139:
            try:first,second,accepted=wire.party_answer_request(event.payload)
            except ValueError:return join_failed()
            invite=self.invitations.get(session)
            if invite is None or not _invite_actors_current(invite,session):return join_failed()
            inviter=invite['inviter'];uids={session.account.uid,inviter.account.uid}
            # Native 2D60E80 puts the inviter UID first and a zero reserved
            # qword second. The authenticated receiver and pending invitation
            # bind the target; zero never selects another session.
            native_identity=first==inviter.account.uid and second==0
            if (not native_identity and {first,second}!=uids or invite['expires']<time.monotonic() or not party_actor(self,inviter)
                or self.pet_battles.busy(inviter) or session in self.party_of or self.party_of.get(inviter) is not invite['party']):return join_failed()
            if not accepted:
                self.invitations.pop(session)
                self.send(inviter,wire.party_join_failed(219))
                return []
            if invite.get('union_selection') is not None:
                from els_server.domain.union_party import accept
                return accept(self,session,invite,display_power=display_power)
            if invite.get('ordinary_selection') is not None:
                from els_server.domain.normal_party import accept
                return accept(self,session,invite,display_power=display_power)
            party=invite['party']
            from els_server.domain.raid_party import raid_definition,capacity
            requested=invite.get('raid_dungeon');raid=raid_definition(requested) if requested is not None else None
            if (requested is not None and raid is None or party is not None and (party['run'] is not None or party.get('challenge') or party.get('challenge_pending'))):return join_failed()
            existing=party['members'] if party else [inviter]
            if (party is not None and party['leader'] is not inviter or any(not party_actor(self,m) for m in existing)):
                return join_failed()
            if party is None:
                after=dict(id=self.next_party,leader=inviter,dungeon=requested,run=None,raid_party=True)
            else:
                after=dict(party)
            if raid and party is not None:
                if party.get('raid_party') and party['dungeon']!=requested:return join_failed()
                after.update(raid_party=True,dungeon=requested)
            if len(existing)>=capacity(after):return join_failed(215)
            after.update(members=[*existing,session],ready=set())
            after.pop('admission',None)
            from els_server.domain.normal_party import publish_join
            return publish_join(self,session,invite,after,display_power=display_power)
        if kind==0x13f:
            if len(event.payload)!=4:return []
            if self.party_of.get(session,{}).get('union_runs'):
                from els_server.protocol.protocol_codec import Event
                return [Event(0x201,kind=0x140,payload=wire.i32(21))]
            if self.party_of.get(session,{}).get('solo_challenge'):
                from els_server.domain.challenge_flow import store
                store(session).abandon()
            self.leave_party(session)
            from els_server.protocol.protocol_codec import Event
            return [Event(0x201,kind=0x140,payload=bytes(4))]
        if kind==0x14c:
            party=self.party_of.get(session)
            if party and (party.get('union_party') or party.get('challenge')):
                # Those modes own a separate existing admission state machine.
                from els_server.domain.raid_native_power import request as native_power_request
                try:ready_payload=native_power_request(session,event.payload,fresh=True)
                except ValueError:return []
                if len(ready_payload)!=5 or ready_payload[0] not in (0,1):return []
                ready=bool(ready_payload[0])
                if ready!=(session in party['ready']):party.pop('admission',None)
                if ready:party['ready'].add(session)
                else:party['ready'].discard(session)
                for other in party['members']:self.send(other,wire.party_ready_notice(session.account.uid,ready))
                return []
            from els_server.domain.party_entry_consent import reply
            return reply(self.dungeons,session,event)

    def room(self,session):return self.towns.get(self.members.get(session),{})

    def current_location(self, session, event):
        from els_server.domain.equipment_engrave_flow import current_lease
        if (session.client_build!='dx11_260923' or not session.item_test or 0x28 not in session.completed
                or not current_lease(session) or event.performers!=(0,)
                or event.uid!=event.target_uid or event.uid!=2**64-1 or event.payload_mode!=0):
            return []
        page=wire.location_page_request(event.payload)
        if page is None:return []
        characters=[]
        if (session.phase=='town_ready' and session.pending_map==session.active_map
                and self.members.get(session)==(1,session.active_map)):
            for peer,(character,_,_) in self.room(session).items():
                if (peer is not session and current_lease(peer) and peer.phase=='town_ready'
                        and peer.active_map==session.active_map and peer.pending_map==session.active_map):
                    characters.append(character)
        characters.sort(key=lambda row:row['uid'])
        size=wire.LOCATION_PAGE_SIZE
        pages=max(1,(len(characters)+size-1)//size)
        page=min(page,pages)
        start=(page-1)*size
        return [wire.location_page(pages,page,characters[start:start+size])]

    def send(self,session,message,move_uid=None):
        # Queue replacements retain this actor lock. A sender that waited for
        # it must resolve the current queue after admission, not append to the
        # retired object captured before the wait.
        with session.mailbox.lock:
            if session.released or getattr(session,'social_overflow',False):return
            try:session.mailbox.append(message,move_uid)
            except SessionOrderError:session.social_overflow=True

    def leave(self,session):
        session.native_social_action=None
        self.two_seats.retire(session)
        self.relationship_summons.cancel(session)
        self.public_equipment.pop(session,None)
        from els_server.cleanup import cleanup_all
        from els_server.domain.party_recruitment import invalidate
        def membership():
            key=self.members.pop(session,None)
            if key is None:return
            session.__dict__.pop('town_party_vitals',None)
            session.guild_banner=None
            room=self.towns[key];room.pop(session,None)
            try:
                notice=wire.town_members(removed=[session.account.uid])
                # An admitted group already owns dungeon-loading actors even
                # while its old town membership is being removed in order.
                cleanup_all(*(lambda other=other:self.send(other,notice) for other in list(room)
                    if other.phase=='town_ready'))
            finally:
                if not room:self.towns.pop(key,None)
        cleanup_all(lambda:invalidate(self,session), membership)

    def synchronize(self,session,*,own=None):
        if session.phase=='dungeon_loading' and getattr(session,'housing_dungeon_origin',None) is not None:
            from els_server.domain.housing_dungeon import depart
            depart(self,session)
        if session.phase=='dungeon_loading' and getattr(session,'guild_agit',None) is not None:
            # Solo and committed group starts have now left the guild scene.
            from els_server.domain.guild_agit_flow import disconnect
            session.guild_agit_dungeon_origin=session.guild_agit
            source=session.guild_agit_dungeon_origin['source']
            session.active_map=session.pending_map=source
            disconnect(session)
        elif session.phase in ('town_ready','channels_ready','closing') and session.guild_agit_dungeon_origin is not None:
            session.guild_agit_dungeon_origin=None
        self.two_seats.synchronize(session)
        self.social_actions.synchronize(session)
        self.player_trades.synchronize(session)
        key=(1,session.active_map) if session.role=='game' and session.phase=='town_ready' else None
        if key==self.members.get(session):return
        self.leave(session)
        if key is None:return
        room=self.towns.setdefault(key,{})
        if own is None:
            own=(session.account.character(),session.account.get_location(),session.account.get_inventory_snapshot(equipped_only=True)['items'])
        # Existing login/227 initializes the local actor. Only peer records
        # travel here, avoiding a second restore of the local player.
        from els_server.domain.character_custom import restored as custom_restored
        from els_server.domain.guild_banner_flow import restored as banner_restored
        from els_server.storage.characters import public_custom_views
        peers=tuple(room.items());added=[];custom=[]
        views=public_custom_views((other.account.characters,other.account.uid)for other,_ in peers)
        for (other,(character,location,items)),current in zip(peers,views):
            if current['uid']==character['uid']==other.account.uid:
                added.append((dict(character,**current),location,self._public_equipment(other,items)))
                custom.extend(custom_restored(current))
                custom.extend(banner_restored(other,room))
        self.send(session,wire.prepared_town_members(added=added))
        for event in custom:self.send(session,event)
        if peers:
            notice=wire.prepared_town_members(added=[(own[0],own[1],self._public_equipment(session,own[2]))])
            own_custom=custom_restored(own[0])
            for other,_ in peers:
                self.send(other,notice)
                for event in own_custom:self.send(other,event)
        room[session]=own;self.members[session]=key
        for event in self.social_actions.snapshot(session,(other for other,_ in peers)):
            self.send(session,event)
        from els_server.domain.normal_party import send_town_party_vitals
        send_town_party_vitals(self,session)

    def _public_equipment(self,session,items):
        # These are the room's existing committed appearance DTOs. Reuse
        # only their encoded worn vector; position/class/title stay fresh.
        # Any field change runs the original encoder before replacing it.
        from els_server.storage.read_scope import _copy_projection
        worn=[item for item in items if item['group']==9]
        previous=self.public_equipment.get(session)
        if previous is not None and previous[0]==worn:return previous[1]
        body=wire.appearance_equipment(worn)
        self.public_equipment[session]=(_copy_projection(worn),body)
        return body

    def moved(self,session,payload):
        room=self.room(session)
        if session not in room:return
        character,_,items=room[session]
        room[session]=(character,session.account.get_location(),items)
        message=wire.town_movement(session.account.uid,payload,partner_uid=self.two_seats.partner_uid(session))
        for other in list(room):
            if other is not session:self.send(other,message,session.account.uid)

    def appearance_changed(self,session):
        room=self.room(session)
        if session not in room:return
        before=room[session]
        current=(session.account.character(),session.account.get_location(),session.account.get_inventory_snapshot(equipped_only=True)['items'])
        if before==current:return
        # Compare the actual public projection: a bag-only expiration must not
        # reconstruct an unchanged remote actor. Never apply anything to self.
        before_wire=wire.town_member(*before)
        current_wire=wire.town_member(*current)
        if before_wire==current_wire:
            room[session]=current
            return
        notice=wire.town_members(added=[current],removed=[session.account.uid])
        # Encode before changing the published projection cache. A rejected
        # instance must not suppress the next qualified refresh attempt.
        room[session]=current
        from els_server.domain.character_custom import restored as custom_restored
        from els_server.domain.guild_banner_flow import restored as banner_restored
        custom=custom_restored(current[0])+banner_restored(session,room)
        for other in list(room):
            if other is not session:
                self.send(other,notice)
                for event in custom:self.send(other,event)

    def custom_changed(self,session,messages):
        from els_server.domain.character_custom import admitted
        if not admitted(session,appearance=True):return
        notices=[e for e in messages if e.event_id==0x201 and e.kind==0x18e and len(e.payload)>=16 and int.from_bytes(e.payload[:8],'big')==session.account.uid]
        if not notices:return
        if session.phase in ('guild_agit_ready','housing_ready'):
            from els_server.domain.social_lobby import room_ready
            if session.phase=='guild_agit_ready':
                guild=session.guild_agit['guild']
                peers=(peer for peer in session.application.playing.values()
                       if peer.phase=='guild_agit_ready' and peer.guild_agit and peer.guild_agit['guild']==guild)
            else:
                from els_server.domain.housing_social import context,occupants
                peers=occupants(session,context(session)[0],ready=True)
            for peer in peers:
                if peer is not session and room_ready(peer):
                    for notice in notices:self.send(peer,notice)
            return
        room=self.room(session)
        if session not in room or room[session][0]['uid']!=session.account.uid:return
        current=(session.account.character(),session.account.get_location(),session.account.get_inventory_snapshot(equipped_only=True)['items'])
        room[session]=current
        for other in list(room):
            if other is not session and other.role=='game' and other.phase=='town_ready' and other.active_map==session.active_map:
                for event in notices:self.send(other,event)

    def chat(self,session,event):
        training=False
        if session.phase=='map_loading':
            from els_server.domain.npc_training_flow import active as training_active
            from els_server.domain.town_travel_flow import _ordinary_actor
            training=training_active(session) and _ordinary_actor(session)
        field_voice=(session.phase=='field_active' and event.payload[:1]==bytes((wire.QUICK_VOICE_CHANNEL,)))
        if session.role!='game' or not (training or field_voice or session.phase in ('town_ready','dungeon_active','guild_agit_ready','housing_ready','photo_zone_admitted','wedding_hall')):return [wire.chat_ack(2)]
        now=time.monotonic()
        while session.chat_times and now-session.chat_times[0]>=5:session.chat_times.popleft()
        if len(session.chat_times)>=5:return [wire.chat_ack(171)]
        try:
            request=wire.chat_request(event.payload,details=True)
            channel,text=request['channel'],request['text']
        except (ValueError,UnicodeError) as error:
            from els_server.diagnostic_evidence import record_rejection
            record_rejection(error)
            return [wire.chat_ack(232 if str(error)=='Whisper recipient missing' else 75)]
        if channel==wire.QUICK_VOICE_CHANNEL:
            from els_server.domain.dungeon_chat import quick_voice
            return quick_voice(self,session,text,now)
        if training:
            if channel!=0:return [wire.chat_ack(2)]
            notice=wire.chat_notice(session.account.character(),session.identity['id'],text,0)
            session.chat_times.append(now)
            self.send(session,notice)
            return [wire.chat_ack()]
        if channel==4:
            from els_server.domain.whisper import handle
            return handle(self,session,request,now)
        if channel==7:
            from els_server.domain.whisper import relationship
            return relationship(session,request,now)
        if channel==0 and session.phase=='photo_zone_admitted':
            from els_server.domain.photo_zone_flow import chat
            return chat(session,text,now)
        if channel==0 and session.phase=='wedding_hall':
            return self.weddings.chat(session,text,now)
        if channel==0 and session.phase=='dungeon_active':
            from els_server.domain.dungeon_chat import handle
            return handle(self,session,text,now)
        if channel==3:
            from els_server.domain.guild_chat import deliver
            return deliver(self,session,text,now)
        if channel==0 and session.phase=='housing_ready':
            from els_server.domain.housing_social import chat
            return chat(session,text,now)
        if channel==0 and session.phase=='guild_agit_ready':
            from els_server.domain.guild_chat import deliver
            return deliver(self,session,text,now,channel=0)
        party=self.party_of.get(session)
        if channel==0:
            if session not in self.members:return [wire.chat_ack(2)]
            recipients=self.room(session)
        else:
            if party is None:return [wire.chat_ack(232)]
            recipients=party['members']
        session.chat_times.append(now)
        notice=wire.chat_notice(session.account.character(),session.identity['id'],text,channel)
        for other in list(recipients):self.send(other,notice)
        return [wire.chat_ack()]
