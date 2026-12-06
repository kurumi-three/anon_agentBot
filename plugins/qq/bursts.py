"""Short incoming QQ conversations waiting for the speaker to finish."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .channel import PrivateMessage


@dataclass
class MessageBurst:
    started: float
    ready_at: float
    messages: list[PrivateMessage] = field(default_factory=list)

    def accepts(self, message: PrivateMessage, now: float) -> bool:
        if now >= self.ready_at:
            return False
        # A quoted private message has its own reply target (e.g. an owner share).
        if not message.is_group and (message.reply_id or self.messages[0].reply_id):
            return False
        return (sum(len(m.text) for m in self.messages) + len(message.text) <= 8000
                and sum(len(m.image_urls) + len(m.sticker_urls) for m in self.messages)
                + len(message.image_urls) + len(message.sticker_urls) <= 4)

    def append(self, message: PrivateMessage, now: float, quiet: float, maximum: float) -> None:
        self.messages.append(message)
        self.ready_at = min(now + quiet, self.started + maximum)
