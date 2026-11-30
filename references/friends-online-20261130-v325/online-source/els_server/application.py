"""Coordinated world operations and account-local economic workers."""
import asyncio
import time
from els_server.performance import OperationMetrics,clock_stage,timed_lock,world_reply_lock
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from contextlib import ExitStack, nullcontext
from contextvars import ContextVar
from els_server.domain.local_session import LocalAccount,LocalSession,SessionOrderError
from els_server.storage.local_state import LocalState
from els_server.anti_cheat import AntiCheat

_town_move_wakes=ContextVar('town_move_wakes',default=None)
_town_reply_publication=ContextVar('town_reply_publication',default=None)


class FriendsSession(LocalSession):
    """One playable connection per account; frontend/channel handoffs may coexist."""
    def __init__(self,application,identity,account,**options):
        self.application=application;self.identity=identity;self.released=False
        self.position_writer=application.position_writer
        account.root._town_position_writer=application.position_writer
        self.coin_writer=application.coin_writer
        from els_server.domain.friends_world import Mailbox
        def pending(position_only=False):
            if getattr(self,'_realtime_town_moves',False)and position_only:
                wake=getattr(self,'_realtime_town_wake',None)
                if wake is not None:
                    pending_wakes=_town_move_wakes.get()
                    if pending_wakes is None:wake()
                    else:wake(pending_wakes)
                return
            notify=getattr(application,'periodic_notify',None)
            if notify is not None:notify(self)
        self.mailbox=Mailbox(pending);self.chat_times=deque();self.invite_times=deque();self.social_overflow=False
        self.next_periodic=0
        self._peer_drain_open=False
        self.coop_error=None
        super().__init__(account,**options)

    def responses(self,kind):
        if kind!=0x1e:return super().responses(kind)
        from els_server.domain.owned_gm_equipment_qa import select
        grant=select(self.application.config.state_file,self.identity,self.account)
        self.account.root._owned_henir_gm_grant=grant
        grade=2 if grant is not None and grant.for_actor(self.account) else 0
        return super().responses(kind,account_grade=grade)

    def _mailbox_messages(self):
        # A worker may now capture older member creations for its own reply.
        # Close peer bypass before draining; later coordinates wait for that
        # reply's original send/operation barrier.
        self._peer_drain_open=False
        return self._complete_mailbox_messages(self.mailbox.drain())

    def _complete_mailbox_messages(self,messages):
        if any(e.event_id==0x201 and e.kind==0xaa0 for e in messages):
            from els_server.domain.golden_vow import discard_stale
            messages=discard_stale(self,messages)
        # A peer's committed guild departure can replace this actor's quest
        # list. Merge this recipient's account task through the same projector
        # used by ordinary own replies, after the sender's writer has ended.
        if self.activity2026_awards is not None and any(e.event_id==0x201 and e.kind==0x2b for e in messages):
            messages=self.activity2026_awards.finalize(self,messages)
        # Shared kills/clears commit the guest's EXP before queuing its AF/C1.
        # Auxiliary replies and not-yet-due upkeep can drain this queue without
        # activity_reply, so guide qualification belongs at this common exit.
        from els_server.domain.quest_flow import shared_updates
        messages+=shared_updates(self,messages)
        from els_server.domain.growth_guide_flow import synchronize as guide_sync
        messages=guide_sync(self,messages)
        from els_server.domain.achievement_flow import synchronize as achievement_sync
        return achievement_sync(self,None,messages)

    def activity_reply(self,replies,*,guide_periodic=False,pickup_continues=None):
        replies=self.activity2026_awards.finalize(self,replies) if self.activity2026_awards is not None else replies
        from els_server.domain.quest_flow import shared_updates
        replies+=shared_updates(self,replies)
        from els_server.domain.growth_guide_flow import synchronize as guide_sync
        from els_server.domain.elixir_flow import remember
        from els_server.domain.elixir_peer_sync import relay
        replies=remember(self,guide_sync(self,replies,periodic=guide_periodic,pickup_continues=pickup_continues))
        relay(self)
        from els_server.domain.modern_ice_flow import synchronize as ice_sale_sync
        from els_server.domain.ariel_attendance_preview import project as reward_preview
        return reward_preview(self,ice_sale_sync(self,replies))

    def _shared_request(self,event,request_sequence,*,defer_solo_end=False,pickup_continues=None):
        if event.event_id==0x202 and event.kind==0x927:
            from els_server.domain.housing_dungeon import handle
            return self.activity_reply(handle(self,event,request_sequence,world=self.application.world)+self._mailbox_messages())
        if event.event_id==0x202 and event.kind in(0xff26,0xff27):
            from els_server.domain.equipment_inspect_flow import support
            support(self,event)
            return self._mailbox_messages()
        party_power=None
        if event.event_id==0x202 and event.kind in (0x136,0x139,0x8ee,0x8f3):
            from els_server.domain.raid_native_power import party_display_request
            event,party_power=party_display_request(self,event)
        # The fixed DX11 capture's 7D0 is an unconsumed nine-byte auxiliary
        # notification, emitted five times a second. It has no domain handler.
        # Authentication and stream sequencing still run. The existing
        # independent periodic path performs online-clock persistence and
        # expiry/quest/activity work; never rebuild all wire projections here.
        from els_server.domain.elixir_flow import remember
        from els_server.domain.session_auxiliary import friends_auxiliary_noop
        if event.event_id==0x202 and event.kind==0xff25:
            from els_server.domain.raid_native_power import party_display_report
            party_display_report(self,event)
            return remember(self,self._mailbox_messages())
        if friends_auxiliary_noop(self,event):
            return remember(self,self._mailbox_messages())
        if event.event_id==0x202 and event.kind==0x242:
            from els_server.domain.megaphone import handle as megaphone_handle
            return megaphone_handle(self,event,request_sequence)+self._mailbox_messages()
        from els_server.domain.achievement_flow import handle as achievement_handle
        result=achievement_handle(self,event,request_sequence)
        if result is not None:return self.activity_reply(result+self._mailbox_messages())
        from els_server.domain.social_settings_flow import handle as social_settings_handle
        result=social_settings_handle(self,event,request_sequence)
        if result is not None:return remember(self,result+self._mailbox_messages())
        from els_server.domain.photo_zone_flow import handle as photo_handle
        result=photo_handle(self,event,request_sequence)
        if result is not None:
            self.application.world.synchronize(self)
            if event.kind==0x5b4 and getattr(self,'photo_zone',None) is not None:
                from els_server.domain.friend_flow import synchronize
                room=self.photo_zone['room']
                if room is not None:
                    for peer in room['members']:
                        if peer is not self:synchronize(peer,event,[])
            return self.activity_reply(result+self._mailbox_messages())
        from els_server.domain.wedding_flow import handle as wedding_handle
        result=wedding_handle(self,event,request_sequence)
        if result is not None:return remember(self,result+self._mailbox_messages())
        result=self.application.world.weddings.request(self,event,request_sequence)
        if result is not None:return remember(self,result+self._mailbox_messages())
        result=self.application.world.relationship_summons.request(self,event,request_sequence)
        if result is not None:return remember(self,result+self._mailbox_messages())
        result=self.application.world.two_seats.request(self,event,request_sequence)
        if result is not None:return remember(self,result+self._mailbox_messages())
        if event.event_id==0x202 and event.kind==0x8be:
            from els_server.domain.equipment_inspect_flow import handle as inspect_equipment
            return remember(self,inspect_equipment(self,event)+self._mailbox_messages())
        from els_server.domain.friend_flow import handle as friend_handle
        result=friend_handle(self,event,request_sequence)
        if result is not None:return self.activity_reply(result+self._mailbox_messages())
        result=self.application.world.mentors.request(self,event,request_sequence)
        if result is not None:return self.activity_reply(result+self._mailbox_messages())
        result=self.application.world.player_trades.request(self,event,request_sequence)
        if result is not None:return self.activity_reply(result+self._mailbox_messages())
        result=self.application.world.pet_battles.request(self,event,request_sequence)
        if result is not None:return self.activity_reply(result+self._mailbox_messages())
        result=self.application.world.racing.request(self,event,request_sequence)
        if result is not None:return self.activity_reply(result+self._mailbox_messages())
        ereda=getattr(self.application.world,'ereda',None)
        if ereda is not None:
            result=ereda.request(self,event,sequence=request_sequence)
            if result is not None:return self.activity_reply(result+self._mailbox_messages())
        result=self.application.world.pvp.request(self,event,request_sequence)
        if result is not None:return self.activity_reply(result+self._mailbox_messages())
        result=self.application.world.field_bosses.request(self,event,request_sequence)
        if result is not None:return self.activity_reply(result+self._mailbox_messages())
        # The caller retains the original account domain for an eligible solo
        # exit. Earlier shared handlers run here in their original order.
        if defer_solo_end:return None
        # Persist the native final selector before ordinary dungeon detach.
        from els_server.domain.luciel_native_end import handle as luciel_end_handle
        result=luciel_end_handle(self,event,request_sequence)
        if result is not None:return self.activity_reply(result+self._mailbox_messages())
        result=self._dungeon_request(event,request_sequence,pickup_continues=pickup_continues)
        if result is not None:return result
        if event.event_id==0x202 and event.kind==0x85:
            return remember(self,self.application.world.chat(self,event)+self._mailbox_messages())
        if event.event_id==0x202:
            result=self.application.world.party_request(self,event,display_power=party_power)
            if result is not None:return remember(self,result+self._mailbox_messages())
        return None

    def _dungeon_request(self,event,request_sequence,*,pickup_continues=None):
        from els_server.dungeon_workers import KINDS
        # The shared router returns None for these kinds without a room.
        # Keep solo admission/handlers and all their original actor guards;
        # avoid reading an identity used only by a nonexistent shared result.
        if event.kind in KINDS and self.application.world.dungeons.room(self)is None:return None
        from els_server.domain.elixir_flow import remember
        from els_server.domain.dungeon_requests import accepts,identity_before,activity_changed
        dungeon_before=identity_before(self,event)
        result=self.application.world.dungeons.request(self,event,request_sequence)
        if result is not None:
            if self.phase!='town_ready' or self.active_map!=20013:
                from els_server.domain.tenebros_storage_flow import abandon as abandon_shadow
                abandon_shadow(self)
            if accepts(self,event) and not activity_changed(self,event,result,dungeon_before):
                from els_server.domain.growth_guide_flow import synchronize as guide
                from els_server.performance import clock_stage
                with clock_stage('dungeon_party_mailbox'):messages=self._dungeon_reply_messages(event,result)
                with clock_stage('dungeon_party_guide'):
                    pickup=self.pickup_receipt if event.kind==0xd0 else None
                    return remember(self,guide(self,messages,material_pickup=bool(pickup and pickup.get('material_only')),
                                               pickup_continues=pickup_continues))
            return self.activity_reply(self._dungeon_reply_messages(event,result),pickup_continues=pickup_continues)
        return None

    def _dungeon_reply_messages(self,event,result):
        from els_server.runtime_updates import active
        queued=self._mailbox_messages()
        if queued and ((event.event_id,event.kind)==(0x202,0xaa0)
                       or (event.event_id,event.kind) in active().queued_first):
            return queued+result
        if event.kind==0x2ce and len(result)==2 and result[0].kind==0x2cf and result[1].kind==0x2d0:
            part=self.dungeon_run.part if self.dungeon_run is not None else 0
            if any(message.event_id==0x201 and message.kind==0xbd
                   and message.payload[:1]==bytes((part,)) for message in queued):
                # Keep the native ACK first and let the pending substage setup
                # establish the scene before this connection creates the actor.
                return result[:1]+queued+result[1:]
        return result+queued

    def handle(self,event,request_sequence=None,*,request_received=None,_fb_expiry=False,_wardrobe_catalog=False,
               pickup_continues=None):
        from els_server.domain.environment_buff_flow import project_festival_entry
        from els_server.domain.mount_flow import observe as observe_mount
        detector=self.application.anti_cheat
        kind=event.kind
        if event.event_id==0x202 and kind==0xce2:
            from els_server.domain.stat_favorites import handle as save_stat_favorites
            self._validate_request()
            return save_stat_favorites(self,event,request_sequence)
        if _wardrobe_catalog:
            self._validate_request()
            return super().handle(event,request_sequence,catalog_only=True)
        if (detector is not None and event.event_id==0x202
                and (kind in (0xad,0xd0,0x471,0x9e)
                     or kind==0xbb and detector.min_clear_seconds
                     or kind==0x2ce and request_received is not None)
                and self.role=='game' and self.phase=='dungeon_active' and self.dungeon_substage_synced
                and self.reward_run_id is not None and not self.clear_notified and not self.dungeon_failed):
            with detector.dungeon_request(self,request_sequence,request_received if kind==0x2ce else None):
                reply=self._handle_request(event,request_sequence,pickup_continues=pickup_continues)
        else:
            reply=self._handle_request(event,request_sequence,split_expiry=_fb_expiry,pickup_continues=pickup_continues)
        return project_festival_entry(self,reply+observe_mount(self))

    def _validate_request(self):
        if self.released or not self.application.registry.enabled(self.identity['id']):raise SessionOrderError('Account is offline or disabled')
        if self.social_overflow:raise SessionOrderError('Social consumer is too slow')
        if self.coop_error:raise SessionOrderError(self.coop_error)

    def _handle_request(self,event,request_sequence,*,split_expiry=False,pickup_continues=None):
        self._validate_request()
        if not split_expiry:return self._handle_current(event,request_sequence,pickup_continues=pickup_continues)
        # Flush the previous position before expiry, as in the original FB.
        # The actor/party remains admitted during the committed own work.
        with clock_stage('fb_expiry_own'):
            self.account.flush_position()
            notices=super().expiration_notifications()
        with ExitStack() as held:
            with clock_stage('fb_shared_wait'):
                held.enter_context(self.application.world_lock)
                held.enter_context(self.application.dungeon_workers.mailbox_scope(self))
            self._validate_request()
            with clock_stage('fb_shared_retire'):
                return self._handle_current(event,request_sequence,expiry_notices=notices)

    def _handle_current(self,event,request_sequence,*,expiry_notices=None,pickup_continues=None):
        from els_server.domain.session_auxiliary import frontend_heartbeat
        if frontend_heartbeat(self.handle,(event,)):
            # Preserve the native empty heartbeat and account-enabled check.
            # A login socket owns no gameplay clocks, position or peer reply.
            return super()._handle(event,request_sequence)
        if event.event_id==0x202 and event.kind==0x22f:
            with self.application.world_lock:
                return self.application.world.current_location(self,event)
        if event.kind==0x7d0:
            from els_server.domain.social_actions import report
            if report(self,event):
                with self.application.world_lock:
                    self.application.world.social_actions.observe(self,event.payload)
                    return self._mailbox_messages()
        # Account metadata returns no gameplay or appearance state. Reuse its
        # native handler without flushing positions or projecting upkeep.
        if self.application.dungeon_workers.town_metadata(self.handle,(event,)):
            return super()._handle(event,request_sequence)
        from els_server.domain.session_auxiliary import friends_auxiliary_noop
        live_position_only=(event.event_id==0x202 and event.kind==0x22b and self.phase=='town_ready')
        if (event.event_id==0x202 and event.kind==0x640 and self.phase=='town_ready'
                and self.pending_map==self.active_map and not getattr(self,'town_warp_transition',None)):
            from els_server.input_report_tunnel import TOWN_REPORT,envelope
            # Same-map walking already publishes coordinates in account memory.
            # A status poll does not need its own durable position barrier.
            live_position_only=(envelope(event)==TOWN_REPORT
                and self.application.dungeon_workers.town_report(self.handle,(event,)))
        elif event.event_id==event.kind==0x202:
            # Cached ranks depend on the loaded town, not the saved walk coordinates.
            live_position_only=self.application.dungeon_workers.town_movement(self.handle,(event,))
        catalog_only=False
        if event.kind==0x563:
            from els_server.domain.session_auxiliary import room_wardrobe_catalog,ordinary_wardrobe_catalog
            catalog_only=ordinary_wardrobe_catalog(self,event) or room_wardrobe_catalog(self,event)
        if (expiry_notices is None and not (live_position_only or catalog_only)
                and not friends_auxiliary_noop(self,event)):
            with clock_stage('town_report_position_barrier') if event.kind in (0x640,0x563) else nullcontext():
                self.account.flush_position()
        if event.kind==0xff26 and self.application.dungeon_workers.owns_town_inspection(self):
            return self._town_inspection_reply(event,request_sequence)
        if event.kind==0xff26 and self.phase in ('map_loading','square_accepted'):
            messages=self.application.dungeon_workers.renew_preentry_inspection(self,event)
            if messages is not None:
                from els_server.domain.achievement_flow import synchronize as achievement_sync
                result=achievement_sync(self,None,messages,own_preparation=True)
                return self._shared_reply(event,result,own_preparation=True)
        if self.application.dungeon_workers.inspection_capability(self,event):
            # worker_scope owns this actor and its mailbox. Preserve the
            # original validator, expiry and own-message projections.
            from els_server.domain.equipment_inspect_flow import support
            support(self,event)
            return self._shared_reply(event,self._mailbox_messages())
        if self.application.dungeon_workers.ordinary_town_move(self.handle,(event,)):
            with clock_stage('friends_local_request'):
                result=super().handle(event,request_sequence)
            with self.application.world_lock:return self._after_local(event,result)
        if self.application.dungeon_workers.isolated(self,event):
            result=self._dungeon_request(event,request_sequence,pickup_continues=pickup_continues)
            if result is not None:return result
            with clock_stage('friends_local_request'):
                result=super().handle(event,request_sequence,pickup_continues=pickup_continues)
            self._relay_consumable(event,result)
            # These native dungeon kinds cannot join/leave town, select a
            # character, trade or change appearance. Keep their exact domain
            # consumers and post-commit peer effects under the room's lock.
            from els_server.domain.elixir_flow import remember
            from els_server.domain.elixir_peer_sync import relay
            result=remember(self,result+self._mailbox_messages());relay(self)
            from els_server.domain.achievement_flow import synchronize as achievement_sync
            return achievement_sync(self,event,result)
        own_end=(event.event_id==0x202 and event.kind==0x67
            and self.application.dungeon_workers.solo_transition(self.handle,(event,)))
        world_lock=self.application.world_lock
        trace_world=event.event_id==0x202 and event.kind in (0x227,0x438,0x460,0x64e,0x1f8,0x37f,0x4d1,0xa63)
        own_report=event.kind in (0x1f8,0x4d1) and self.application.dungeon_workers.own_empty_dungeon_report(self.handle,(event,))
        own_essence=(event.kind==0x460 and self.application.dungeon_workers.owner_request(self.handle,(event,)))
        own_identification=(event.kind==0x438 and self.application.dungeon_workers.own_identification(self.handle,(event,)))
        # Ordinary essence use debits only the owner's inventory. Replies
        # outside its loaded party scope use the original world section.
        own_followup=(event.kind==0x64e and self.application.dungeon_workers.own_town_followup(self.handle,(event,)))
        if not (own_identification or own_essence or own_report or own_followup):
            with world_reply_lock(world_lock,'friends_shared_world_wait') if trace_world else world_lock:
                with clock_stage('friends_shared_request'):
                    result=self._shared_request(event,request_sequence,defer_solo_end=own_end,pickup_continues=pickup_continues)
                if result is not None:return self._shared_reply(event,result)
        if own_end:
            from els_server.domain.luciel_native_end import handle as luciel_end_handle
            result=luciel_end_handle(self,event,request_sequence)
            if result is not None:
                with self.application.world_lock:
                    return self._shared_reply(event,self.activity_reply(result+self._mailbox_messages()))
        selecting=event.event_id==0x202 and event.kind==0x28
        entering_town=event.event_id==0x202 and event.kind==0x227 and self.phase=='square_accepted'
        own_preparation=(selecting or entering_town) and self.application.dungeon_workers.town_preparation(self.handle,(event,))
        own_enhancement=(event.kind==0x5ff and self.application.economy.candidate(self.handle,(event,)))
        defer_social=own_preparation or own_enhancement or own_identification
        leases=self.application.playing
        acquired=False
        if selecting:
            with self.application.world_lock:
                old=leases.get(self.identity['id'])
                if old is not None and old is not self:raise SessionOrderError('Account already playing')
                if old is None:leases[self.identity['id']]=self;acquired=True
        try:
            with clock_stage('friends_local_request'):
                if expiry_notices is None and live_position_only and event.event_id==event.kind==0x202:
                    # A qualified cached board read has no upkeep inputs. The
                    # town periodic sends the character's independent updates.
                    result=super()._handle(event,request_sequence)
                elif catalog_only:result=super().handle(event,request_sequence,catalog_only=True)
                elif expiry_notices is not None:result=super().handle(event,request_sequence,expiry_notices=expiry_notices)
                else:result=super().handle(event,request_sequence,pickup_continues=pickup_continues)
        except BaseException:
            if acquired:
                with self.application.world_lock:leases.pop(self.identity['id'],None)
            raise
        # This actor still owns its original account/domain and request read
        # scope. Its SQL projection is independent of other town membership.
        # Finish those reads before entering the shared membership lock.
        if own_essence:
            party_reply=self._finish_party_essence_reply(event,result)
            if party_reply is not None:return party_reply
        town_member=None
        if own_preparation and entering_town and self.phase=='town_ready':
            with clock_stage('friends_town_member_inputs'):
                # Town peers use the same Unit fields as the owner's arrival.
                # The request scope reuses the projection only at its current SQL generation.
                account=self.account
                with clock_stage('friends_town_member_role'):
                    character=account.arrival_unit()
                with clock_stage('friends_town_member_position'):
                    location=account.get_location()
                with clock_stage('friends_town_member_worn'):
                    items=account.get_inventory_snapshot(equipped_only=True)['items']
                town_member=(character,location,items)
        quiet_reply=self._finish_quiet_town_reply(event,result) if own_identification or own_followup else None
        if quiet_reply is None:
            with world_reply_lock(world_lock,'friends_post_local_world_wait') if trace_world else world_lock:
                with clock_stage('friends_world_after_local'):
                    result=self._after_local(event,result,town_member=town_member,defer_social=defer_social)
                if own_report and not result:
                    proof=_town_reply_publication.get()
                    if proof is not None and proof[0] is self and self._reusable_consumable_route():
                        app=self.application
                        if app.realtime.unchanged_scope(app,(self,)):
                            from els_server.consumable_lane import epoch
                            proof[2]=app.realtime.view;proof[3]=epoch(self)
                if own_essence:
                    self._reuse_essence_reply_view(result)
                if event.event_id==0x202 and event.kind in (0x438,0x64e,0xf4):
                    self._reuse_town_reply_view(event,result)
        else:
            result=quiet_reply
            defer_social=True
        if defer_social:
            from els_server.domain.achievement_flow import synchronize as achievement_sync
            with clock_stage('friends_social_sync'):
                with clock_stage('friends_achievement_sync'):
                    result=achievement_sync(self,event,result,own_preparation=True)
                # 438 can only reach these publishers via a cold or
                # shared guild message carried in the original reply.
                shared_social=(not (own_identification or own_followup) or any(
                    e.event_id==0x201 and e.kind in (0x2f,0x278,0x28b,0x284,0x295) for e in result))
                if shared_social:
                    with clock_stage('friends_presence_and_mentor_lock'):
                        with world_reply_lock(world_lock,'friends_presence_world_wait'):
                            result=self._presence_and_mentors(event,result)
        if entering_town and self.phase=='town_ready':
            # Successful arrival just completed the original full refresh.
            # Start its one-second upkeep interval here; duplicate227 in an
            # already-ready town cannot postpone the next observation.
            self.relationship_summon_arrival=None
            self._town_entered_at=time.monotonic();self.next_periodic=max(self.next_periodic,self._town_entered_at+1)
        return result

    def _finish_quiet_town_reply(self,event,result):
        # The account worker already owns this actor. A settled town member
        # with no trade, room or peer mail only needs to retire its own reply.
        # The mailbox lock orders this check with cross-actor notifications.
        app=self.application
        proof=_town_reply_publication.get()
        if (proof is None or getattr(self,'mount_touched',False)
                or getattr(self,'_achievement_play_day',None)!=(self.account.account_id,(int(time.time())+28800)//86400)
                or getattr(self,'_achievement_couple_due',None) is not None
                or getattr(self,'_achievement_spa_source',None) is not None
                or getattr(self,'_achievement_notebook_source',None) is not None):
            return None
        owner_scope=(app.dungeon_workers.own_identification if event.kind==0x438
                     else app.dungeon_workers.own_town_followup)
        box=self.mailbox
        if not box.lock.acquire(blocking=False):return None
        try:
            if (box is not self.mailbox or box.messages or box.moves or self.social_overflow or self.coop_error
                    or not owner_scope(self.handle,(event,))):
                return None
            self._reuse_town_reply_view(event,result)
            if proof[2] is None:return None
            self._peer_drain_open=False
        finally:box.lock.release()
        from els_server.domain.elixir_flow import remember
        from els_server.domain.elixir_peer_sync import relay
        stage='identification_quiet_town_reply' if event.kind==0x438 else 'entry_followup_quiet_town_reply'
        with clock_stage(stage):
            result=remember(self,result+self._complete_mailbox_messages([]))
            relay(self)
        return result

    def _reuse_town_reply_view(self,event,result):
        proof=_town_reply_publication.get()
        if proof is None or proof[0] is not self or proof[1]!=event.kind:return
        app=self.application
        if (not app.dungeon_workers.settled_town_lease(self)
                or app.world.members.get(self)!=(1,self.active_map)
                or self in app.world.player_trades.by_session
                or any(e.event_id==0x201 and e.kind==0x1c6 for e in result)):
            return
        party=app.world.party_of.get(self)
        members=(self,)
        if event.kind!=0x438 and (party is not None or getattr(self,'mount_touched',False)):return
        if event.kind==0x438:
            if not any(e.event_id==0x201 and e.kind==0x439 and e.payload[:4]==bytes(4) for e in result):return
            if party is not None or getattr(self,'mount_touched',False):
                # A bare 439 commits only this actor's unequipped items.
                # A concurrent appearance or other notice keeps publication.
                if len(result)!=1:return
                if party is not None:
                    if party.get('run') is not None:return
                    members=tuple(party['members'])
                    if (self not in members or any(app.world.party_of.get(m)is not party
                            or not app.dungeon_workers.settled_town_lease(m)
                            or app.world.members.get(m)!=(1,self.active_map) for m in members)):
                        return
        elif event.kind==0xf4:
            if (not app.dungeon_workers.owner_request(self.handle,(event,))
                    or not any(e.event_id==0x201 and e.kind==0xf5 and e.payload[:4]==bytes(4) for e in result)):
                return
        elif (event.performers!=(0,) or event.uid!=event.target_uid or event.uid!=2**64-1
                or event.payload_mode!=0 or event.payload!=bytes(3)
                or not app.dungeon_workers.town_entry_followup(self,event)):
            return
        # This actor stays admitted. Confirm the current route was
        # already published, including the lease and special-scene bindings.
        # This does not extend the existing periodic publication deadline.
        if app.realtime.unchanged_scope(app,members):
            proof[2]=app.realtime.view
            lease=(self.account,self.account.store,self.shop_session_id,self.active_map)
            proof[3]=(lease,party,members) if event.kind==0x438 else lease

    def _finish_party_essence_reply(self,event,result):
        if not self._essence_debit_reply(result,allow_effects=True):return None
        from els_server.domain.normal_party import ordinary
        from els_server.dungeon_workers import _current as dungeon_execution_domain
        ownership=dungeon_execution_domain.get()
        app=self.application;world=app.world;workers=app.dungeon_workers
        room=world.dungeons.room(self);party=world.party_of.get(self)
        if (ownership is None or ownership[0] is not self
                or room is None or party is None or room.owner_party is not party or room.party is not party
                or not ordinary(party) or tuple(party['members'])!=room.members or len(room.members)<2
                or ownership[1].members!=room.members):
            return None
        with workers.mailbox_scope(self):
            if (any(world.dungeons.room(peer)is not room or peer.phase!='dungeon_active'
                    or not workers.dungeon_owner_request(peer) for peer in room.members)
                    or any(reply.event_id!=0x201 or reply.kind!=0x3a3 for reply in self.mailbox.messages)
                    or self.mailbox.moves):
                return None
            # Existing room ownership protects this owner and every recipient.
            # Cross-scene deliveries retain the original shared exit below.
            with clock_stage('essence_party_reply'):
                result=self._after_local(event,result)
                self._reuse_essence_reply_view(result,allow_effects=True)
                return result

    @staticmethod
    def _essence_debit_reply(result,*,allow_effects=False):
        # World-effect snapshots are published to already-loaded recipients
        # by the original effect flow and do not modify a transport binding.
        economic=([reply for reply in result if reply.event_id!=0x201 or reply.kind!=0x3a3]
                  if allow_effects else result)
        if len(economic)!=1:return False
        reply=economic[0]
        return (reply.event_id==0x201 and reply.kind==0x461 and len(reply.payload)>10
                and reply.payload[:8]==bytes(4)+b'\0\0\0\1' and reply.payload[-2:]==bytes(2))

    def _reuse_essence_reply_view(self,result,*,allow_effects=False):
        proof=_town_reply_publication.get()
        if proof is None or proof[0] is not self or proof[1]!=0x460 or not self._essence_debit_reply(result,allow_effects=allow_effects):return
        from els_server.consumable_lane import epoch
        app=self.application;room=app.world.dungeons.room(self)
        if room is None:return
        members=room.members
        if app.realtime.unchanged_scope(app,members):
            proof[2]=app.realtime.view;proof[3]=(epoch(self),room,members,allow_effects)

    def _reusable_consumable_route(self):
        from els_server.consumable_lane import selected
        world=self.application.world
        return (selected(self) and self not in world.members
                and self not in world.player_trades.by_session
                and world.pet_battles.room(self) is None and world.weddings.room(self) is None
                and getattr(self,'photo_zone',None) is None and not getattr(self,'mount_touched',False))

    def _complete_consumable_reply_view(self,event,result,proof,timing):
        # The whole reply has been produced, including observers and clocks.
        # Only a native successful debit/effect pair can reuse its route.
        if (len(result)!=2 or event.event_id!=0x202 or event.performers not in ((),(0,))
                or event.uid!=event.target_uid or event.uid!=2**64-1
                or event.payload_mode!=0 or len(event.payload)!=5):
            timing['consumable_publication_check']='other_reply'
            return
        ack,effect=result
        expected=0x114 if event.kind==0x113 else 0x65f
        if (ack.event_id!=0x201 or ack.kind!=expected or ack.payload[:4]!=bytes(4)
                or effect.event_id!=0x201 or effect.kind!=0x115 or len(effect.payload)!=22
                or effect.payload[:8]!=self.account.uid.to_bytes(8,'big')):
            timing['consumable_publication_check']='other_reply'
            return
        if not self._reusable_consumable_route():
            timing['consumable_publication_check']='actor_scope'
            return
        app=self.application
        live=app.realtime
        account=self.identity['id']
        if live.view.bindings.get(account)!=self.shop_session_id or not live.same_scope(app,(self,)):
            timing['consumable_publication_check']='routing_changed'
            return
        if time.monotonic()>=live.next_periodic:
            if not app.registry.enabled(account):
                timing['consumable_publication_check']='account'
                return
            # The original FIFO world section is still held. Perform the
            # normal due publication now, before an unrelated request can
            # acquire world. The final check still revalidates this proof.
            started=time.perf_counter()
            timing['consumable_publication_check']='refreshing'
            app.dungeon_workers.publish(self.handle,(event,))
            timing['consumable_route_refresh_ms']=(time.perf_counter()-started)*1000
            timing['consumable_publication_check']='refreshed'
            if (live.view.bindings.get(account)!=self.shop_session_id
                    or not live.unchanged_scope(app,(self,))):return
        else:
            timing['consumable_publication_check']='current'
        from els_server.consumable_lane import epoch
        proof[2]=live.view;proof[3]=epoch(self)

    def _town_inspection_reply(self,event,request_sequence):
        workers=self.application.dungeon_workers
        with clock_stage('town_inspection_shared'),self.application.world_lock,workers.mailbox_scope(self):
            if not workers.quiet_town_inspection(self,event):
                return self._shared_reply(event,self._shared_request(event,request_sequence))
            from els_server.domain.equipment_inspect_flow import support
            support(self,event)
            self._peer_drain_open=False
            messages=self.mailbox.drain()
        # The empty mailbox contributes only the actor's achievement clocks.
        # The existing achievement path still commits before making the reply.
        from els_server.domain.achievement_flow import synchronize as achievement_sync
        with clock_stage('town_inspection_achievements'):
            result=achievement_sync(self,None,messages,own_preparation=True)
            return self._shared_reply(event,result,own_preparation=True,lock_presence=True)

    def _shared_reply(self,event,result,*,own_preparation=False,lock_presence=False):
        from els_server.domain.achievement_flow import synchronize as achievement_sync
        with clock_stage('friends_social_sync'):
            with clock_stage('friends_achievement_sync'):
                result=achievement_sync(self,event,result,own_preparation=own_preparation)
            if lock_presence:
                with self.application.world_lock:
                    return self._presence_and_mentors(event,result)
            return self._presence_and_mentors(event,result)

    def _relay_consumable(self,event,result):
        if event.event_id==0x202 and event.kind in (0x113,0x65e):
            from els_server.domain.apple_consumables import relay_committed_use
            relay_committed_use(self,result)

    def _after_local(self,event,result,*,town_member=None,defer_social=False):
        leases=self.application.playing
        if event.event_id==0x202 and event.kind==0x59a:
            self.application.world.mentors.reconcile(self.application)
        if self.phase in ('closing','channels_ready') and leases.get(self.identity['id']) is self:
            from els_server.domain.online_rest_buffs import reset as reset_rest
            reset_rest(self)
            self.application.world.clear_party_invites(self)
            self._party_display_power=None
            self.application.world.leave_party(self)
            leases.pop(self.identity['id'],None)
        self._relay_consumable(event,result)
        if event.event_id==0x202 and event.kind in (0x2e8,0x2ec,0x432,0x42c,0x42f,0x2f5,0x2fb,0x8c7,0x219):
            from els_server.domain.companion_peer_sync import invalidate as invalidate_companion_peer
            invalidate_companion_peer(self)
        with clock_stage('friends_world_membership'):
            self.application.world.synchronize(self,own=town_member)
        if event.event_id==0x202 and event.kind in(0x4cb,0x219):
            self.application.world.custom_changed(self,result)
        if self.phase=='town_ready' and event.event_id==0x202 and event.kind==0x22b:
            self.application.world.moved(self,event.payload)
        if self.phase=='town_ready' and event.event_id==0x202:
            kinds={e.kind for e in result if e.event_id==0x201}
            career=(event.kind in (0x219,0x80f) and bool(kinds&{0x29f,0x59f})
                    and self.account.character_identity()['unit_type']==10)
            expiry=0x1c6 in kinds
            mystic=event.kind==0x6e7 and any(e.event_id==0x201 and e.kind==0x6e8 and len(e.payload)>=40 and e.payload[:4]==bytes(4) and e.payload[-16:-12]==bytes((0,0,0,4)) for e in result)
            equipment_page=event.kind==0x784 and any(e.event_id==0x201 and e.kind==0x785 and e.payload[:4]==bytes(4) for e in result)
            if event.kind in (0x104,0x213) or career or expiry or mystic or equipment_page or (event.kind==0x8b1 and any(e.kind==0x8b2 and e.payload[:4]==bytes(4) for e in result)) or (event.kind in (0x4b1,0x6d7,0xad6) and any(e.kind==event.kind+1 and e.payload[:4]==bytes(4) for e in result)):
                # Reuse the existing current-instance/learned-skill projection
                # for peers only; never restore or heal the owner again.
                self.application.world.appearance_changed(self)
        from els_server.domain.elixir_flow import remember
        from els_server.domain.elixir_peer_sync import relay
        mailbox=self._mailbox_messages()
        # Peer work can queue an earlier owner-title snapshot. Deliver that
        # queue first when this request supplies the current title, so an old
        # 214 cannot overwrite a successful switch or title-book restoration.
        title_reply=any(e.event_id==0x201 and e.kind==0x214 for e in result)
        result=remember(self,mailbox+result if title_reply else result+mailbox)
        relay(self)
        if defer_social:return result
        from els_server.domain.achievement_flow import synchronize as achievement_sync
        with clock_stage('friends_social_sync'):
            with clock_stage('friends_achievement_sync'):
                result=achievement_sync(self,event,result)
            return self._presence_and_mentors(event,result)

    def _presence_and_mentors(self,event,result):
        from els_server.domain.friend_flow import synchronize as friend_sync
        with clock_stage('friends_presence_sync'):
            result=friend_sync(self,event,result)
        with clock_stage('friends_mentor_sync'):
            return self.application.world.mentors.synchronize(self,event,result)

    def _relay_luciel_hp_expiry(self,messages):
        # Retain the exact committed notice until every native member is ready.
        # Room identity and source UID prevent a later admission from reusing it.
        pending=getattr(self,'luciel_peer_hp_expiry_pending',None)
        notices=tuple(e for e in messages if e.event_id==0x201 and e.kind==0x70d) if any(e.event_id==0x201 and e.kind==0x1c6 for e in messages) else ()
        if not notices and pending is None:return
        source=self.luciel_dungeon_hp_source
        dispatcher=self.application.world.dungeons;room=dispatcher.room(self)
        if self.released or source is None or source[0]!=self.account.uid or room is None:
            self.luciel_peer_hp_expiry_pending=None;return
        if notices:
            pending=(room,self.account.uid,notices)
            self.luciel_peer_hp_expiry_pending=pending
        if pending[0] is not room or pending[1]!=self.account.uid:
            self.luciel_peer_hp_expiry_pending=None;return
        if room.phase!='active' or self.phase!='dungeon_active' or not self.dungeon_substage_synced:return
        peers=[p for p in room.members if p is not self and not p.released and dispatcher.room(p) is room]
        if any(p.phase!='dungeon_active' or not p.dungeon_substage_synced for p in peers):return
        for peer in peers:dispatcher.send(peer,list(pending[2]))
        self.luciel_peer_hp_expiry_pending=None

    def expiration_notifications(self,*,prepared=None):
        # Both request handling and the existing periodic path use this exit.
        # Super returns only after atomic removal/encoding/cache commit.
        messages=super().expiration_notifications() if prepared is None else prepared
        self._relay_luciel_hp_expiry(messages)
        from els_server.domain.elixir_peer_sync import relay as relay_world_elixirs
        relay_world_elixirs(self)
        return messages

    def _clear_periodic_steps(self):
        pending=getattr(self,'_periodic_steps',None)
        if pending is not None:pending[1].close()
        self._periodic_steps=None;self._periodic_pending=False

    def _periodic_idle(self):
        # Coalesced positions carry no local state dependency. They may be
        # delivered at a quiet boundary without draining an upkeep cycle.
        return super()._periodic_idle() or(self.phase=='town_ready'and not self.mailbox.messages)

    def periodic_notifications(self, *, _rooms=None, _slice=False, _mailbox_only=False):
        if _mailbox_only:
            if not self.application.registry.enabled(self.identity['id']):raise SessionOrderError('Account disabled')
            if self.social_overflow:raise SessionOrderError('Social consumer is too slow')
            if self.coop_error:raise SessionOrderError(self.coop_error)
            with self.application.world_lock:
                if not self.application.dungeon_workers.town_mailbox(self.periodic_notifications,()):return []
                from els_server.domain.elixir_flow import remember
                return remember(self,self._mailbox_messages())
        if not _slice:
            self._clear_periodic_steps();steps=self._friends_periodic_steps(_rooms)
            while True:
                try:next(steps)
                except StopIteration as done:return done.value
        if not self.application.registry.enabled(self.identity['id']):raise SessionOrderError('Account disabled')
        run=self.dungeon_run;account=self.account
        binding=(account,account.store,account.uid,self.shop_session_id,self.phase,
                 run,None if run is None else(run.run_id,run.stage,run.part,run.visits),
                 self.application.world.dungeons.room(self),
                 bool(getattr(self,'guild_agit',None)and self.guild_agit.get('revoked')))
        pending=getattr(self,'_periodic_steps',None)
        fresh=pending is None or pending[0]!=binding
        if fresh:
            self._clear_periodic_steps()
            # A changed actor/scene must not resume its predecessor's checks.
            if pending is not None:self.next_periodic=0
            pending=(binding,self._friends_periodic_steps(_rooms));self._periodic_steps=pending
        # A live dungeon room retains its fast first poll/two-ms budget.
        # Ordinary own-town upkeep coalesces more quiet reads per admission.
        town=self.application.dungeon_workers.town_periodic(self.periodic_notifications,())
        deadline=time.monotonic()+.002
        try:
            while True:
                next(pending[1])
                if(fresh and not town)or time.monotonic()>=deadline:break
        except StopIteration as done:
            self._periodic_steps=None;self._periodic_pending=False;return done.value
        except BaseException:
            self._clear_periodic_steps();raise
        self._periodic_pending=True
        if self.phase=='town_ready':
            with self.application.world_lock:
                # Committed peer notices need not wait for the remaining own
                # upkeep slices. Retain that generator and use its normal
                # recipient projector when draining the original queue.
                from els_server.domain.elixir_flow import remember
                return remember(self,self._mailbox_messages())
        return []

    def _friends_periodic_steps(self,_rooms):
        from els_server.performance import clock_stage
        with clock_stage('periodic_shared_room_checks'), (self.application.world_lock if self.phase=='town_ready'else nullcontext()):
            from els_server.domain.equipment_inspect_flow import periodic as inspection_periodic
            inspection_periodic(self)
            self.application.world.player_trades.periodic(self)
            self.application.world.mentors.expire()
            if self.phase=='town_ready':
                self.application.world.relationship_summons.expire(self)
            self.application.world.racing.periodic(self)
            self.application.world.pet_battles.periodic(self)
            self.application.world.pvp.periodic(self)
            self.application.world.weddings.periodic(self)
            from els_server.domain.group_challenge import tick
            tick(self)
            self.application.world.field_bosses.periodic(self)
            if not self.application.registry.enabled(self.identity['id']):raise SessionOrderError('Account disabled')
            if self.social_overflow:raise SessionOrderError('Social consumer is too slow')
            room=self.application.world.dungeons.room(self)
            if _rooms is None or room is None or room not in _rooms:
                self.application.world.dungeons.periodic(self)
                if _rooms is not None and room is not None:_rooms.add(room)
            if self.coop_error:raise SessionOrderError(self.coop_error)
        now=time.monotonic();messages=[]
        due=now>=self.next_periodic
        if due:self.next_periodic=now+1
        # Native selection/scene initialization already performs its complete
        # refresh. Keep shared-room polling, clocks and mailbox delivery while
        # loading; own gameplay upkeep starts when its scene is active.
        active=self.role=='game'and(self.phase in('town_ready','guild_agit_ready')or(self.phase=='dungeon_active'and self.dungeon_substage_synced))
        from els_server.domain.online_rest_buffs import periodic as rest_periodic
        rest_notices=rest_periodic(self,[],project=not active) if due else []
        quiet=True
        if not due and active and room is not None:
            from els_server.domain.group_wear import initial_profile
            messages.extend(initial_profile(self,room))
        if due and active and self._periodic_idle():yield
        if due and active:
            if self.application.world.dungeons.room(self) is None:messages=yield from self._local_periodic_steps()
            else:
                from els_server.domain.mount_flow import periodic as mount_periodic
                from els_server.domain.title_flow import periodic as title_periodic
                self.group_wear_profile_due=None
                with clock_stage('periodic_room_expiry'):
                    messages=self.expiration_notifications()
                quiet=not messages
                if quiet and self._periodic_idle():yield
                with clock_stage('periodic_room_state'):
                    messages+=self._periodic_notifications()+mount_periodic(self)+title_periodic(self)
                quiet=quiet and not messages
                if quiet and self._periodic_idle():yield
                with clock_stage('periodic_room_activity'):
                    messages=self.activity_reply(messages,guide_periodic=True)
            from els_server.domain.resonance_flow import synchronize as shared_resonance_sync
            messages=shared_resonance_sync(self,messages)
            from els_server.domain.achievement_flow import synchronize as achievement_sync
            with clock_stage('periodic_achievement'):
                messages=achievement_sync(self,None,messages)
            quiet=quiet and not messages
            if quiet and self._periodic_idle():yield
            if self.phase=='town_ready':
                kinds={e.kind for e in messages if e.event_id==0x201}
                expiry=0x1c6 in kinds
                if 0x214 in kinds or expiry:
                    with self.application.world_lock:self.application.world.appearance_changed(self)
            from els_server.domain.companion_peer_sync import receive as companion_peer_receive
            # A cooperative cycle can resume in a later second. Its old
            # start timestamp would rewind the shared peer-read cache epoch
            # and reload every nearby actor for each resumed receiver.
            with self.application.world_lock if self.phase=='town_ready'else nullcontext():
                messages+=companion_peer_receive(self,now=time.monotonic())
        elif due and self.role=='game' and self.phase in ('field_active','housing_ready'):
            if self.phase=='field_active':
                field_room=self.application.world.field_bosses.room(self)
                title_ready=(field_room is not None and self in field_room.loaded
                    and field_room.phase in ('active','clear'))
            else:
                housing=getattr(self,'housing_visit',None) or getattr(self,'housing_own_room',None)
                title_ready=bool(housing and housing.get('social_ready'))
            if title_ready:
                from els_server.domain.pet_expedition_flow import periodic as expedition_periodic
                from els_server.domain.title_flow import periodic as title_periodic
                messages=title_periodic(self)+expedition_periodic(self)
                if self.phase=='housing_ready':
                    from els_server.domain.quest_flow import housing_pass_refresh
                    messages+=housing_pass_refresh(self)
        if due and getattr(self, '_housing_pass_visit', None) is not None:
            from els_server.domain.housing_social import visit_pass_progress
            messages+=visit_pass_progress(self)
        from els_server.domain.elixir_flow import remember
        from els_server.domain.elixir_peer_sync import relay
        with self.application.world_lock if self.phase=='town_ready'else nullcontext():
            messages=remember(self,self._mailbox_messages()+rest_notices+messages)
            relay(self)
        if due and active:
            self._upkeep_cycles=getattr(self,'_upkeep_cycles',0)+1
            self._upkeep_completed_at=time.monotonic()
        from els_server.domain.environment_buff_flow import project_festival_entry
        return project_festival_entry(self,messages)


    def release(self):
        self._clear_periodic_steps()
        from els_server.domain.equipment_inspect_flow import close as close_inspection
        close_inspection(self)
        try:
            try:self.account.flush_position()
            finally:self.application.world.disconnect(self)
        finally:
            owner=self.application.playing.get(self.identity['id']) is self
            if owner:self.application.playing.pop(self.identity['id'])
            self.released=True
            from els_server.domain.online_rest_buffs import reset as reset_rest
            reset_rest(self)
            from els_server.domain.companion_peer_sync import invalidate
            invalidate(self);self.companion_peer_projection=None
            # These sources have already retired under the actor/domain lock.
            # Do not leave a closed actor's graph in caches or owner cycles.
            self.mailbox.on_pending=None
            hp_context=getattr(self,'_c1_hp_context',None)
            if hp_context is not None:hp_context.run=None
            self._c1_hp_context=None;self._normal_fatigue_origin=None;self._random_mission_origin=None
            self._environment_entry=None;self.dungeon_run=None;self.world_drops={}
            if owner:self.position_writer.forget(self.account.uid)


class Application:
    def __init__(self, config, *, activity2026_awards_factory=None, log=None):
        self.config=config
        self.anti_cheat=(AntiCheat(log,config.anti_cheat_min_clear_seconds)
                         if log is not None and config.anti_cheat_enabled else None)
        self.activity2026_awards_factory=activity2026_awards_factory
        self.executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix='els-account')
        from els_server.business_queue import BoundedBusinessQueue
        self.business_queue=BoundedBusinessQueue(self.executor)
        from els_server.consumable_lane import ConsumableWorkers
        self.consumables=ConsumableWorkers()
        from threading import RLock
        from els_server.economy import EconomyWorkers,WorldGate
        self.world_lock=RLock();self.world_gate=WorldGate();self.economy=EconomyWorkers(config.economy_workers)
        self.performance=OperationMetrics()
        from els_server.storage.read_scope import ReadConnections
        self.read_connections=ReadConnections()
        from els_server.preparation import BoundedPreparation
        self.preparation=BoundedPreparation()
        self._aux_local_sessions=set()
        self._executor_closed=False
        self.account=None
        from els_server.account_cache import AccountCache
        self.registry=None;self.accounts=AccountCache();self.playing={}
        from els_server.domain.friends_world import FriendsWorld
        self.world=FriendsWorld()
        from els_server.dungeon_workers import DungeonWorkers
        self.dungeon_workers=DungeonWorkers(self)
        from els_server.realtime import RealtimeState
        self.realtime=RealtimeState()
        from els_server.domain.ereda_match import Matchmaking as Ereda
        self.world.ereda=Ereda(self.world,self._ereda_matching_points)
        from els_server.storage.wal_checkpoints import WALCheckpoints
        self.checkpoints=WALCheckpoints(config.state_file)
        from els_server.storage.position_writer import PositionWriter
        self.position_writer=PositionWriter(config.state_file,checkpoints=self.checkpoints)
        from els_server.storage.coin_writer import CoinWriter
        self.coin_writer=CoinWriter(config.state_file,checkpoints=self.checkpoints)
        from els_server.storage.death_writer import DeathWriter
        self.death_writer=DeathWriter(config.state_file,self.read_connections,checkpoints=self.checkpoints)
        from els_server.storage.clock_writer import ClockWriter
        self.clock_writer=ClockWriter(config.state_file,checkpoints=self.checkpoints)

    def _ereda_matching_points(self, actor):
        board=getattr(self,'_ereda_board',None)
        return None if board is None else board.points.get(actor)

    async def call(self, function, *args, **kwargs):
        submitted=time.perf_counter()
        from els_server.domain.session_auxiliary import frontend_heartbeat
        if frontend_heartbeat(function,args):
            return await self._dispatch(function,args,kwargs,submitted)
        session=getattr(function,'__self__',None)
        # A queued ordinary move has not captured this connection's mailbox.
        # Allow peers through while waiting for account/executor admission;
        # the original worker closes the window before capturing creations.
        peer_window=self.dungeon_workers.town_peer_delivery(function,args)
        if peer_window:session._peer_drain_open=True
        try:
            if type(session)is FriendsSession:
                account_started=time.perf_counter()
                async with self.economy.account_lock(session.identity['id']):
                    return await self._dispatch(function,args,kwargs,submitted,
                        account_wait_ms=(time.perf_counter()-account_started)*1000)
            return await self._dispatch(function,args,kwargs,submitted)
        finally:
            if peer_window:session._peer_drain_open=False

    async def _dispatch(self,function,args,kwargs,submitted,*,account_wait_ms=0.):
        self.checkpoints.check()
        from els_server.performance import captured_calls
        from els_server.economy import DECLINED,OWN_TOWN_EQUIPMENT,OWN_TOWN_STACK
        from els_server.domain.session_auxiliary import frontend_heartbeat
        capture=captured_calls();queue_timing={'account_wait_ms':account_wait_ms}
        kind = getattr(args[0], 'kind', None) if args else None
        if type(kind) is int:
            queue_timing['dungeon_admission_kind'] = kind
        work=partial(self._worker_call,function,args,kwargs,submitted,capture,queue_timing)
        if frontend_heartbeat(function,args):
            # The transport serializes this socket. Its empty keepalive can
            # check current registry state while the game socket owns SQL.
            queue_timing['lane']='frontend-heartbeat'
            return await self.dungeon_workers.town_queue.run(work,timing=queue_timing)
        loading_lane=self.dungeon_workers.loading_report_lane(function,args) if kind in (0,0xa63) else None
        if loading_lane is not None:
            # Keep the native worker, shared mailbox and authorization
            # checks while admitting this loading actor through its own lane.
            queue_timing['lane']=loading_lane
            session=function.__self__
            def loading():
                return work() if self.dungeon_workers.loading_report_lane(function,args)==loading_lane else DECLINED
            async with self.dungeon_workers.admit(session,timing=queue_timing):
                result=await self.dungeon_workers.town_queue.run(loading,timing=queue_timing)
                if result is not DECLINED:return result
                return await self._run_world(function,args,work,queue_timing)
        if kind in (0x7d0,0x640,0x225,0x227,0x38e,0xff23,0xff26,0xa63) and getattr(getattr(function,'__self__',None),'town_warp_transition',None) is not None:
            pending=self.dungeon_workers.committed_warp_request(function,args)
            if pending is not None:
                # Recheck the same paid transition after waiting for the party.
                # The original worker still owns world state, position and mail.
                queue_timing['lane']='town-warp-entry' if kind in (0x225,0x227) else 'town-warp-report'
                def warp_request():
                    return work() if self.dungeon_workers.committed_warp_request(function,args) is pending else DECLINED
                async with self.dungeon_workers.admit(function.__self__,timing=queue_timing):
                    async with self.dungeon_workers.town_preparation_admission if kind==0x227 else nullcontext():
                        result=await self.dungeon_workers.town_queue.run(warp_request,timing=queue_timing)
                    if result is not DECLINED:return result
                    return await self._run_world(function,args,work,queue_timing)
        if self.dungeon_workers.gm_player_read(function,args):
            # The read-only status path owns one actor at a time and uses only
            # short world membership checks. It must not occupy the exclusive
            # world lane while waiting for an actor's own operation.
            queue_timing['lane']='gm-player-read'
            return await self.dungeon_workers.gm_status_queue.run(work,timing=queue_timing)
        if kind in (0x640,0xff23):
            party=self.dungeon_workers.returned_party_town_report(function,args)
            if party is not None:
                session=function.__self__
                run=party['run']
                lease=(session.account,session.shop_session_id,session.active_map)
                queue_timing['lane']='returned-party-town-report'
                async with self.dungeon_workers.admit(session,timing=queue_timing):
                    def returned_report():
                        still_returned=self.dungeon_workers.returned_party_town_report(function,args)
                        if (still_returned is party and party['run'] is run
                                and (session.account,session.shop_session_id,session.active_map)==lease):
                            return work()
                        return DECLINED
                    result=await self.dungeon_workers.town_queue.run(returned_report,timing=queue_timing)
                    if result is not DECLINED:return result
                    return await self._run_world(function,args,work,queue_timing)
        if self.dungeon_workers.town_report(function,args):
            # Keep candidate/isolation and all worker/world/mailbox paths unchanged.
            # Only account/domain-aware executor admission moves to the town pool.
            queue_timing['lane']='town-report'
            if kind==0xdae:
                async with self.dungeon_workers.admit(function.__self__,timing=queue_timing):
                    queue=self.dungeon_workers.town_queue
                    gate=self.world_gate
                    if (queue.inflight>=self.dungeon_workers.town_workers and gate.background_available()
                            and not gate.readers and not self.business_queue.inflight and not self.business_queue.waiters):
                        return await self._run_world(function,args,work,queue_timing)
                    def town_report():
                        return work() if self.dungeon_workers.town_report(function,args) else DECLINED
                    result=await queue.run(town_report,timing=queue_timing)
                    if result is not DECLINED:return result
                    return await self._run_world(function,args,work,queue_timing)
            return await self.dungeon_workers.run(function.__self__,work,timing=queue_timing,town=True)
        if kind in (0x122,0x559,0x661,0xce2) and self.dungeon_workers.owner_request(function,args):
            queue_timing['lane']={0x122:'town-skill-layout',0x559:'town-cube-preview',0x661:'town-pet-settings',0xce2:'stat-favorites'}[kind]
            async with self.dungeon_workers.admit(function.__self__,timing=queue_timing):
                def save_preferences():
                    return work() if self.dungeon_workers.owner_request(function,args) else DECLINED
                result=await self.dungeon_workers.town_queue.run(save_preferences,timing=queue_timing)
                if result is not DECLINED:return result
                return await self._run_world(function,args,work,queue_timing)
        if kind==0x198 and self.dungeon_workers.owner_request(function,args):
            session=function.__self__
            queue_timing['lane']='town-manufacture'
            async with self.dungeon_workers.admit(session,timing=queue_timing):
                def owned_manufacture():
                    return work() if self.dungeon_workers.owner_request(function,args) else DECLINED
                async with self.dungeon_workers.town_manufacture_admission:
                    result=await self.dungeon_workers.town_queue.run(owned_manufacture,timing=queue_timing)
                if result is not DECLINED:return result
                return await self._run_world(function,args,work,queue_timing)
        if kind in (0xf4,0xfd,0x104,0x18c,0x370,0x551,0x6e7,0x80d,0xb0e) and self.dungeon_workers.owner_request(function,args):
            session=function.__self__;town=session.phase=='town_ready' or kind==0x80d
            queue_timing['lane']={0xf4:'town-quest-claim' if town else 'dungeon-quest-claim',0xfd:'town-dialogue',
                0x104:'town-wear',0x18c:'town-repair',0x370:'town-category-sort',0x551:'town-bank-transfer',0x6e7:'town-mystic',
                0x80d:'town-shop-catalogue',0xb0e:'town-tenebros-selection'}[kind]
            return await self.dungeon_workers.run(session,work,timing=queue_timing,town=town)
        if self.dungeon_workers.retired_room_report(function,args):
            # After the committed exit, keep this actor's original request,
            # mailbox and publication. Only skip the general admission queue.
            queue_timing['lane']='town-return-report'
            return await self.dungeon_workers.run(function.__self__,work,timing=queue_timing,town=True)
        if kind in (0x110,0x113,0x65e) and self.dungeon_workers.ordinary_clear_action(function,args):
            # Preserve the original world and mailbox scopes. Use the actor's
            # existing admission for requests from its committed result scene.
            async with self.dungeon_workers.admit(function.__self__,timing=queue_timing):
                queue_timing['lane']='dungeon-clear-exit' if kind==0x110 else 'dungeon-clear-consumable'
                def settled_action():
                    return work() if self.dungeon_workers.ordinary_clear_action(function,args) else DECLINED
                result=await self.dungeon_workers.queue.run(settled_action,timing=queue_timing)
                if result is not DECLINED:return result
                return await self._run_world(function,args,work,queue_timing)
        if self.dungeon_workers.post_part_report(function,args):
            queue_timing['lane']='dungeon-report'
            return await self.dungeon_workers.run(function.__self__,work,timing=queue_timing)
        if kind==0xfb and self.dungeon_workers.dungeon_fb(function,args):
            # Keep the original world, mailbox and expiry scopes inside the
            # worker. Only admission belongs to the loaded actor or party.
            queue_timing['lane']='dungeon-world'
            return await self.dungeon_workers.run(function.__self__,work,timing=queue_timing)
        if kind==0x37f and self.dungeon_workers.solo_transition(function,args,mirror_only=True):
            # The same actor turn owns eligibility and the original Mirror SQL.
            # Shared admission and final route publication keep their locks.
            async with self.dungeon_workers.admit(function.__self__,timing=queue_timing):
                queue_timing['lane']='town-mirror-entry'
                def confirm_mirror():
                    if not self.dungeon_workers.solo_transition(function,args,mirror_only=True):return DECLINED
                    return work()
                async with self.dungeon_workers.mirror_entry_admission:
                    result=await self.dungeon_workers.town_queue.run(confirm_mirror,timing=queue_timing)
                if result is not DECLINED:return result
                return await self._run_world(function,args,work,queue_timing)
        if self.dungeon_workers.candidate(function,args):
            queue_timing['lane']='dungeon'
            if self.dungeon_workers.town_periodic(function,args)and not kwargs.get('_mailbox_only',False):
                queue_timing['lane']='town'
                return await self.dungeon_workers.run_upkeep(function.__self__,work,timing=queue_timing)
            transition=self.dungeon_workers.solo_transition(function,args)
            own_preparation=self.dungeon_workers.town_preparation(function,args)or transition
            preparation=own_preparation and(transition or args[0].kind in(0x28,0x227))
            movement=not own_preparation and self.dungeon_workers.town_movement(function,args)
            queue_timing['town_movement']=movement
            town=own_preparation or movement
            if town:queue_timing['lane']='town'
            pickup=not town and bool(args) and args[0].kind==0xd0
            return await self.dungeon_workers.run(function.__self__,work,timing=queue_timing,town=town,pickup=pickup,death=self.dungeon_workers.death_waiter(function,args),door=not town and bool(args)and args[0].kind==0xbb,preparation=preparation,selection=preparation and args[0].kind==0x28)
        if kind==0xff23 and self.dungeon_workers.dungeon_title_capability(function,args):
            # Existing combat admission already handles stable FF23. During
            # a load or settlement, keep the original shared handler and
            # lock scopes but admit the report through its own dungeon turn.
            async with self.dungeon_workers.admit(function.__self__,timing=queue_timing):
                queue_timing['lane']='dungeon-title-capability'
                def title_capability():
                    return work() if self.dungeon_workers.dungeon_title_capability(function,args) else DECLINED
                result=await self.dungeon_workers.queue.run(title_capability,timing=queue_timing)
                if result is not DECLINED:return result
                # Keep the party turn during a fallback to preserve peer order.
                return await self._run_world(function,args,work,queue_timing)
        if kind in (0x50a,0x50c) and self.dungeon_workers.guild_bank_transfer(function,args):
            session=function.__self__
            queue_timing['lane']='guild-bank-transfer'
            def guild_transfer():
                return work() if self.dungeon_workers.guild_bank_transfer(function,args) else DECLINED
            async with self.dungeon_workers.admit(session,timing=queue_timing):
                result=await self.dungeon_workers.town_queue.run(guild_transfer,timing=queue_timing)
                if result is not DECLINED:return result
                return await self._run_world(function,args,work,queue_timing)
        if self.economy.candidate(function,args):
            if args[0].kind in OWN_TOWN_STACK|{0x438,0x1c4,0x8b1}:
                # These own-inventory operations share the town executor and
                # retain their account/domain, SQLite and publication scopes.
                session=function.__self__;event=args[0]
                queue_timing['lane']={0x438:'town-identification',0x1c4:'town-socket',0x8b1:'town-socket'}.get(event.kind,'town-inventory')
                def owned_inventory():
                    return work() if self.economy.selected(session,event) else DECLINED
                async with self.dungeon_workers.admit(session,timing=queue_timing):
                    queue=self.dungeon_workers.town_queue
                    world_worker=self.business_queue
                    # Reuse an idle execution thread when all town workers
                    # are occupied. This operation still takes its own actor
                    # and the original shared-state locks inside the worker.
                    if (event.kind in OWN_TOWN_STACK and queue.inflight>=queue.capacity
                            and not world_worker.inflight and not world_worker.waiters):
                        queue=world_worker
                        queue_timing['lane']='inventory-overflow'
                    result=await queue.run(owned_inventory,timing=queue_timing)
                    if result is not DECLINED:return result
                    return await self._run_world(function,args,work,queue_timing)
            session=function.__self__;event=args[0]
            async with self.dungeon_workers.admit(session,timing=queue_timing):
                owned_shop=kind==0x80f and self.dungeon_workers.owner_request(function,args)
                queue_timing['lane']='economy-owned-shop' if owned_shop else 'economy'
                # All paths retain actor/economy admission and their original
                # worker scopes. An ordinary shop sale uses no shared gate.
                world=(self.world_gate.parallel(label=f'economy:0x{kind:x}',timing=queue_timing)
                       if not owned_shop and kind not in OWN_TOWN_EQUIPMENT|{0x196} else nullcontext())
                def invoke_economy():
                    if owned_shop and not self.dungeon_workers.owner_request(function,args):
                        return DECLINED
                    return self.economy.invoke(session,event,work)
                async with self.economy.admit(kind,queue_timing),world:
                    result=await self.economy.queue.run(invoke_economy,timing=queue_timing)
                if result is not DECLINED:return result
                return await self._run_world(function,args,work,queue_timing)
        from els_server.domain.dungeon_requests import priority_call
        if kind in (0xff26, 0x42c, 0x42f):
            from els_server.domain.equipment_inspect_flow import renewal_request

            def loaded_request():
                if kind != 0xff26:
                    return (self.dungeon_workers.dungeon_mount_request(function, args)
                            and len(function.__self__.dungeon_participants) > 1)
                return priority_call(function, args) and renewal_request(function.__self__, args[0])

            if loaded_request():
                session = function.__self__
                queue_timing['lane'] = 'dungeon-world' if kind == 0xff26 else 'dungeon-mount'
                if kind == 0xff26:
                    flags = []
                    if getattr(session, 'mount_touched', False):
                        flags.append('mount_touched')
                    if session.mailbox.messages or session.mailbox.moves:
                        flags.append('pending_mail')
                    queue_timing['inspection_admission_state'] = '+'.join(flags) or 'neither'

                def renew():
                    return work() if loaded_request() else DECLINED

                async with self.dungeon_workers.admit(session, timing=queue_timing):
                    queue = self.dungeon_workers.queue
                    gate = self.world_gate
                    if (queue.inflight >= self.dungeon_workers.workers and gate.background_available()
                            and not gate.readers and not self.business_queue.inflight and not self.business_queue.waiters):
                        return await self._run_world(function, args, work, queue_timing)
                    result = await queue.run(renew, timing=queue_timing)
                    if result is not DECLINED:
                        return result
                    return await self._run_world(function, args, work, queue_timing)
        if kind==0xaa4 and priority_call(function,args):
            session=function.__self__;event=args[0]
            room=self.world.dungeons.room(session)
            if (room is not None and not room.aborted and room.leader is session
                    and room.phase in ('active','part_end') and room.owner_party is not room.party
                    and self.world.party_of.get(session) is room.owner_party
                    and event.payload_mode==0 and len(event.payload)==16
                    and event.performers in ((),(0,)) and event.uid==event.target_uid==2**64-1):
                # Both Striker rooms use the parent party's admission. Keep
                # the original world/mailbox scopes and roster checks.
                queue_timing['lane']='dungeon-world'
                return await self.dungeon_workers.run(session,work,timing=queue_timing)
        if kind in (0x1f8,0x4d1) and self.dungeon_workers.own_empty_dungeon_report(function,args):
            # Keep the same actor/party turn if its scene changes while queued.
            async with self.dungeon_workers.admit(function.__self__,timing=queue_timing):
                queue_timing['lane']='dungeon-empty-report'
                def settled_report():
                    return work() if self.dungeon_workers.own_empty_dungeon_report(function,args) else DECLINED
                result=await self.dungeon_workers.queue.run(settled_report,timing=queue_timing)
                if result is not DECLINED:return result
                return await self._run_world(function,args,work,queue_timing)
        if kind in (0x3e9,0x3be,0x3a4,0x38e) and priority_call(function,args):
            from els_server.domain.session_auxiliary import dungeon_auxiliary_envelope
            session=function.__self__;event=args[0]

            def settled_status():
                from els_server.domain.equipment_chip_flow import current_lease
                return (type(session)is FriendsSession and session.phase=='dungeon_active'
                        and session.dungeon_substage_synced and session.part_end_notified
                        and not session.gate_stage_loading and not session.dungeon_return_pending
                        and not session.clear_notified and not session.dungeon_failed
                        and not session.coop_error and not session.social_overflow
                        and current_lease(session))

            if kind==0x38e:
                from els_server.native_reply_tunnel import native_size
                from els_server.status_report_tunnel import report_length,town_report
                size=native_size(31+8*len(event.performers)+len(event.payload))
                report=report_length(size) and settled_status() and town_report(event)
            elif kind==0x3e9:
                report=(event.performers==(0,) and event.uid==event.target_uid==2**64-1
                        and event.payload_mode==0 and len(event.payload)==306)
            else:
                report=dungeon_auxiliary_envelope(event)
            if report:
                # The native report keeps its complete world/mailbox handler.
                # Recheck the loaded dungeon turn before leaving world admission.
                async with self.dungeon_workers.admit(function.__self__,timing=queue_timing):
                    queue=self.dungeon_workers.queue
                    gate=self.world_gate
                    if (queue.inflight>=self.dungeon_workers.workers and gate.background_available()
                            and not gate.readers and not self.business_queue.inflight and not self.business_queue.waiters):
                        return await self._run_world(function,args,work,queue_timing)
                    queue_timing['lane']='dungeon-world'
                    def loaded_report():
                        if not priority_call(function,args) or (kind==0x38e and not settled_status()):
                            return DECLINED
                        return work()
                    result=await queue.run(loaded_report,timing=queue_timing)
                    if result is not DECLINED:return result
                    return await self._run_world(function,args,work,queue_timing)
        if (len(args)==1 and kind in(0x113,0x213,0x460,0x65e,0xdcb,0xff22)and priority_call(function,args)
                and (kind!=0x213 or (args[0].performers in ((),(0,)) and args[0].uid==args[0].target_uid==2**64-1
                    and args[0].payload_mode==0 and len(args[0].payload)==4))
                and (kind!=0x65e or (args[0].performers in ((),(0,)) and args[0].uid==args[0].target_uid==2**64-1
                    and args[0].payload_mode==0 and len(args[0].payload)==5))
                and (kind not in (0x113,0x65e) or (type(function.__self__)is FriendsSession
                    and function.__self__.phase=='dungeon_active'and function.__self__.dungeon_substage_synced
                    and not function.__self__.gate_stage_loading and not function.__self__.dungeon_return_pending
                    and not function.__self__.clear_notified and not function.__self__.dungeon_failed))):
            # Loaded battle work retains the original world-locked handler,
            # including FF22 receipt validation and peer equipment delivery.
            # Only admission moves to the existing dungeon queue.
            queue_timing['lane']='dungeon-world'
            return await self.dungeon_workers.run(function.__self__,work,timing=queue_timing,pickup=args[0].kind in(0x113,0x460))
        session=self.dungeon_workers.session_for(function,args)
        # World admission must not wait on an actor already running outside it.
        domain=self.dungeon_workers.admit(session,timing=queue_timing) if session is not None else nullcontext()
        async with domain:
            return await self._run_world(function,args,work,queue_timing)

    async def _run_world(self,function,args,work,queue_timing):
        from els_server.domain.dungeon_requests import priority_call
        queue_timing['lane']='world'
        world_started=time.perf_counter()
        kind=getattr(args[0],'kind',None) if args else None
        label=f'world:0x{kind:x}' if type(kind) is int else 'world'
        async with self.world_gate.exclusive(dungeon=priority_call(function,args),label=label,timing=queue_timing):
            queue_timing['world_gate_wait_ms']=(time.perf_counter()-world_started)*1000
            return await self.business_queue.run(work,timing=queue_timing)

    def _worker_call(self,function,args,kwargs,submitted,capture=None,queue_timing=None):
        worker_entered=time.perf_counter()
        from els_server.dungeon_workers import FB_EXPIRY_SCOPE,OWNER_REQUEST_SCOPE,WardrobeCatalog
        pending_wakes={}if queue_timing is not None and queue_timing.get('town_movement')else None
        wake_token=None
        if queue_timing is not None:queue_timing.setdefault('batch_started_at',worker_entered)
        from els_server.performance import captured_calls,worker_timing,request_category
        sample=dict(clock_before_ms=0.,domain_ms=0.,clock_after_ms=0.,after_reply_ms=0.,queue_ms=0.,admission_ms=0.,executor_ms=0.,batch_wait_ms=0.,handler_ms=0.,projection_ms=0.,projection_loads=0,projection_hits=0,registry_ms=0.,registry_checks=0,sql_begin_wait_ms=0.,sql_finish_wait_ms=0.,sql_finish_busy=0,sql_writer_held_ms=0.,sql_busy=0,sql_rollbacks=0,failed=True)
        if function.__name__=='handle' and len(args)==1 and getattr(args[0],'event_id',None)==0x202:
            sample['_writer_request_kind']=args[0].kind
            if args[0].kind in (0x1f8,0x4d1):
                event=args[0]
                sample['dungeon_empty_report_envelope']=self.dungeon_workers.empty_dungeon_report_envelope(event)
            if args[0].kind == 0xff26 and queue_timing and 'inspection_admission_state' in queue_timing:
                sample['inspection_admission_state'] = queue_timing['inspection_admission_state']
        request=None;handler_finished_at=None;town_buff_binding=None
        town_followup_route='no_reply_proof'
        def invoke():
            nonlocal request,handler_finished_at
            started=time.perf_counter();cpu_started=time.thread_time();sample['queue_ms']=(started-submitted)*1000
            sample['lane']=queue_timing.get('lane','world')if queue_timing is not None else'world'
            request=request_category(function,args)
            if queue_timing is not None:
                admitted=queue_timing.get('admitted_at',submitted)
                batch_started=queue_timing.get('batch_started_at',started)
                sample['admission_ms']=(admitted-submitted)*1000
                sample['executor_ms']=(batch_started-admitted)*1000
                sample['batch_wait_ms']=(started-batch_started)*1000
                sample['account_wait_ms']=queue_timing.get('account_wait_ms',0.)
                sample['world_gate_wait_ms']=queue_timing.get('world_gate_wait_ms',0.)
                for key in ('economy_slot_wait_ms','economy_slot_blockers','economy_slot_history_truncated'):
                    if key in queue_timing:sample[key]=queue_timing[key]
                if 'world_gate_blockers' in queue_timing:
                    sample['world_gate_blockers']=queue_timing['world_gate_blockers']
                    sample['world_gate_history_truncated']=queue_timing['world_gate_history_truncated']
                for name in ('dungeon_admission_wait_ms', 'dungeon_admission_blockers',
                             'dungeon_admission_history_truncated', 'dungeon_admission_rekey_ms'):
                    if name in queue_timing:
                        sample[name] = queue_timing[name]
            try:
                from els_server.diagnostic_evidence import rejection_scope
                with worker_timing(sample),rejection_scope(sample):
                    from els_server.gameplay_progress import handler_started,handler_finished
                    progress_before=handler_started(getattr(function,'__self__',None),function)
                    from els_server.domain.native_session_sources import capture as capture_native_sources
                    result=capture_native_sources(function,args,kwargs,invoke_scoped)
                    handler_finished(getattr(function,'__self__',None),function,args,kwargs,result,sample.get('observations',()),progress_before)
                sample['failed']=False
                return result
            finally:
                session=getattr(function,'__self__',None)
                if type(session)is FriendsSession:
                    from els_server.periodic_work import next_poll_deadline
                    session._periodic_due=next_poll_deadline(self,session,time.monotonic())
                sample['handler_ms']=(time.perf_counter()-started)*1000
                sample['worker_cpu_ms']=(time.thread_time()-cpu_started)*1000
                if session is not None and getattr(function,'__name__','')=='periodic_notifications' and sample.get('observations'):
                    pending=getattr(session,'_diagnostic_periodic_events',None)
                    if pending is None:session._diagnostic_periodic_events=pending=deque(maxlen=8)
                    pending.extend(sample['observations'])
                handler_finished_at=time.perf_counter()
        def invoke_scoped():
            nonlocal town_buff_binding,town_followup_route
            from els_server.storage.read_scope import committed_reads
            board=getattr(self,'_ereda_board',None)
            star_owners=() if board is None else board.star_owners
            with committed_reads(connections=self.read_connections,occupation_star_owners=star_owners):
                result=invoke_with_reads()
                session=getattr(function,'__self__',None)
                if type(session)is FriendsSession and function.__name__ in ('handle','periodic_notifications'):
                    from els_server.domain.dungeon_result_stats import finalize
                    result=finalize(session,result)
                if publication_proof is not None:
                    if publication_proof[1] in (0x1f8,0x4d1) and result:
                        publication_proof[2]=None
                    if publication_proof[1]==0x460 and publication_proof[2] is not None:
                        if not session._essence_debit_reply(result,allow_effects=publication_proof[3][3]):
                            publication_proof[2]=None
                    if publication_proof[1]==0x64e:
                        if henir_isolation is not OWNER_REQUEST_SCOPE:
                            town_followup_route='shared_worker_scope'
                        elif len(result)!=1 or result[0].event_id!=0x201 or result[0].kind!=0x3a2:
                            town_followup_route='reply_shape'
                        else:
                            town_followup_route='view_recheck'
                            town_buff_binding=(session.account,session.account.store,session.shop_session_id,session.active_map)
                return result
        def invoke_with_reads():
            from els_server.domain.session_auxiliary import auxiliary_call,activity_due
            if auxiliary_call(function,args):
                started=time.perf_counter()
                try:return function(*args,**kwargs)
                finally:sample['domain_ms']=(time.perf_counter()-started)*1000
            session=getattr(function,'__self__',None)
            timer=getattr(getattr(session,'activity2026_awards',None),'online',None)
            activity=isinstance(session,LocalSession) and function.__name__ in ('handle','periodic_notifications') and timer is not None
            observe_clock=(getattr(timer,'observe_background',timer.observe)if function.__name__=='periodic_notifications'else timer.observe)if activity else None
            observed=activity and not kwargs.get('_mailbox_only',False)and activity_due(function,args)
            if observed:
                started=time.perf_counter()
                try:observe_clock(session)
                finally:sample['clock_before_ms']=(time.perf_counter()-started)*1000
            started=time.perf_counter()
            catalogue_only=False
            try:
                from els_server.domain.client_reward_power import scope as client_power_scope
                with client_power_scope(function,args) as call_args:
                    if henir_isolation is FB_EXPIRY_SCOPE:options={**kwargs,'_fb_expiry':True}
                    elif isinstance(henir_isolation,WardrobeCatalog):options={**kwargs,'_wardrobe_catalog':True}
                    else:options=kwargs
                    result=function(*call_args,**options)
                if (observed and queue_timing is not None and queue_timing.get('lane')=='town-shop-catalogue'
                        and len(result)==1 and result[0].event_id==0x201 and result[0].kind==0x80e
                        and self.dungeon_workers.owner_request(function,args)):
                    from els_server.domain.attendance_online_2026 import PairClocks
                    catalogue_only=type(timer)is PairClocks
            finally:
                sample['domain_ms']=(time.perf_counter()-started)*1000
                # Keep existing notices from committed state. A pure catalogue
                # does not need a second clock commit after rendering.
                if observed and not catalogue_only:
                    started=time.perf_counter()
                    try:observe_clock(session)
                    finally:sample['clock_after_ms']=(time.perf_counter()-started)*1000
            from els_server.domain.session_auxiliary import maintenance_reply,town_peer_reply
            maintenance=(function.__name__=='handle' and len(args)==1
                         and maintenance_reply(session,args[0],result))
            if (not observed and function.__name__=='periodic_notifications'
                    and type(session)is FriendsSession and session.phase=='town_ready'
                    and result and town_peer_reply(result)):
                maintenance=True
            flow=getattr(session,'activity2026_awards',None) if activity and (observed or result) and not maintenance else None
            after=getattr(flow,'after_reply',None)
            if after is None:return result
            # A sliced notification can resume after another member's shared
            # reward levels this actor. Refresh the existing clock before its
            # mail/display projection when that slice emits a real response.
            if not observed and (not(function.__name__=='handle'and not activity_due(function,args,after=True))
                    or(function.__name__=='handle'and len(args)==1 and args[0].kind==0x9e)):
                started=time.perf_counter()
                try:observe_clock(session)
                finally:sample['clock_after_ms']=(time.perf_counter()-started)*1000
            started=time.perf_counter()
            try:return after(session,result)
            finally:sample['after_reply_ms']=(time.perf_counter()-started)*1000
        peer_session=getattr(function,'__self__',None)
        peer_window=(type(peer_session)is FriendsSession and peer_session.phase=='town_ready'
            and(function.__name__=='periodic_notifications' or self.dungeon_workers.town_peer_delivery(function,args)))
        if peer_window:peer_session._peer_drain_open=True
        henir_isolation=None
        publication_proof=None
        publication_token=None
        try:
            lane=queue_timing.get('lane') if queue_timing is not None else None
            if (lane in ('town-identification','dungeon-empty-report') or (lane=='town-report' and args[0].kind==0x64e)
                    or (lane=='town-quest-claim' and args[0].kind==0xf4)
                    or (lane=='dungeon-world' and args[0].kind in (0x113,0x213,0x460,0x65e,0xdcb))):
                publication_proof=[peer_session,args[0].kind,None,None]
                publication_token=_town_reply_publication.set(publication_proof)
            if pending_wakes is not None:wake_token=_town_move_wakes.set(pending_wakes)
            from els_server.domain.gameplay_announcements import collect
            defer_periodic=queue_timing is not None and queue_timing.get('defer_periodic_locks',False)
            scope_options={'defer_periodic':True} if defer_periodic else {}
            with collect(), self.dungeon_workers.worker_scope(function,args,timing=sample,**scope_options) as henir_isolation:
                sample['scope_wait_ms']=(time.perf_counter()-worker_entered)*1000
                if self.dungeon_workers.gm_player_read(function,args):return invoke()
                independent=self.dungeon_workers.candidate(function,args)if henir_isolation is None else henir_isolation
                if independent or self.economy.candidate(function,args)or self.dungeon_workers.post_part_report(function,args):return invoke()
                with timed_lock(self.world_lock,sample,'worker_world_wait_ms'):
                    result=invoke()
                    if publication_proof is not None and publication_proof[1] in (0x113,0x65e):
                        peer_session._complete_consumable_reply_view(args[0],result,publication_proof,sample)
                    if publication_proof is not None and publication_proof[1]==0x213:
                        self._remember_title_reply_view(peer_session,args[0],result,publication_proof)
                    if publication_proof is not None and publication_proof[1]==0xdcb and not result:
                        event=args[0]
                        from els_server.consumable_lane import epoch,selected
                        if (event.event_id==0x202 and event.performers==(0,) and event.payload_mode==0
                                and event.uid==event.target_uid==2**64-1 and len(event.payload)==4
                                and selected(peer_session) and peer_session not in self.world.members
                                and not getattr(peer_session,'mount_touched',False)
                                and self.realtime.unchanged_scope(self,(peer_session,))):
                            publication_proof[2]=self.realtime.view
                            publication_proof[3]=epoch(peer_session)
                    return result
        finally:
            try:
                if peer_window:peer_session._peer_drain_open=False
                try:
                    if not self.dungeon_workers.gm_player_read(function,args)and not (getattr(function,'__name__',None)=='periodic_notifications'and queue_timing is not None and 'batch_started_at'in queue_timing):
                        independent=(self.dungeon_workers.candidate(function,args)or self.dungeon_workers.post_part_report(function,args))if henir_isolation is None else henir_isolation
                        from els_server.dungeon_workers import PreentryInspection
                        if independent is FB_EXPIRY_SCOPE or independent is OWNER_REQUEST_SCOPE:
                            independent=False
                        if isinstance(independent,PreentryInspection):
                            independent=independent.renewed and not sample['failed']
                        wardrobe_scope=independent if isinstance(independent,WardrobeCatalog) else None
                        if wardrobe_scope is not None:independent=False
                        publication_started=time.perf_counter();published=False
                        try:
                            if (not sample['failed'] and wardrobe_scope is not None
                                    and self.registry.enabled(peer_session.identity['id'])
                                    and wardrobe_scope.current(peer_session)):
                                sample['publication_reused_wardrobe']=True
                                sample['publication_world_wait_ms']=0.
                            elif not sample['failed'] and publication_proof is not None and (
                                    reuse:=self._confirmed_reply_publication(peer_session,publication_proof)):
                                sample[reuse]=True
                                sample['publication_world_wait_ms']=0.
                            elif sample.get('consumable_publication_check')!='refreshing':
                                if (not sample['failed'] and town_buff_binding is not None
                                        and self._published_town_buff_route(peer_session,args[0],town_buff_binding)):
                                    sample['publication_town_buff_opportunistic']=True
                                    independent=True
                                self.dungeon_workers.publish(function,args,failed=sample['failed'],independent=independent,timing=sample)
                            published=sample.get('consumable_publication_check')!='refreshing'
                        finally:
                            sample['publication_ms']=(time.perf_counter()-publication_started)*1000
                            if (sample.get('_writer_request_kind')==0x64e
                                    and sample.get('publication_world_wait_ms',0.)>=60):
                                sample['town_followup_publication_route']=town_followup_route
                            sample['publication_failed']=not published
                finally:
                    if publication_token is not None:
                        _town_reply_publication.reset(publication_token)
                    if wake_token is not None:
                        _town_move_wakes.reset(wake_token)
                        # A producer held world while appending to peer mailboxes.
                        # Wake their socket loops only after publication released it.
                        def notify(events):
                            for event in events:event.set()
                        # One cross-thread IOCP wake per listener loop, instead of
                        # one kernel wake for every recipient of the same move.
                        for loop,events in pending_wakes.items():loop.call_soon_threadsafe(notify,tuple(events))
            finally:
                if handler_finished_at is not None:
                    sample['worker_tail_ms']=(time.perf_counter()-handler_finished_at)*1000
                    sample['worker_total_ms']=(time.perf_counter()-worker_entered)*1000
                    self.performance.record(getattr(function,'__name__','other'),sample,request=request)
                    sample.pop('_writer_request_kind',None)
                    if capture is not None:capture.append(dict(sample))
                claim=queue_timing.get('periodic_claim') if queue_timing is not None else None
                if claim is not None:
                    claim.worker_finished_at=time.perf_counter()
                    claim.worker_sample=sample


    def _remember_title_reply_view(self,session,event,replies,proof):
        # Equipment persistence and peer title delivery have already finished.
        # Reuse only the transport view for an unchanged loaded room/actor.
        if (type(session)is not FriendsSession or session.phase!='dungeon_active'
                or not session.dungeon_substage_synced or session.gate_stage_loading
                or session.dungeon_return_pending or session.clear_notified or session.dungeon_failed
                or session.dungeon_run is None or len(event.payload)!=4):
            return
        from els_server.domain.equipment_chip_flow import current_lease
        if not current_lease(session):return
        confirmations=[e for e in replies if e.event_id==0x201 and e.kind==0x214
                       and e.payload==bytes(4)+event.payload]
        room=self.world.dungeons.room(session)
        if room is not None and (room.phase!='active' or room.aborted):return
        members=room.members if room is not None else (session,)
        # Initial buff snapshots for this exact room can accompany the
        # equipment ACK. Keep them and validate the same member transport.
        owners={member.account.uid.to_bytes(8,'big') for member in members}
        if len(confirmations)!=1 or any(
                e is not confirmations[0] and not(e.event_id==0x201 and (
                    e.kind==0x106 and e.payload[:2]==bytes((0x84,3))
                    or e.kind==0x3a3 and e.payload[:8] in owners)) for e in replies):
            return
        if self.realtime.unchanged_scope(self,members):
            from els_server.consumable_lane import epoch
            proof[2]=self.realtime.view
            proof[3]=(epoch(session),room,members)

    def _published_town_buff_route(self,session,event,binding):
        # A self-only town 3A2 changes no realtime route. Check the existing
        # route again even when the global periodic publication is due.
        # The normal publisher still runs whenever the world lock is free.
        account=session.identity['id']
        if (not self.registry.enabled(account)
                or binding!=(session.account,session.account.store,session.shop_session_id,session.active_map)
                or not self.dungeon_workers.own_town_followup(session.handle,(event,))):
            return False
        view=self.realtime.view
        return (view.bindings.get(account)==session.shop_session_id
                and dict(self.realtime.last_enabled or ()).get(account) is True
                and self.realtime.same_scope(self,(session,))
                and view is self.realtime.view)

    def _confirmed_reply_publication(self,session,proof):
        _,kind,view,binding=proof
        if view is None:return None
        if kind in (0x1f8,0x4d1):
            from els_server.consumable_lane import epoch
            if (not session._reusable_consumable_route() or epoch(session)!=binding
                    or not self.realtime.unchanged_scope(self,(session,))):
                return None
            sample='publication_reused_dungeon_empty_report'
        elif kind in (0x113,0x65e,0xdcb):
            from els_server.consumable_lane import epoch,selected
            if kind==0xdcb:
                if (not selected(session) or session in self.world.members
                        or getattr(session,'mount_touched',False)):
                    return None
                sample='publication_reused_dcb'
            else:
                if not session._reusable_consumable_route():return None
                sample='publication_reused_consumable'
            if epoch(session)!=binding:return None
        elif kind==0x213:
            lease,room,members=binding
            from els_server.consumable_lane import epoch
            if (view is not self.realtime.view or session.dungeon_run is None or epoch(session)!=lease
                    or self.world.dungeons.room(session) is not room
                    or (room is not None and (room.phase!='active' or room.aborted or room.members!=members))
                    or not self.realtime.unchanged_scope(self,members)):
                return None
            playing=self.playing.copy()
            with self.registry.enabled_snapshot() as enabled:
                if (self.realtime.last_enabled==tuple((account,enabled.get(account,False)) for account in playing)
                        and all(enabled.get(member.identity['id'],False) for member in members)
                        and view is self.realtime.view and time.monotonic()<self.realtime.next_periodic):
                    return 'publication_reused_title'
            return None
        elif kind==0x460:
            from els_server.consumable_lane import epoch
            owner_epoch,room,members,_=binding
            if (len(members)<2 or not self.dungeon_workers.dungeon_owner_request(session)
                    or epoch(session)!=owner_epoch or self.world.dungeons.room(session) is not room
                    or members!=room.members or not self.realtime.unchanged_scope(self,members)):
                return None
            playing=self.playing.copy()
            with self.registry.enabled_snapshot() as enabled:
                if (self.realtime.last_enabled!=tuple((account,enabled.get(account,False)) for account in playing)
                        or not all(enabled.get(member.identity['id'],False) for member in members)):
                    return None
            # A previously disabled member can be eligible again without
            # changing any transport row. Prove the saved routes exist.
            for member in members:
                account=member.identity['id']
                if (view.bindings.get(account)!=member.shop_session_id or account not in view.manifests
                        or any(view.routes.get((account,room.seed,peer.account.uid))!=(peer.identity['id'],member.account.uid)
                               for peer in members if peer is not member)):
                    return None
            sample='publication_reused_essence'
        elif kind==0x438:
            lease,party,members=binding
            current_party=self.world.party_of.get(session)
            if (not self.dungeon_workers.settled_town_lease(session)
                    or lease!=(session.account,session.account.store,session.shop_session_id,session.active_map)
                    or current_party is not party or self.world.members.get(session)!=(1,session.active_map)
                    or session in self.world.player_trades.by_session):
                return None
            if party is not None:
                if party.get('run') is not None or members!=tuple(party['members']):return None
                if any(self.world.party_of.get(m)is not party
                        or not self.dungeon_workers.settled_town_lease(m)
                        or self.world.members.get(m)!=(1,session.active_map)
                        or view.bindings.get(m.identity['id'])!=m.shop_session_id for m in members):
                    return None
                with self.registry.enabled_snapshot() as enabled:
                    if not all(enabled.get(m.identity['id'],False) for m in members):return None
                if view is self.realtime.view and time.monotonic()<self.realtime.next_periodic:
                    return 'publication_reused_identification'
                return None
            sample='publication_reused_identification'
        else:
            if (not self.dungeon_workers.settled_town_lease(session)
                    or binding!=(session.account,session.account.store,session.shop_session_id,session.active_map)):
                return None
            if kind==0xf4:
                if (self.world.members.get(session)!=(1,session.active_map)
                        or session in self.world.party_of or session in self.world.player_trades.by_session
                        or getattr(session,'mount_touched',False)):
                    return None
                sample='publication_reused_quest_claim'
            else:sample='publication_reused_town_followup'
        if (self.registry.enabled(session.identity['id']) and view is self.realtime.view
                and time.monotonic()<self.realtime.next_periodic):
            return sample
        return None

    async def periodic_batch(self,sessions):
        # At most one scheduler batch is queued. Each member retains an
        # independent committed-read scope and before/after activity clock.
        if len(sessions)>16:raise ValueError('Periodic batch bounds')
        submitted=time.perf_counter();queue_timing={}
        def invoke():
            queue_timing['batch_started_at']=time.perf_counter()
            try:
                rooms=set();result=[]
                for session in sessions:
                    options={'_rooms':rooms} if isinstance(session,FriendsSession) else {}
                    try:
                        messages=self._worker_call(session.periodic_notifications,(),options,submitted,queue_timing=queue_timing)
                        result.append((messages,None))
                    except Exception as error:result.append((None,error))
                return result
            finally:self.dungeon_workers.publish(invoke,(),periodic=True)
        try:
            async with self.world_gate.exclusive(label='periodic'):
                return await self.business_queue.run(invoke,timing=queue_timing)
        finally:invoke=None

    def periodic_chunks(self,sessions,*,claims=None):
        from els_server.periodic_work import periodic_chunks
        return periodic_chunks(self,sessions,claims=claims)

    async def start(self):
        def initialize():
            from els_server.domain.owned_growth_items import install as install_owned_growth
            install_owned_growth()
            from els_server.game_data import client_data
            client_data().npcs  # Verify both pinned definition packs before opening a save.
            from els_server.domain.reward_rules import dungeon_rewards
            dungeon_rewards(30000)
            if self.config.profile=='integrated_dx11':
                from els_server.domain.dungeon_routes import route_catalog
                from els_server.domain.dungeon_flow import local_rewards
                from els_server.domain.region_quests import region_catalog
                from els_server.domain.dungeon_rotation import rotation
                route_catalog();local_rewards();region_catalog();rotation()
            if self.config.profile=='integrated_dx11':
                from els_server.storage.characters import prepare_character_catalogs
                prepare_character_catalogs()  # Before opening a player writer or listener.
                # These verified tables are immutable for the lifetime of the process.
                # First character selection and first clear should not build them.
                from els_server.storage.epic_followups import prepare_static
                from els_server.storage.achievement_profiles import prepare_static as prepare_achievement_conditions
                from els_server.storage.title_counts import rules as prepare_title_count_rules
                from els_server.storage.titles import title_quest_ids
                prepare_static();prepare_achievement_conditions();prepare_title_count_rules();title_quest_ids()
                # Verify immutable economy definitions before the first reward writer.
                from els_server.domain.el_search_effects import catalog as collection_economy_catalog
                collection_economy_catalog()
                # Build immutable dungeon definitions before admitting the first player.
                from els_server.domain.dungeon_equipment_loot_rules import catalog as legacy_loot_catalog
                from els_server.domain.dungeon_loot_catalog import catalog as equipment_loot_catalog
                from els_server.domain.dungeon_material_loot_catalog import catalog as material_loot_catalog
                from els_server.domain.dungeon_source_loot import catalog as source_loot_catalog
                from els_server.domain.ordinary_misc_loot import catalog as misc_loot_catalog
                from els_server.domain.scene_actor_retirements import finite_sources
                from els_server.domain.normal_fatigue_rules import policy as fatigue_policy
                from els_server.domain.formal_npc_hp import policy as npc_hp_policy
                from els_server.domain.boss_npc_stats import policy as boss_stats_policy
                legacy_loot_catalog()
                equipment_loot_catalog()
                material_loot_catalog()
                source_loot_catalog()
                misc_loot_catalog()
                finite_sources()
                fatigue_policy()
                npc_hp_policy()
                boss_stats_policy()
                # Finish verified static readers and per-dungeon indices before player stores.
                from els_server.domain import (
                    elixir_economy, drop_pickup, equipment_economy, title_economy,
                    title_kill_rules, title_count_rules, title_clear_rules, title_bonus_counts,
                    title_essence, formal_npc_hp, random_mission_rules, local_artifact_rules,
                    native_line_triggers, raid_npc_stats, hot_time, resonance,
                    resonance_category_scroll, dungeon_population, summons, dungeon_spawns,
                    native_force_catalog, cooking_clear_materials, story_controller_retirements, known_resurrection_maps,
                    erp_potions_existing, environment_buff_flow, legacy_pve_exp, first_story_population,
                    mount_rules, instance_stats, native_hero_inputs, quick_bindings,
                    wisdom_potions, life_potions_existing, formal_raid_economy, character_stats,
                )
                elixir_economy.policy()
                drop_pickup.native_modes()
                equipment_economy.catalog()
                title_economy.effects()
                # Reward option filtering is immutable but otherwise first
                # runs under a kill/coin writer. Prepare before player stores.
                from els_server.domain.reward_attributes import option_rates
                option_rates()
                title_kill_rules.rules()
                title_count_rules.rules()
                title_clear_rules.rules()
                title_bonus_counts.effects()
                title_essence.rules()
                formal_npc_hp.raid_policy()
                random_mission_rules.policy()
                local_artifact_rules.policy()
                native_line_triggers.definitions()
                raid_npc_stats.policy()
                hot_time.policy()
                resonance.experience_multiplier()
                resonance.curve()
                resonance_category_scroll.scroll_items()
                dungeon_population._verified_population(0)
                dungeon_population._verified_population(1)
                dungeon_population._verified_population(2)
                native_force_catalog.by_skill()
                cooking_clear_materials.catalog()
                known_resurrection_maps.catalog()
                erp_potions_existing.definitions()
                environment_buff_flow.uniforms()
                legacy_pve_exp.policy()
                legacy_pve_exp.reference_policy()
                first_story_population.catalog()
                mount_rules.catalog()
                instance_stats.catalog()
                native_hero_inputs.policy()
                quick_bindings.mappings()
                wisdom_potions.definitions()
                life_potions_existing.definitions()
                formal_raid_economy.policy()
                character_stats._parameters()
                formal_raid_economy.circuits()
                formal_raid_economy.circuits(True)
                title_economy.dungeon_types()
                from els_server.domain import guild_rules,guild_quests
                guild_rules.catalog();guild_quests.catalog()
                # These immutable modules were first imported by native227.
                # Import only: all selected-actor reads/writes stay at arrival.
                from els_server import cleanup
                from els_server.domain import (
                    boosting_2026_region_entries, el_search_collection_quest,
                    tutorial_memory8_finale,
                )
                from els_server.storage import boosting_2026_gear_scroll_policy, challenge_scroll
                from els_server.domain.inventory_items import _item_wire_layout
                _item_wire_layout()
                # The observed first AD still imported these native consumers.
                # Build their static definitions before any player store opens.
                from els_server.domain import (
                    lithia_memory1_retirements, native_script_loot, public_controller_rules,
                )
                from els_server.storage import (
                    collection_synergy, elixir_economy as elixir_reward_store,
                    held_medals, legacy_pve_exp as legacy_experience_store,
                    ordinary_misc_loot as ordinary_misc_store,
                )
                held_medals.definitions()
                from els_server.storage.seal_quests import collection_quest_ids
                collection_quest_ids()
                from els_server.domain.hunter_chest_rules import _positions as hunter_positions
                hunter_positions()
                from els_server.domain.hunter_sphere_rules import definitions as hunter_sphere_definitions
                hunter_sphere_definitions()
                # These read-only town consumers were first compiled during
                # initial upkeep. Import before listening; no actor projection
                # or player write is performed by this preparation.
                from els_server.domain import companion_peer_sync,flask_flow,server_announcements
                # Actual first B3 still compiled these six modules on a live
                # actor. Their imports contain definitions only; no player
                # projection or write belongs in startup preparation.
                from els_server.domain import hunter_chest_flow,devildom1_raid2_controllers
                from els_server.protocol import npc_uid_map,hunter_chest_messages
                from els_server.storage import hunter_chest,title_kills
                from els_server.domain import guild_effects
                from els_server.storage import guild_economy
                from els_server.protocol.dungeon_messages import _member_layout
                _member_layout()
                from els_server.storage import (
                    flask as flask_storage,manufacture,tenebros_storage,
                    account_cartridge_registration,pet_support_periods,
                )
                server_announcements.policy()
                from els_server.domain.formal_npc_hp import ordinary_dungeon, initialization_factor
                for dungeon in sorted(map(int, npc_hp_policy()['maps'])):
                    ordinary_dungeon(dungeon)
                    initialization_factor(dungeon)
            from els_server.storage.game_schema import prepare
            from els_server.storage.characters import Characters
            prepare(self.config.state_file)
            from contextlib import closing
            import sqlite3
            from els_server.storage.achievement_history import ensure_indexes as prepare_achievement_indexes
            from els_server.storage.sqlite_timing import write_transaction
            with closing(sqlite3.connect(self.config.state_file,timeout=10))as db,write_transaction(db):
                prepare_achievement_indexes(db)
            Characters(self.config.state_file,1)
            from els_server.storage.character_slots import repair_existing_capacity
            repair_existing_capacity(self.config.state_file)
            from els_server.storage.master_presets import repair as repair_master_presets
            repair_master_presets(self.config.state_file)
            from els_server.storage.game_mail import initialize as initialize_mail
            initialize_mail(self.config.state_file)
        self.account=await self.call(initialize)
        from els_server.storage.accounts import Accounts
        self.registry=await self.call(Accounts,self.config.accounts_file)
        from els_server.domain.selected_2026_friends import install as install_friends_activities
        await self.call(install_friends_activities,self)
        from els_server.domain.abyss_weapon_campaign import install as install_abyss_campaign
        await self.call(install_abyss_campaign,self)
        if self.config.profile=='integrated_dx11':
            from els_server.storage.inventory_state import prepare_saved_inventories
            await self.call(prepare_saved_inventories,self.config.state_file)
            # All source registrations are installed; build static shop views
            # and quantity indexes before any listener admits players.
            from els_server.storage.shop_state import prepare_catalogs
            await self.call(prepare_catalogs)
        await self.call(self.checkpoints.prepare)
        first_board_refresh = None
        if self.config.profile=='integrated_dx11':
            from els_server.domain.henir_board_scores import run_application as ranking_runtime
            first_board_refresh = asyncio.Event()
            self._henir_board_task = asyncio.create_task(ranking_runtime(self, first_board_refresh))
            self._henir_board_task.add_done_callback(lambda _: first_board_refresh.set())
        await self._prepare_workers()
        from els_server.domain.black_market_flow import run_application as market_runtime
        self._black_market_alive=True
        self._black_market_task=asyncio.create_task(market_runtime(self))
        if first_board_refresh is not None:
            await first_board_refresh.wait()

    async def _prepare_workers(self):
        def prepare_modules():
            # These current guild/studio dispatchers were still compiled by
            # the first native login. Their imports contain no actor work.
            from els_server.domain import guild_system_flow,guild_banner_flow,guild_recruit,photo_zone_flow
            from els_server.protocol.protocol_codec import BOOTSTRAP_KEYS,encode_frame,decode_frame
            from els_server.protocol.local_messages import _character_unit_layout
            _character_unit_layout()
            # Construct both native cipher directions before opening a socket.
            # This private frame has no connection, sequence state or recipient.
            warmup=b'ELS native startup'
            frame=encode_frame(warmup,BOOTSTRAP_KEYS,iv=bytes(8))
            if decode_frame(frame,BOOTSTRAP_KEYS,expected_sequence=1).plaintext!=warmup:
                raise ValueError('Native startup codec preparation failed')
            # These modules were first compiled by real native login/roster/town
            # requests. Import after activity installation and before listeners;
            # actor reads, handlers and writers still execute on their own paths.
            from els_server.domain import (
                anvil_flow, anvil_rules, ariel_attendance_flow, ariel_attendance_mark,
                ariel_attendance_preview, artifact_flow, assembly_flow, avatar_set_flow,
                bag_expansion_flow, bank_view_flow, black_market_box_flow, board_ranking_flow,
                boosting_2026_buff, cartridge_exchange_flow, cartridge_recipe679_flow, cartridge_recipe679_rules,
                challenge_flow, challenge_scroll, character_lifecycle_flow, character_selection_flow,
                chip_circuit_transfer_flow, companion_flow, coupon_flow, dungeon_hp_c1,
                dungeon_native_actions, dungeon_settlement_commands, el_search_collection_flow, el_search_collection_tickets,
                el_shard_flow, el_shard_identification_flow, elixir_flow, elixir_peer_sync,
                ep_conversion, ep_conversion_flow, ep_guardian_necklaces, ep_shop,
                ep_shop_flow, epic_skip, equipment_cartridge_flow, equipment_chip_flow,
                equipment_circuit_flow, equipment_reforge_flow, equipment_reforge_transfer_flow, equipment_spell_exchange_flow,
                equipment_tuning, equipment_ui_flow, erp_potion_flow, exascale_color_flow,
                feta_exchange_flow, feta_exchange_rules, feta_gauge_flow, feta_limit_flow,
                field_travel, first_story_entry, fish_exchange_flow, fishing_attempt,
                fishing_village1500, fishing_vip_flow, friends_spawns, furniture_flow,
                group_challenge, growth_guide_flow, guidebook_flow, guild_agit_flow,
                guild_coin_flow, guild_initial_profile, guild_license_flow, guild_membership_flow,
                housing_access_flow, housing_layout_flow, housing_room_flow, known_resurrection_flow,
                local_bootstrap_clock, luciel_native_end, luciel_native_status, luciel_state,
                mail_flow, mailbox_extras, mainline_find_npc, manufacture_flow,
                market_conversion_flow, modern_ice_flow, modern_synthesis_flow, mount_flow,
                mount_racing_exchange_flow, mount_racing_selection, mount_reset_flow, native_force_exchange_flow,
                neblon_role_change_flow, normal_fatigue_flow, online_clock_transaction, option_conversion_existing_flow,
                paid_enhancement, party_recruitment, pending_part_end, pet_actions,
                pet_expedition_flow, pet_nutrition_flow, pet_progression_flow, pet_support_flow,
                player_mail_flow, profession_growth, promotion_reward_flow, purifier_exchange_flow,
                pve_economy_flow, pvp_material_exchange_flow, pvp_specialization_flow, quest_flow,
                quick_start_flow, raid_life_observation, raid_reward_flow, random_mission_flow,
                regional_material_exchange_flow, relationship_flow, reselection_flow, resonance_flow,
                resonance_page_expansion_flow, resonance_period_flow, rosso_reset, roster_account,
                session_dispatch, silver_mirror_flow, skill_page_shop_flow, skill_trait_reset,
                skill_trait_reset_flow, spell_socket_flow, tenebros_capacity_flow, tenebros_conversion_flow,
                tenebros_identification_flow, tenebros_storage_flow, title_flow, title_level_rules,
                town_travel, town_travel_flow, trade_board_authority, trade_board_flow,
                tutorial_progression, weapon_growth_flow, white_armor_flow, white_armor_rules,
                white_chip_decomposition_flow,
            )
            from els_server.storage import (
                account_key_bindings, anvil, ariel_attendance, ariel_cash,
                ariel_daily_special, assembly_state, avatar_sets, bank_view,
                boosting_2026_limited_pet, career_purchase_recovery, career_shop, careers,
                cartridge_exchange, cartridge_recipe679, challenge_group, challenge_state,
                character_selection, companion_receipt_inventory, companion_state, ep_conversion,
                ep_shop, epic_followups, equipment_circuits, equipment_restoration,
                feta_exchange_weekly, fish_exchange, fishing_attempt, fishing_vip,
                growth_guide, guidebook, housing_access, housing_layouts,
                housing_rooms, known_resurrection, luciel_state, master_presets,
                material_exchange, modern_ice, native_force_exchange, paid_enhancement,
                pet_expedition, pet_progression, pet_support, purifier_exchange,
                quick_slots, raid_reward_actions, random_missions, resurrection_counter,
                title_clears, title_counts, title_levels, trade_board_state,
                world_elixirs,
            )
            from els_server.protocol import (
                anvil_messages, ariel_attendance_messages, ariel_daily_special_messages, artifact_socket_messages,
                assembly_messages, avatar_set_messages, bag_expansion_messages, bank_view_messages,
                board_ranking_messages, cartridge_recipe679_messages, challenge_messages, character_lifecycle_messages,
                character_selection_messages, chip_circuit_transfer_messages, content_count_messages, cube_messages,
                el_shard_identification_messages, el_shard_messages, ep_conversion_messages, ep_shop_messages,
                equipment_circuit_messages, equipment_reforge_transfer_messages, equipment_restoration_messages, equipment_spell_exchange,
                exascale_color_messages, expiration_messages, feta_exchange_messages, feta_limit_messages,
                fish_exchange_messages, fishing_messages, fishing_vip_messages, growth_guide_messages,
                guidebook_messages, guild_agit_messages, guild_coin_messages, guild_membership_profile,
                housing_access_messages, housing_layout_messages, housing_messages, ice_messages,
                luciel_messages, mail_attachment_messages, mail_messages, mailbox_extras,
                market_conversion_messages, modern_ice_messages, modern_synthesis_messages, neblon_role_change_messages,
                option_conversion_existing_messages, paid_enhancement_messages, party_recruitment_messages, pet_expedition_messages,
                pet_progression_messages, pet_support_messages, player_mail_messages, purifier_exchange_messages,
                quick_start_messages, raid_economy_protocol, random_mission_messages, session_clock,
                spell_socket_messages, tenebros_conversion_messages, tenebros_identification_messages, town_travel_messages,
                trade_board_messages, wardrobe_messages, weapon_growth_messages, weekly_dungeon_counts,
                world_buff_messages,
            )
            # The first formal raid reward uses these definitions under the SQLite writer.
            # Prepare imports here without opening a player transaction.
            from els_server.domain import (
                artifact_identification, dungeon_clear, raid_mark_drops,
                title_condition_events, tradeboard_template_predicate,
            )
            from els_server.storage import (
                artifact_progression, artifact_receipt_state, local_clear_rules, wedding_quests,
            )
            # All finite wardrobe ticket pages fit in their definition cache.
            # Compile before listening so each login only emits pinned bytes.
            for page in range(wardrobe_messages._ticket_page_count):
                wardrobe_messages.ticket_information(page.to_bytes(4,'big')+b'\0')
            # Current achievement resources and the observed late AD import
            # are immutable. Prepare them before listening, without projecting
            # an actor or opening another player transaction.
            from els_server.domain import achievement_flow
            from els_server.domain.achievement_catalog import catalog as achievement_catalog,rewards as achievement_rewards
            from els_server.storage import achievement_history,achievement_profiles,erp_support_quest_scope
            achievement_catalog();achievement_rewards()
            # Guide qualification and equipped EXP reuse these immutable
            # catalogs. Prepare once before listeners, outside player writers.
            from els_server.storage.growth_guide_stats import catalog as guide_stats_catalog
            growth_guide.avatar_catalog();guide_stats_catalog()
            # These inputs are pinned to the loaded static release. A first
            # death/clear should not compile them while owning SQLite's writer.
            from els_server.domain import cooking_clear_materials,el_search_effects,formal_pve_economy,ordinary_misc_loot
            formal_pve_economy.policy()
            ordinary_misc_loot.catalog()
            el_search_effects.catalog()
            cooking_clear_materials.catalog()
        await self.call(prepare_modules)
        from threading import Barrier
        from els_server.storage.read_scope import committed_reads,snapshot_connection
        # Establish the registry's primary handle on its owning account worker
        # first. Other workers get their own read-only, autocommit handles.
        await self.call(self.registry.enabled,0)
        loop=asyncio.get_running_loop()
        def prepare_reads():
            with committed_reads(connections=self.read_connections):
                with snapshot_connection(self.config.state_file)as db:
                    db.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone()
                with snapshot_connection(self.config.accounts_file)as db:
                    db.execute('SELECT id,name,enabled FROM accounts ORDER BY id').fetchall()
                self.registry.enabled(0)
        for executor,count in ((self.executor,1),(self.economy.executor,self.economy.workers),
                (self.dungeon_workers.executor,self.dungeon_workers.workers),(self.dungeon_workers.pickup_executor,self.dungeon_workers.pickup_workers),(self.dungeon_workers.upkeep_executor,self.dungeon_workers.upkeep_workers),
                (self.dungeon_workers.death_executor,self.dungeon_workers.death_workers),
                (self.dungeon_workers.door_executor,self.dungeon_workers.door_workers),
                (self.dungeon_workers.town_upkeep_executor,self.dungeon_workers.town_upkeep_workers),
                (self.dungeon_workers.town_executor,self.dungeon_workers.town_workers)):
            ready=Barrier(count)
            def prepare(ready=ready):
                # Starting every worker now also prepares each worker's SQL
                # statements; no actor projection or read transaction survives.
                ready.wait()
                prepare_reads()
            pending=[]
            try:
                for _ in range(count):pending.append(loop.run_in_executor(executor,prepare))
                await asyncio.gather(*pending)
            finally:
                # A failed thread creation leaves fewer participants than
                # the barrier requires. Release and join the submitted work
                # before startup reports that failure or closes its pools.
                ready.abort()
                await asyncio.gather(*pending,return_exceptions=True)
        await loop.run_in_executor(self.executor,self.coin_writer.prepare)
        await loop.run_in_executor(self.executor,self.death_writer.prepare,prepare_reads)
        await loop.run_in_executor(self.executor,self.clock_writer.prepare)

    def activity_options(self,account):
        return {'activity2026_awards':self.activity2026_awards_factory(account)} if self.activity2026_awards_factory is not None else {}

    async def session(self,port_probe_port=1,identity=None):
        if identity is None:raise SessionOrderError('Authentication required')
        def create():
            key=identity['id']
            account=self.accounts.get(key)  # Hold one strong root across construction/handoff.
            if account is None:
                from els_server.storage.characters import Characters
                roster=Characters(self.config.state_file,key)
                first=roster.first_identity()
                if first is not None:
                    account=LocalAccount(LocalState(self.config.state_file,first['uid']),key,identity['name'])
                    account.enable_characters(characters=roster)
                else:
                    from els_server.domain.roster_account import RosterAccount
                    account=RosterAccount(self.config.state_file,key,identity['name'],characters=roster)
                    account.enable_characters()
                self.accounts[key]=account
            return FriendsSession(self,identity,account,port_probe_port=port_probe_port,**self.config.session_options(),**self.activity_options(self.accounts[key]))
        return await self.call(create)

    async def release(self,session):
        from els_server.domain.mount_flow import close as close_mount
        def release_steps():
            from els_server.cleanup import cleanup_all
            from els_server.domain.guild_agit_flow import disconnect as guild_disconnect
            from els_server.domain.tenebros_storage_flow import abandon as abandon_shadow
            timer=getattr(getattr(session,'activity2026_awards',None),'online',None)
            def auxiliary():
                self._aux_local_sessions.discard(session)
                session._aux_local_live=False
                market=getattr(self,'_black_market_sessions',None)
                key=(session.account.uid,session.shop_session_id)
                if market is not None and market.get(key)is session:market.pop(key)
            def local_flags():
                if type(session) is LocalSession and getattr(session,'_c1_local_application',None) is self:
                    session._c1_local_live=False
                    if getattr(self,'_c1_local_context',None) is getattr(session,'_c1_hp_context',None):
                        self._c1_local_context=None
                if type(session) is LocalSession and getattr(session,'_chip_reset_local_application',None) is self:
                    session._chip_reset_local_live=False
            cleanup_all(lambda:guild_disconnect(session), auxiliary,
                lambda:self.world.field_bosses.detach(session),
                lambda:abandon_shadow(session), lambda:close_mount(session), local_flags,
                lambda:timer.observe(session,stop=True) if timer is not None else None,
                lambda:session.release() if isinstance(session,FriendsSession) else None)
        def release():
            with self.dungeon_workers.scope(session):return release_steps()
        release._dungeon_session=session
        # One worker operation owns all teardown stages. A failed persistence
        # or timer operation must not strand the account's playing lease.
        cleanup=asyncio.create_task(self.call(release))
        try:
            # Cancellation of a socket task must not cancel cleanup that is
            # still waiting behind an earlier operation in the worker queue.
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            def report_failure(task):
                if not task.cancelled():
                    error=task.exception()
                    if error is not None:
                        task.get_loop().call_exception_handler(dict(
                            message='Session cleanup failed after cancellation',exception=error))
            cleanup.add_done_callback(report_failure)
            # The socket still owns this cleanup until its real worker retires.
            # Otherwise shutdown can close admission before release even starts.
            while not cleanup.done():
                try:await asyncio.shield(cleanup)
                except asyncio.CancelledError:continue
                except BaseException:break
            raise

    def close(self):
        # Running SQL is allowed to commit/rollback before releasing save ownership.
        self._black_market_alive=False
        for name in ('_black_market_task','_henir_board_task'):
            task=getattr(self,name,None)
            if task is not None:task.cancel()
        if not self._executor_closed:
            self._executor_closed=True
            from els_server.cleanup import cleanup_all
            def close_registry():
                close=getattr(self.registry,'close',None)
                if close is not None:self.executor.submit(close).result()
            # A failed final save must not leave the remaining non-daemon
            # writers alive. Retire every resource in the original order,
            # then preserve all failures through the existing cleanup helper.
            cleanup_all(self.business_queue.close,self.consumables.close,self.dungeon_workers.close,
                self.economy.close,close_registry,
                lambda:self.executor.shutdown(wait=True,cancel_futures=True),
                self.position_writer.close,self.coin_writer.close,
                self.death_writer.close,self.clock_writer.close,
                self.preparation.close,self.checkpoints.close,self.read_connections.close)
