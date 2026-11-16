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
