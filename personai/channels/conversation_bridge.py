"""Public channel boundary into Harness. Each adapter owns one bridge.

Callbacks run on the publishing thread. Qt adapters must marshal them through
signals. Channel/peer authentication stays at ingress; a channel name alone
is not an authorization credential. Harness owns the typed RouteRequest and
RouteManager policy; adapters bind their channel once and post user content.
"""
from __future__ import annotations

from personai.channels.conversation_contracts import ConversationEvents

__all__ = ['ConversationBridge', 'ConversationEvents']


class ConversationBridge:
    def __init__(self, *, harness, channel='desktop', workspace_id=''):
        # The adapter's composition root supplies the Harness. Building one here
        # made this channel boundary import the whole agent package.
        self._channel = harness.open_conversation(channel=channel, workspace_id=workspace_id)

    @property
    def session_id(self):
        return self._channel.session_id

    def attach(self, session_id):
        """Resume an existing, completed conversation belonging to this channel."""
        self._channel.attach(session_id)

    def reset(self):
        self._channel.reset()

    def run(self, content, **options):
        """Blocking desktop delivery adapter, called from a UI worker thread."""
        return self._channel.run(content, **options)

    def submit(self, content, *, session_id='', events=None, **options):
        """Post a user message. Assistant replies arrive through events."""
        return self._channel.submit(content, session_id=session_id, events=events, **options)

    def history(self, *, limit=100):
        return self._channel.history(limit=limit)

    def history_messages(self, session_id, *, limit=500):
        return self._channel.history_messages(session_id, limit=limit)

    def get_session(self, session_id):
        return self._channel.get_session(session_id)

    def is_busy(self, session_id):
        return self._channel.is_busy(session_id)

    def cancel(self, session_id):
        return self._channel.cancel(session_id)

    def pending(self, session_id):
        return self._channel.pending(session_id)

    def respond_interaction(self, session_id, interaction_id, decision, **options):
        return self._channel.respond_interaction(session_id, interaction_id, decision, **options)

    def latest_reply(self, session_id):
        return self._channel.latest_reply(session_id)

    def model_info(self):
        return self._channel.model_info()

    def confirmation_question(self, interaction):
        return self._channel.confirmation_question(interaction)

    def confirmation_reply(self, text, interaction=None, *, voice=True):
        return self._channel.confirmation_reply(text, interaction, voice=voice)

    def confirmation_requires_passphrase(self, interaction):
        return self._channel.confirmation_requires_passphrase(interaction)

    def confirmation_reprompt(self, interaction=None):
        return self._channel.confirmation_reprompt(interaction)
