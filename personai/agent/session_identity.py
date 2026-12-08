"""Canonical runtime identity; legacy storage namespace is never a file root.

The persisted workspace_id column remains compatible with existing routes.
Interpret it once here; services consume explicit project/channel/scope fields.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class SessionIdentity:
    session_id: str
    channel: str
    project_id: str
    memory_scope: str
    fact_scope: str
    route_namespace: str
    workspace_root: str = ''
    group_id: str = ''
    sender_id: str = ''

    @property
    def restricted(self):
        return self.channel == 'qq' and bool(self.group_id or self.sender_id)

    @classmethod
    def from_session(cls, session, profile=None, *, workspace_root=''):
        profile = profile or {}
        sid = str(session.get('id') or '')
        namespace = str(session.get('workspace_id') or '')
        channel = str(profile.get('channel') or 'task')
        if channel == 'pet':
            channel = 'desktop'
        if namespace.startswith('qq:'):
            channel = 'qq'
        group = namespace.split(':')[-1] if namespace.startswith('qq:group:') else str(profile.get('groupId') or '')
        sender = str(profile.get('senderId') or '')
        if channel == 'qq':
            scope = (namespace if group and namespace.startswith('qq:group:') else
                     'session:' + sid if group else
                     'qq-friend:' + sender if sender else
                     namespace if namespace.startswith('qq:') else 'session:' + sid)
            project = ''
            # Preserve existing owner QQ fact buckets without treating QQ IDs as projects.
            facts = namespace if namespace.startswith('qq:') else 'session:' + sid
        else:
            project = namespace
            scope = namespace if channel == 'desktop' else namespace or 'session:' + sid
            facts = project or '_global'
        return cls(sid, channel, project, scope, facts, namespace, str(workspace_root), group, sender)
