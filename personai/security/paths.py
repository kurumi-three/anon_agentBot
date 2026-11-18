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
    'model-providers.json', 'provider-secrets.json', 'balance-secrets.json', 'agent-api-token', 'secrets.json',
    '.netrc', '_netrc', '.git-credentials', '.npmrc', '.pypirc',
    'id_rsa', 'id_dsa', 'id_ecdsa', 'id_ed25519', 'identity',
    'cookies', 'cookies.sqlite', 'login data', 'logins.json', 'key3.db', 'key4.db',
    'credentials', 'credentials.json', 'accessTokens.json'.casefold(),
})
SENSITIVE_SUFFIXES = ('.pem', '.key', '.pfx', '.p12', '.jks', '.keystore', '.kdbx', '.ovpn', '.mobileconfig')
EXCLUDED_DIRECTORIES = frozenset({'.git', 'venv', '.venv', 'node_modules', '__pycache__'})
SYSTEM_DIRECTORIES = frozenset({'windows', 'program files', 'program files (x86)',
    'programdata', 'system volume information', '$recycle.bin'})


def sensitive_path(path) -> bool:
    parts = [p.casefold().rstrip(' .') for p in PurePosixPath(str(path).replace('\\', '/')).parts]
    for index, part in enumerate(parts):
        if (part in SENSITIVE_DIRECTORIES or part in SENSITIVE_NAMES or part.startswith('.env')
                or part.endswith(SENSITIVE_SUFFIXES)):
            return True
        if part == '.config' and index + 1 < len(parts) and parts[index + 1] == 'gcloud':
            return True
    return False


def inside_app_data(path) -> bool:
    """True for PersonAI's own data directory (chats, memory, keys) and what is
    in it. The source tree keeps it in ``.personai``, which the names above
    catch; the packaged app uses ``%LOCALAPPDATA%\\PersonAI``, which they do
    not. Decision 0022: reads outside the session's workspace are allowed, so
    the resolver refuses the data directory there by its real location."""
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
