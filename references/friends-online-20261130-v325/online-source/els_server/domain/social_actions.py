"""Relay the original DX11 social-scene action snapshot to its native readers."""
import struct

from els_server.domain.session_auxiliary import auxiliary_envelope
from els_server.domain.social_lobby import room_ready
from els_server.protocol.protocol_codec import Event


REPORT = 0x7d0
NOTICE = {'town_ready': 0x7d1, 'guild_agit_ready': 0x7d2, 'housing_ready': 0x7d2}
# The original remote actor uses 896300 followed by the B62665 exclusion
# mask. Its separate zero arm retires an existing remote animation.
PLAYABLE = frozenset((1, 2, 25, 26, 54, 55, 57, 58))


def report(session, event):
    return (event.kind == REPORT and session.phase in NOTICE
            and session.client_build == 'dx11_260923' and session.role == 'game'
            and auxiliary_envelope(event))


def notice(phase, rows):
    body = struct.pack('>I', len(rows))
    body += b''.join(struct.pack('>Q', uid)+payload for uid, payload in sorted(rows))
    return Event(0x201, kind=NOTICE[phase], payload=body)


class SocialActions:
    def __init__(self, world):
        self.world = world

    def scene(self, session):
        if session.phase == 'housing_ready' and room_ready(session):
            from els_server.domain.housing_social import context
            owner, _ = context(session)
            return session.phase, owner
        if session.phase in ('town_ready', 'guild_agit_ready'):
            seats = self.world.two_seats.scene(session)
            if seats is not None:
                return session.phase, seats[1]
        return None

    @staticmethod
    def unchanged(previous, payload):
        motion = payload[0]
        if motion and motion not in PLAYABLE:
            return True
        if motion == 0:
            return previous is None or previous[0] == 0
        return payload == previous

    def skip(self, session, payload):
        saved = getattr(session, 'native_social_action', None)
        previous = saved[1] if saved is not None and saved[0][0] == session.phase else None
        return self.unchanged(previous, payload)

    def observe(self, session, payload):
        scene = self.scene(session)
        if scene is None:
            return
        saved = getattr(session, 'native_social_action', None)
        previous = saved[1] if saved is not None and saved[0] == scene else None
        if self.unchanged(previous, payload):
            return
        session.native_social_action = scene, payload
        phase, key = scene
        if phase == 'town_ready':
            peers = self.world.room(session)
        elif phase == 'guild_agit_ready':
            peers = session.application.playing.values()
        else:
            from els_server.domain.housing_social import occupants
            peers = occupants(session, key, ready=True)
        event = notice(phase, [(session.account.uid, payload)])
        for peer in tuple(peers):
            if peer is not session and self.scene(peer) == scene:
                self.world.send(peer, event)

    def snapshot(self, session, peers):
        scene = self.scene(session)
        if scene is None:
            return []
        visible = []
        for peer in peers:
            saved = getattr(peer, 'native_social_action', None)
            if saved is not None and saved[0] == scene and saved[1][0] and self.scene(peer) == scene:
                visible.append((peer.account.uid, saved[1]))
        return [notice(scene[0], visible)] if visible else []

    def synchronize(self, session):
        previous = getattr(session, 'native_social_action', None)
        if previous is not None and previous[0] != self.scene(session):
            session.native_social_action = None
