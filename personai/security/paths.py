"""Shared sensitive-path classification; dependency exclusions are separate.

Names are a conservative defence, not a secret-content detector. Arbitrarily
renamed credentials still require workspace limits and deliberate sharing.
"""
from pathlib import Path, PurePosixPath

SENSITIVE_DIRECTORIES = frozenset({
    '.ssh', '.aws', '.azure', '.gnupg', '.kube', '.docker', '.personai',
    '.config/gcloud',  # matched as adjacent components below
})
SENSITIVE_NAMES = frozenset({
    'model-providers.json', 'remote-pet-secrets.json', 'provider-secrets.json', 'balance-secrets.json', 'agent-api-token', 'secrets.json',
    '.netrc', '_netrc', '.git-credentials', '.npmrc', '.pypirc',
    'id_rsa', 'id_dsa', 'id_ecdsa', 'id_ed25519', 'identity',
    'cookies', 'cookies.sqlite', 'login data', 'logins.json', 'key3.db', 'key4.db',
    'credentials', 'credentials.json', 'accessTokens.json'.casefold(),
})
SENSITIVE_SUFFIXES = ('.pem', '.key', '.pfx', '.p12', '.jks', '.keystore', '.kdbx', '.ovpn', '.mobileconfig')
EXCLUDED_DIRECTORIES = frozenset({'.git', 'venv', '.venv', 'node_modules', '__pycache__'})
SYSTEM_DIRECTORIES = frozenset({'windows', 'program files', 'program files (x86)',
    'programdata', 'system volume information', '$recycle.bin'})


def _has_non_app_sensitive_token(parts: list[str]) -> bool:
    for index, part in enumerate(parts):
        if part == '.personai':
            continue
        if (part in SENSITIVE_DIRECTORIES or part in SENSITIVE_NAMES or part.startswith('.env')
                or part.endswith(SENSITIVE_SUFFIXES)):
            return True
        if part == '.config' and index + 1 < len(parts) and parts[index + 1] == 'gcloud':
            return True
    return False


def inside_skills_dir(path) -> bool:
    """True for absolute regular paths inside ``<personai_dir>/skills`` (excluding credential files).

    Requires an absolute path so relative paths (e.g., ZIP archive entries or
    workspace-relative inputs before joining) never depend on ``os.getcwd()``.
    ``skill_loader`` registers ``SKILL.md`` paths in ``<personai_dir>/skills/<id>/``
    for the model to read on demand via ``read_file``, while the rest of
    ``<personai_dir>`` (keys, sessions, memory) remains strictly off-limits.
    """
    raw = str(path)
    if not Path(raw).is_absolute():
        return False
    parts = [p.casefold().rstrip(' .') for p in PurePosixPath(raw.replace('\\', '/')).parts]
    if _has_non_app_sensitive_token(parts):
        return False
    try:
        from personai.config import get_personai_dir
        skills_root = get_personai_dir() / 'skills'
    except Exception:  # noqa: BLE001
        return False
    import os
    try:
        target = os.path.normcase(os.path.realpath(str(path)))
        root = os.path.normcase(os.path.realpath(str(skills_root)))
    except (OSError, ValueError):
        return False
    resolved_parts = [p.casefold().rstrip(' .') for p in PurePosixPath(target.replace('\\', '/')).parts]
    if _has_non_app_sensitive_token(resolved_parts):
        return False
    prefix = root.rstrip('\\/') + os.sep
    return target == root or target.startswith(prefix)


def sensitive_path(path) -> bool:
    parts = [p.casefold().rstrip(' .') for p in PurePosixPath(str(path).replace('\\', '/')).parts]
    if _has_non_app_sensitive_token(parts):
        return True
    if '.personai' in parts:
        return not inside_skills_dir(path)
    return False


def inside_app_data(path) -> bool:
    """True for PersonAI's own data directory (chats, memory, keys) and what is
    in it, except ``<personai_dir>/skills`` which is readable by ``read_file``."""
    if inside_skills_dir(path):
        return False
    try:
        from personai.config import get_personai_dir
        data = get_personai_dir()
    except Exception:  # noqa: BLE001 - unknown location: the name checks above still apply
        return False
    import os
    try:
        target = os.path.normcase(os.path.realpath(str(path)))
        root = os.path.normcase(os.path.realpath(str(data)))
    except (OSError, ValueError):
        return False
    return target == root or target.startswith(root.rstrip('\\/') + os.sep)


def excluded_path(path) -> bool:
    return bool({p.casefold() for p in PurePosixPath(str(path).replace('\\', '/')).parts} & EXCLUDED_DIRECTORIES)


def unsafe_local_path(path) -> bool:
    text = str(path)
    # UNC, device paths, ADS, control characters and Windows filename aliases.
    if text.startswith(('\\\\', '//')) or any(ord(c) < 32 for c in text):
        return True
    relative = text[len(Path(text).anchor):]
    parts = PurePosixPath(relative.replace('\\', '/')).parts
    return any(':' in p or p.endswith((' ', '.')) and p not in ('.', '..') for p in parts)
