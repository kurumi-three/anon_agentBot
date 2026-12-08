"""Lightweight GitHub Releases version check for the Admin console.

No binary self-update is performed: this module only compares the installed
package version against the public GitHub Releases latest tag and opens the
validated release page in the user's browser on explicit click.
"""
from __future__ import annotations

import importlib.metadata
import re
import threading
import time
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from personai.config import get_app_root, load_app_config

DEFAULT_GITHUB_REPO = 'kurumi-three/anon_agentBot'
_CACHE_TTL_SECONDS = 1800.0
_ERROR_CACHE_TTL_SECONDS = 60.0
_MAX_NOTES_CHARS = 360

_SEMVER_RE = re.compile(
    r'^[vV]?(?P<major>\d+)\.(?P<minor>\d+)(?:\.(?P<patch>\d+))?(?:[-.]?(?P<pre>[0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$'
)
_PYPROJECT_VERSION_RE = re.compile(r'^\s*version\s*=\s*["\']([^"\']+)["\']', re.MULTILINE)

_lock = threading.RLock()
_cached_result: dict[str, Any] | None = None
_cached_at: float = 0.0
_cached_is_error: bool = False


def reset_cache() -> None:
    """Clear the in-process update check cache (primarily for tests)."""
    global _cached_result, _cached_at, _cached_is_error
    with _lock:
        _cached_result = None
        _cached_at = 0.0
        _cached_is_error = False


def current_version() -> str:
    """Read the running PersonAI version from package metadata or pyproject.toml."""
    try:
        pyproject = get_app_root() / 'pyproject.toml'
        if pyproject.is_file():
            match = _PYPROJECT_VERSION_RE.search(pyproject.read_text(encoding='utf-8'))
            if match and match.group(1).strip():
                return match.group(1).strip()
    except OSError:
        pass
    try:
        return importlib.metadata.version('personai-assistant')
    except importlib.metadata.PackageNotFoundError:
        return '0.0.0'


def parse_version(raw: str) -> tuple[tuple[int, int, int], int, tuple[tuple[int, int | str], ...]] | None:
    """Parse a SemVer-like tag into a comparable tuple where stable > prerelease."""
    text = str(raw or '').strip()
    match = _SEMVER_RE.match(text)
    if not match:
        return None
    core = (
        int(match.group('major')),
        int(match.group('minor')),
        int(match.group('patch') or 0),
    )
    pre_raw = match.group('pre')
    if not pre_raw:
        return (core, 1, ())
    tokens: list[tuple[int, int | str]] = []
    for part in re.split(r'[.-]+', pre_raw):
        if not part:
            continue
        if part.isdigit():
            tokens.append((0, int(part)))
        else:
            tokens.append((1, part.lower()))
    return (core, 0, tuple(tokens))


def is_newer_version(current: str, candidate: str) -> bool:
    """Return True iff *candidate* is strictly newer than *current*."""
    cur = parse_version(current)
    cand = parse_version(candidate)
    if cur is None or cand is None:
        return False
    return cand > cur


def releases_page_url(repo: str = DEFAULT_GITHUB_REPO) -> str:
    return f'https://github.com/{repo}/releases'


def validate_release_url(url: str, *, repo: str = DEFAULT_GITHUB_REPO) -> str:
    """Ensure *url* strictly targets the official GitHub repository's releases page."""
    raw = str(url or '').strip()
    parsed = urlsplit(raw)
    if parsed.scheme != 'https' or (parsed.hostname or '').lower() != 'github.com':
        raise ValueError('仅允许打开官方 GitHub Release 页面。')
    if parsed.username or parsed.password or parsed.port is not None:
        raise ValueError('下载地址包含无效凭据或端口。')
    path = parsed.path or ''
    segments = [seg for seg in path.split('/') if seg]
    if any(seg in {'.', '..'} for seg in segments):
        raise ValueError('下载地址路径无效。')
    expected_prefix = f'/{repo.lower()}/releases'
    norm_path = '/' + '/'.join(segments)
    if norm_path.lower() != expected_prefix and not norm_path.lower().startswith(expected_prefix + '/'):
        raise ValueError('仅允许打开本项目的 GitHub Release 页面。')
    return f'https://github.com{norm_path}'


def auto_check_enabled() -> bool:
    cfg = load_app_config()
    section = cfg.get('updates') if isinstance(cfg, dict) else None
    if isinstance(section, dict) and 'checkEnabled' in section:
        return bool(section.get('checkEnabled'))
    return True


def _format_notes_preview(raw_body: str) -> str:
    lines = [line.strip() for line in str(raw_body or '').splitlines() if line.strip()]
    if not lines:
        return ''
    text = '\n'.join(lines)
    if len(text) > _MAX_NOTES_CHARS:
        return text[: _MAX_NOTES_CHARS - 1].rstrip() + '…'
    return text


def _base_payload(
    *,
    status: str,
    message: str = '',
    latest_version: str = '',
    has_update: bool = False,
    release_url: str = '',
    release_name: str = '',
    published_at: str = '',
    notes_preview: str = '',
    checked_at: str = '',
) -> dict[str, Any]:
    repo = DEFAULT_GITHUB_REPO
    fallback_url = releases_page_url(repo)
    safe_url = fallback_url
    if release_url:
        try:
            safe_url = validate_release_url(release_url, repo=repo)
        except ValueError:
            safe_url = fallback_url
    return {
        'currentVersion': current_version(),
        'latestVersion': latest_version,
        'hasUpdate': bool(has_update),
        'status': status,
        'message': message,
        'releaseUrl': safe_url,
        'releasesPageUrl': fallback_url,
        'releaseName': release_name,
        'publishedAt': published_at,
        'notesPreview': notes_preview,
        'checkedAt': checked_at,
        'autoCheckEnabled': auto_check_enabled(),
        'repo': repo,
    }


