"""Channel-facing conversation events; no Qt, providers, or execution handles."""
from dataclasses import dataclass
from typing import Callable


@dataclass
class ConversationEvents:
    on_started: Callable[[], None] | None = None
    on_delta: Callable[[str], None] | None = None
    on_message: Callable[[str], None] | None = None
    on_interaction: Callable[[dict], None] | None = None
    on_error: Callable[[str], None] | None = None
    on_finished: Callable[[str], None] | None = None
