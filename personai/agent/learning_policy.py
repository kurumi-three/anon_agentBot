"""Owner learning eligibility, independent of transports and worker lifecycle."""
from personai.prompts.assistant_identity import ASSISTANT_TARGET_ID


def owner_eligible(session, profile, *, owner_namespace: str) -> bool:
    if (not session or session.get('kind') != 'chat' or session.get('parent_session_id')
            or session.get('agent_target_id') != ASSISTANT_TARGET_ID or not isinstance(profile, dict)):
        return False
    workspace = str(session.get('workspace_id') or '')
    if workspace.startswith('qq:group:') or profile.get('groupId') or profile.get('senderId'):
        return False
    if profile.get('channel') in {'desktop', 'pet'}:
        return not workspace.startswith('qq:')
    return bool(profile.get('channel') == 'qq' and owner_namespace and workspace == owner_namespace)