def status_snapshot() -> dict[str, Any]:
    """Return current version and any cached check result without network I/O."""
    with _lock:
        if _cached_result is not None:
            return {
                **_cached_result,
                'currentVersion': current_version(),
                'autoCheckEnabled': auto_check_enabled(),
            }
    return _base_payload(status='idle', message='尚未检查更新。')


def _fetch_latest_release(repo: str, version_str: str, timeout: float) -> httpx.Response:
    url = f'https://api.github.com/repos/{repo}/releases/latest'
    headers = {
        'Accept': 'application/vnd.github+json',
        'User-Agent': f'PersonAI-Assistant/{version_str}',
        'X-GitHub-Api-Version': '2022-11-28',
    }
    return httpx.get(url, headers=headers, timeout=timeout, follow_redirects=False)


def check_latest_release(*, force: bool = False, timeout: float = 6.0) -> dict[str, Any]:
    """Compare local version against GitHub Releases latest tag (fail-safe, cached)."""
    global _cached_result, _cached_at, _cached_is_error

    enabled = auto_check_enabled()
    if not force and not enabled:
        return _base_payload(status='disabled', message='已关闭自动检查更新，可随时手动点击「检查更新」。')

    now = time.monotonic()
    with _lock:
        ttl = _ERROR_CACHE_TTL_SECONDS if _cached_is_error else _CACHE_TTL_SECONDS
        if not force and _cached_result is not None and (now - _cached_at) < ttl:
            return {
                **_cached_result,
                'currentVersion': current_version(),
                'autoCheckEnabled': enabled,
            }

    cur = current_version()
    repo = DEFAULT_GITHUB_REPO
    checked_at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    is_error = False

    try:
        response = _fetch_latest_release(repo, cur, timeout)
    except httpx.TimeoutException:
        is_error = True
        result = _base_payload(
            status='error',
            message='连接 GitHub 超时，请检查网络后重试。',
            checked_at=checked_at,
        )
    except httpx.HTTPError:
        is_error = True
        result = _base_payload(
            status='error',
            message='暂时无法连接 GitHub，请稍后重试。',
            checked_at=checked_at,
        )
    except Exception:  # noqa: BLE001
        is_error = True
        result = _base_payload(
            status='error',
            message='检查更新失败，请稍后重试。',
            checked_at=checked_at,
        )
    else:
        if response.status_code == 404:
            result = _base_payload(
                status='no_release',
                message='仓库暂未发布正式 Release。',
                checked_at=checked_at,
            )
        elif response.status_code in {403, 429}:
            is_error = True
            result = _base_payload(
                status='error',
                message='GitHub API 访问频次受限，请稍后再试。',
                checked_at=checked_at,
            )
        elif response.status_code != 200:
            is_error = True
            result = _base_payload(
                status='error',
                message=f'GitHub 返回异常状态（HTTP {response.status_code}）。',
                checked_at=checked_at,
            )
        else:
            try:
                data = response.json()
            except ValueError:
                data = None
            if not isinstance(data, dict):
                is_error = True
                result = _base_payload(
                    status='error',
                    message='无法解析 GitHub 版本响应。',
                    checked_at=checked_at,
                )
            else:
                tag = str(data.get('tag_name') or '').strip()
                latest = tag.lstrip('vV') if tag else ''
                release_name = str(data.get('name') or tag or '').strip()[:120]
                published_at = str(data.get('published_at') or '').strip()[:40]
                notes_preview = _format_notes_preview(str(data.get('body') or ''))
                html_url = str(data.get('html_url') or '').strip()
                if not latest or parse_version(latest) is None:
                    is_error = True
                    result = _base_payload(
                        status='error',
                        message='最新 Release 标签格式无法识别，请直接前往发布页查看。',
                        release_url=html_url,
                        checked_at=checked_at,
                    )
                elif is_newer_version(cur, latest):
                    result = _base_payload(
                        status='update_available',
                        message=f'发现新版本 v{latest}（当前 v{cur}）。',
                        latest_version=latest,
                        has_update=True,
                        release_url=html_url,
                        release_name=release_name,
                        published_at=published_at,
                        notes_preview=notes_preview,
                        checked_at=checked_at,
                    )
                else:
                    result = _base_payload(
                        status='up_to_date',
                        message=f'当前已是最新版本（v{cur}）。',
                        latest_version=latest,
                        has_update=False,
                        release_url=html_url,
                        release_name=release_name,
                        published_at=published_at,
                        notes_preview=notes_preview,
                        checked_at=checked_at,
                    )

    with _lock:
        _cached_result = dict(result)
        _cached_at = time.monotonic()
        _cached_is_error = is_error
    return result


def open_release_page(url: str | None = None) -> dict[str, Any]:
    """Open the validated GitHub Release page in the host's default browser."""
    target = validate_release_url(url or releases_page_url())
    opened = bool(webbrowser.open(target, new=2))
    if not opened:
        raise ValueError('未能唤起本机浏览器，请手动访问发布页。')
    return {'opened': True, 'url': target}
