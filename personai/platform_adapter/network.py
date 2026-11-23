"""Network capability: the only place tools open a connection (decision 0022).

The web tools decide which URLs are allowed (public hosts only, checked
after DNS resolution, at every redirect hop); this module carries the request
out and calls back for that check before each hop. It never follows a
redirect on its own, and it stops reading at the byte limit.
"""
from __future__ import annotations

from typing import Callable, Optional

from personai.common.http_tls import verified_ssl_context

USER_AGENT_DEFAULT = "Mozilla/5.0"


class FetchRefused(PermissionError):
    """A hop was refused by the caller's check."""


def resolve_addresses(host: str) -> list[str]:
    """Every address ``host`` resolves to; raises OSError when it does not."""
    import socket
    return [info[4][0] for info in socket.getaddrinfo(host, None)]


def system_proxy() -> Optional[str]:
    """The system or environment HTTPS proxy (Windows' proxy setting,
    HTTPS_PROXY ...), the same one httpx reads; None to connect directly."""
    import urllib.request

    proxies = urllib.request.getproxies()
    proxy = proxies.get("https") or proxies.get("http") or ""
    if not proxy:
        return None
    if "://" not in proxy:
        proxy = "http://" + proxy
    return proxy


def fetch(url: str, *, check: Callable[[str], tuple[bool, str]], timeout: float, max_bytes: int,
          max_redirects: int, user_agent: str = USER_AGENT_DEFAULT) -> tuple[str, str, str, bool]:
    """GET ``url``, following redirects by hand: every hop goes through
    ``check`` first and a refused hop raises FetchRefused. The body is read
    as a stream and cut at ``max_bytes``. Returns (final URL, content type,
    text, truncated)."""
    import httpx

    current = url
    with httpx.Client(
        follow_redirects=False,
        verify=verified_ssl_context(),
        timeout=timeout,
        headers={"User-Agent": user_agent, "Accept": "text/html,text/plain,*/*"},
    ) as client:
        for hop in range(max_redirects + 1):
            ok, why = check(current)
            if not ok:
                raise FetchRefused(f"第 {hop + 1} 跳被拒绝：{why}")

            with client.stream("GET", current) as resp:
                if resp.is_redirect:
                    location = resp.headers.get("location") or ""
                    if not location:
                        raise RuntimeError(f"{resp.status_code} 重定向但没有 Location 头")
                    current = str(httpx.URL(current).join(location))
                    continue

                if resp.status_code >= 400:
                    raise RuntimeError(f"HTTP {resp.status_code}")

                content_type = (resp.headers.get("content-type") or "").split(";")[0].strip()
                limit = max(1, int(max_bytes))
                chunks: list[bytes] = []
                got = 0
                truncated = False
                for chunk in resp.iter_bytes():
                    if not chunk:
                        continue
                    if got >= limit:
                        truncated = True  # the limit is full and data is still coming
                        break
                    take = min(len(chunk), limit - got)
                    chunks.append(chunk[:take])
                    got += take
                    if take < len(chunk):
                        truncated = True
                        break
                body = b"".join(chunks)
                encoding = resp.encoding or "utf-8"
                try:
                    text = body.decode(encoding, errors="replace")
                except (LookupError, UnicodeDecodeError):
                    text = body.decode("utf-8", errors="replace")
                return current, content_type, text, truncated

    raise RuntimeError(f"重定向超过 {max_redirects} 跳")


class DownloadTooLarge(ValueError):
    """The body passed ``max_bytes`` (or the declared length did)."""


class DownloadFailed(ValueError):
    """A non-200 answer, a redirect without a location, or too many hops."""


def download(url: str, *, check: Callable[[str], Optional[str]], max_bytes: int, max_redirects: int,
             timeout: float = 20.0, connect_timeout: Optional[float] = None,
             on_chunk: Callable[[int], None] = lambda size: None) -> bytes:
    """GET ``url`` as bytes, following redirects by hand. Before each hop
    ``check(url)`` runs: it may raise to refuse the hop, or return the URL to
    request instead (an upgrade to https, say); None keeps it. ``on_chunk``
    runs for every chunk read (deadlines, shared budgets) and may raise to
    stop. Raises DownloadTooLarge past ``max_bytes`` and DownloadFailed
    otherwise; network errors propagate as they are."""
    import httpx
    from urllib.parse import urljoin

    limits = httpx.Timeout(timeout, connect=connect_timeout) if connect_timeout is not None else timeout
    with httpx.Client(timeout=limits, follow_redirects=False, verify=verified_ssl_context()) as client:
        for _ in range(max_redirects + 1):
            url = check(url) or url
            with client.stream("GET", url) as response:
                if response.is_redirect:
                    location = response.headers.get("location", "")
                    if not location:
                        raise DownloadFailed("redirect without a location")
                    url = urljoin(url, location)
                    continue
                if response.status_code != 200:
                    raise DownloadFailed(f"HTTP {response.status_code}")
                length = response.headers.get("content-length", "")
                if length.isdigit() and int(length) > max_bytes:
                    raise DownloadTooLarge(f"declared {length} bytes")
                data = bytearray()
                for chunk in response.iter_bytes(chunk_size=65536):
                    on_chunk(len(chunk))
                    data.extend(chunk)
                    if len(data) > max_bytes:
                        raise DownloadTooLarge(f"more than {max_bytes} bytes")
                return bytes(data)
    raise DownloadFailed("too many redirects")


def client_available() -> bool:
    try:
        import httpx  # noqa: F401
    except ImportError:
        return False
    return True


def is_http_error(exc: BaseException) -> bool:
    """True for any HTTP client error (transport, status, protocol)."""
    try:
        import httpx
    except ImportError:
        return False
    return isinstance(exc, httpx.HTTPError)


def is_transport_error(exc: BaseException) -> bool:
    """True for a network transport failure (connection, timeout, protocol)."""
    try:
        import httpx
    except ImportError:
        return False
    return isinstance(exc, httpx.TransportError)
