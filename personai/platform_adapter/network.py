"""Network capability: the only place tools open a connection (decision 0022).

The web tools decide which URLs are allowed (public hosts only, checked
after DNS resolution, at every redirect hop); this module carries the request
out and calls back for that check before each hop. It never follows a
redirect on its own, and it stops reading at the byte limit.
"""
from __future__ import annotations

from multiprocessing.connection import Connection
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
        timeout=httpx.Timeout(timeout, connect=min(timeout, 5.0)),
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


class SearchCancelled(Exception):
    """The owning tool call was cancelled."""


class SearchBackendError(Exception):
    """A bounded diagnostic from the search worker."""


_BOCHA_SEARCH_URL = "https://api.bochaai.com/v1/web-search"
_TAVILY_SEARCH_URL = "https://api.tavily.com/search"
_BING_RSS_URL = "https://www.bing.com/search"
_SO360_SEARCH_URL = "https://www.so.com/s"
_SEARCH_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_DDGS_DIRECT_COOLDOWN_SECONDS = 600.0
_ddgs_direct_failed_at = 0.0


def configured_search_api(preferred: str = "") -> Optional[tuple[str, str]]:
    """Return ``(provider, api_key)`` when a dedicated search API key is set.

    Priority when ``preferred`` is empty: Bocha (mainland China direct) > Tavily.
    """
    import os

    pref = (preferred or "").strip().lower()
    checks = (
        ("bocha", ("PERSONAI_BOCHA_API_KEY", "BOCHA_API_KEY")),
        ("tavily", ("PERSONAI_TAVILY_API_KEY", "TAVILY_API_KEY")),
    )
    for provider, names in checks:
        if pref and pref != provider:
            continue
        for env_name in names:
            value = (os.environ.get(env_name) or "").strip()
            if value:
                return provider, value
    return None


def _normalize_search_rows(rows: list[dict], max_results: int) -> list[dict]:
    limit = max(1, int(max_results))
    normalized: list[dict] = []
    seen_hrefs: set[str] = set()
    for row in rows:
        if len(normalized) >= limit:
            break
        if not isinstance(row, dict):
            continue
        href = str(row.get("href") or row.get("url") or "").strip()[:4096]
        if not href or not href.startswith(("http://", "https://")) or href in seen_hrefs:
            continue
        seen_hrefs.add(href)
        title = str(row.get("title") or row.get("name") or "").strip()[:500]
        body = str(
            row.get("body") or row.get("summary") or row.get("snippet") or row.get("content") or ""
        ).strip()[:300]
        normalized.append({"href": href, "title": title, "body": body})
    return normalized


def _strip_html_text(raw: str) -> str:
    import html as html_mod
    import re

    text = re.sub(r"<[^>]+>", " ", html_mod.unescape(raw or ""))
    return re.sub(r"\s+", " ", text).strip()


def _decode_bing_redirect(url: str) -> str:
    import base64
    from urllib.parse import parse_qs, urlparse

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if (host == "bing.com" or host.endswith(".bing.com")) and parsed.path.startswith("/ck/a"):
        encoded = (parse_qs(parsed.query).get("u") or [""])[0]
        if encoded.startswith("a1"):
            payload = encoded[2:]
            payload += "=" * (-len(payload) % 4)
            try:
                decoded = base64.urlsafe_b64decode(payload).decode("utf-8", errors="ignore").strip()
            except Exception:
                return url
            if decoded.startswith(("http://", "https://")):
                return decoded
    return url


def _parse_bing_rss(xml_text: str, max_results: int) -> list[dict]:
    import xml.etree.ElementTree as ET

    text = (xml_text or "").strip()
    if not text or "<item" not in text:
        return []
    upper = text[:4096].upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        return []
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return []
    rows: list[dict] = []
    for item in root.findall(".//item"):
        href = _decode_bing_redirect((item.findtext("link") or "").strip())
        title = _strip_html_text(item.findtext("title") or "")
        body = _strip_html_text(item.findtext("description") or "")
        if href:
            rows.append({"href": href, "title": title, "body": body})
    return _normalize_search_rows(rows, max_results)


def _parse_so360_html(page_html: str, max_results: int) -> list[dict]:
    import html as html_mod
    import re
    from urllib.parse import urlparse

    if not page_html:
        return []
    rows: list[dict] = []
    blocks = re.findall(r'<li[^>]*class="[^"]*res-list[^"]*"[^>]*>(.*?)</li>', page_html, re.S)
    for block in blocks:
        h3 = re.search(r'<h3[^>]*class="[^"]*res-title[^"]*"[^>]*>(.*?)</h3>', block, re.S)
        if not h3:
            continue
        h3_html = h3.group(1)
        anchor = re.search(r"<a[^>]*>(.*?)</a>", h3_html, re.S)
        if not anchor:
            continue
        title = _strip_html_text(anchor.group(1))
        mdurl = re.search(r'data-mdurl="([^"]+)"', h3_html) or re.search(r'data-mdurl="([^"]+)"', block)
        href = html_mod.unescape(mdurl.group(1)).strip() if mdurl else ""
        if not href.startswith(("http://", "https://")):
            raw_href = re.search(r'href="([^"]+)"', h3_html)
            candidate = html_mod.unescape(raw_href.group(1)).strip() if raw_href else ""
            host = (urlparse(candidate).hostname or "").lower()
            if candidate.startswith(("http://", "https://")) and host not in ("so.com", "www.so.com"):
                href = candidate
        if not href.startswith(("http://", "https://")):
            continue
        body_html = re.sub(r"<h3[^>]*>.*?</h3>", "", block, count=1, flags=re.S)
        body_html = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", body_html, flags=re.S)
        body_html = re.sub(r'<p[^>]*class="[^"]*res-linkinfo[^"]*"[^>]*>.*?</p>', "", body_html, flags=re.S)
        body = _strip_html_text(body_html)
        body = re.sub(r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}\s*反馈$", "", body).strip()
        rows.append({"href": href, "title": title, "body": body})
    return _normalize_search_rows(rows, max_results)


def _read_bounded_bytes(resp, max_bytes: int) -> bytes:
    limit = max(1, int(max_bytes))
    chunks: list[bytes] = []
    got = 0
    for chunk in resp.iter_bytes():
        if not chunk:
            continue
        take = min(len(chunk), limit - got)
        if take > 0:
            chunks.append(chunk[:take])
            got += take
        if got >= limit:
            break
    return b"".join(chunks)


def _host_allowed(host: str, suffixes: tuple[str, ...]) -> bool:
    h = (host or "").strip().lower().rstrip(".")
    return any(h == s or h.endswith("." + s) for s in suffixes)


def _get_trusted_search_page(
    url: str,
    *,
    params: dict[str, str],
    allowed_hosts: tuple[str, ...],
    headers: dict[str, str],
    timeout: float,
    max_bytes: int,
    proxy: Optional[str] = None,
) -> tuple[str, str, str]:
    import httpx
    from urllib.parse import urlparse

    current = str(httpx.URL(url, params=params))
    limits = httpx.Timeout(max(1.0, float(timeout)), connect=min(max(1.0, float(timeout)), 4.0))
    try:
        with httpx.Client(
            follow_redirects=False,
            verify=verified_ssl_context(),
            proxy=proxy,
            trust_env=False,
            timeout=limits,
            headers=headers,
        ) as client:
            for _ in range(4):
                parsed = urlparse(current)
                if parsed.scheme != "https" or not _host_allowed(parsed.hostname or "", allowed_hosts):
                    raise SearchBackendError("Unexpected search redirect host")
                with client.stream("GET", current) as resp:
                    if resp.is_redirect:
                        location = resp.headers.get("location") or ""
                        if not location:
                            raise SearchBackendError(f"HTTP {resp.status_code}")
                        current = str(httpx.URL(current).join(location))
                        continue
                    if resp.status_code != 200:
                        raise SearchBackendError(f"HTTP {resp.status_code}")
                    content_type = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
                    body = _read_bounded_bytes(resp, max_bytes)
                    encoding = resp.encoding or "utf-8"
                    try:
                        text = body.decode(encoding, errors="replace")
                    except (LookupError, UnicodeDecodeError):
                        text = body.decode("utf-8", errors="replace")
                    return current, content_type, text
    except httpx.TimeoutException as exc:
        raise TimeoutError() from exc
    except SearchBackendError:
        raise
    except Exception as exc:
        raise SearchBackendError(type(exc).__name__) from exc
    raise SearchBackendError("Too many search redirects")


def search_bocha(query: str, *, api_key: str, max_results: int, timeout: float) -> list[dict]:
    """Search via Bocha AI Web Search API (direct in mainland China)."""
    import httpx
    import json

    if not api_key:
        raise SearchBackendError("Bocha API key missing")
    limits = httpx.Timeout(max(1.0, float(timeout)), connect=min(max(1.0, float(timeout)), 5.0))
    payload = {
        "query": query,
        "freshness": "noLimit",
        "summary": True,
        "count": max(1, min(int(max_results), 20)),
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT_DEFAULT,
    }
    try:
        with httpx.Client(
            follow_redirects=False,
            verify=verified_ssl_context(),
            timeout=limits,
            headers=headers,
        ) as client:
            with client.stream("POST", _BOCHA_SEARCH_URL, json=payload) as resp:
                if resp.status_code != 200:
                    raise SearchBackendError(f"Bocha HTTP {resp.status_code}")
                raw = _read_bounded_bytes(resp, 512_000)
    except httpx.TimeoutException as exc:
        raise TimeoutError() from exc
    except SearchBackendError:
        raise
    except Exception as exc:
        raise SearchBackendError(f"Bocha {type(exc).__name__}") from exc

    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise SearchBackendError("Bocha invalid JSON") from exc
    if not isinstance(data, dict):
        raise SearchBackendError("Bocha invalid response")
    code = data.get("code")
    if code is not None and code != 200:
        raise SearchBackendError(f"Bocha code {code}")
    inner = data.get("data") if isinstance(data.get("data"), dict) else {}
    web_pages = inner.get("webPages") if isinstance(inner.get("webPages"), dict) else {}
    items = web_pages.get("value") if isinstance(web_pages.get("value"), list) else []
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        rows.append({
            "href": item.get("url") or "",
            "title": item.get("name") or item.get("title") or "",
            "body": item.get("summary") or item.get("snippet") or "",
        })
    return _normalize_search_rows(rows, max_results)


def search_tavily(query: str, *, api_key: str, max_results: int, timeout: float) -> list[dict]:
    """Search via Tavily Search API."""
    import httpx
    import json

    if not api_key:
        raise SearchBackendError("Tavily API key missing")
    limits = httpx.Timeout(max(1.0, float(timeout)), connect=min(max(1.0, float(timeout)), 5.0))
    payload = {
        "query": query,
        "search_depth": "basic",
        "max_results": max(1, min(int(max_results), 20)),
        "include_answer": False,
        "include_images": False,
        "include_raw_content": False,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT_DEFAULT,
    }
    try:
        with httpx.Client(
            follow_redirects=False,
            verify=verified_ssl_context(),
            timeout=limits,
            headers=headers,
        ) as client:
            with client.stream("POST", _TAVILY_SEARCH_URL, json=payload) as resp:
                if resp.status_code != 200:
                    raise SearchBackendError(f"Tavily HTTP {resp.status_code}")
                raw = _read_bounded_bytes(resp, 512_000)
    except httpx.TimeoutException as exc:
        raise TimeoutError() from exc
    except SearchBackendError:
        raise
    except Exception as exc:
        raise SearchBackendError(f"Tavily {type(exc).__name__}") from exc

    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise SearchBackendError("Tavily invalid JSON") from exc
    items = data.get("results") if isinstance(data, dict) and isinstance(data.get("results"), list) else []
    return _normalize_search_rows(items, max_results)


def search_api(provider: str, api_key: str, query: str, *, max_results: int, timeout: float) -> list[dict]:
    if provider == "bocha":
        return search_bocha(query, api_key=api_key, max_results=max_results, timeout=timeout)
    if provider == "tavily":
        return search_tavily(query, api_key=api_key, max_results=max_results, timeout=timeout)
    raise SearchBackendError(f"Unknown search API provider: {provider}")


def search_bing_rss(
    query: str, *, region: str, max_results: int, timeout: float, proxy: Optional[str] = None,
) -> list[dict]:
    """Keyless Bing RSS search (fast XML, works directly in many networks)."""
    is_cn = (region or "").lower().startswith("cn")
    mkt = "zh-CN" if is_cn else "en-US"
    headers = {
        "User-Agent": _SEARCH_BROWSER_UA,
        "Accept": "application/rss+xml,application/xml,text/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8" if is_cn else "en-US,en;q=0.9",
    }
    _final, _ct, text = _get_trusted_search_page(
        _BING_RSS_URL,
        params={"q": query, "format": "rss", "mkt": mkt, "setlang": mkt},
        allowed_hosts=("bing.com",),
        headers=headers,
        timeout=timeout,
        max_bytes=512_000,
        proxy=proxy,
    )
    return _parse_bing_rss(text, max_results)


def search_so360(query: str, *, max_results: int, timeout: float) -> list[dict]:
    """Keyless 360 Search (www.so.com) direct fallback for mainland China servers."""
    headers = {
        "User-Agent": _SEARCH_BROWSER_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    _final, _ct, text = _get_trusted_search_page(
        _SO360_SEARCH_URL,
        params={"q": query},
        allowed_hosts=("so.com",),
        headers=headers,
        timeout=timeout,
        max_bytes=1_200_000,
        proxy=None,
    )
    return _parse_so360_html(text, max_results)


def search_domestic(
    query: str, *, region: str, max_results: int, timeout: float, proxy: Optional[str] = None,
) -> list[dict]:
    """Try Bing RSS first, then 360 Search directly within ``timeout``."""
    import time

    deadline = time.monotonic() + max(1.0, float(timeout))
    bing_budget = min(timeout * 0.5, 6.0) if timeout > 4.0 else timeout
    last_error: Optional[Exception] = None
    saw_timeout = False
    saw_empty = False

    try:
        rows = search_bing_rss(query, region=region, max_results=max_results, timeout=bing_budget, proxy=proxy)
        if rows:
            return rows
        saw_empty = True
    except TimeoutError:
        saw_timeout = True
    except Exception as exc:
        last_error = exc

    remaining = deadline - time.monotonic()
    if remaining > 0.8:
        try:
            rows = search_so360(query, max_results=max_results, timeout=remaining)
            if rows:
                return rows
            saw_empty = True
        except TimeoutError:
            saw_timeout = True
        except Exception as exc:
            last_error = exc

    if saw_empty:
        return []
    if saw_timeout:
        raise TimeoutError()
    if last_error is not None:
        raise last_error
    return []


def search_client_available() -> bool:
    """Check the optional search dependency without loading its engines."""
    import importlib.util
    import sys

    if 'ddgs' in sys.modules:
        return sys.modules['ddgs'] is not None
    return importlib.util.find_spec('ddgs') is not None


def search_ddgs(query: str, *, proxy: Optional[str], timeout: int, backend: str, region: str,
                max_results: int) -> list[dict]:
    from ddgs import DDGS

    with DDGS(proxy=proxy, timeout=timeout) as ddgs:
        return list(ddgs.text(query, backend=backend, region=region, max_results=max_results))


def _search_worker(output: Connection, query: str, options: dict) -> None:
    try:
        try:
            engine = str(options.get("engine") or "ddgs")
            if engine == "ddgs":
                ddgs_opts = {k: v for k, v in options.items() if k != "engine"}
                rows = search_ddgs(query, **ddgs_opts)
                limit = int(ddgs_opts.get("max_results") or len(rows) or 10)
                result = [
                    {'href': str(row.get('href') or row.get('url') or '')[:4096],
                     'title': str(row.get('title') or '')[:500],
                     'body': str(row.get('body') or row.get('snippet') or '')[:300]}
                    for row in rows[:limit] if isinstance(row, dict)
                ]
            elif engine in ("bocha", "tavily"):
                found = configured_search_api(engine)
                api_key = str(options.get("api_key") or (found[1] if found else ""))
                result = search_api(
                    engine,
                    api_key,
                    query,
                    max_results=int(options.get("max_results") or 10),
                    timeout=float(options.get("timeout") or 10.0),
                )
            elif engine == "bing":
                result = search_bing_rss(
                    query,
                    region=str(options.get("region") or "cn-zh"),
                    max_results=int(options.get("max_results") or 10),
                    timeout=float(options.get("timeout") or 10.0),
                    proxy=options.get("proxy"),
                )
            elif engine == "so360":
                result = search_so360(
                    query,
                    max_results=int(options.get("max_results") or 10),
                    timeout=float(options.get("timeout") or 10.0),
                )
            elif engine == "domestic":
                result = search_domestic(
                    query,
                    region=str(options.get("region") or "cn-zh"),
                    max_results=int(options.get("max_results") or 10),
                    timeout=float(options.get("timeout") or 10.0),
                    proxy=options.get("proxy"),
                )
            else:
                raise SearchBackendError(f"Unknown search engine: {engine}")
        except Exception as exc:
            # Transport exceptions can include proxy URLs or response bodies.
            error_type = type(exc).__name__
            if error_type == 'DDGSException' and str(exc) == 'No results found.':
                output.send(('ok', []))
            elif error_type in ('TimeoutError', 'TimeoutException'):
                output.send(('timeout', None))
            elif isinstance(exc, SearchBackendError):
                output.send(('error', str(exc)[:120]))
            else:
                output.send(('error', error_type))
        else:
            output.send(('ok', result))
    finally:
        output.close()


def _run_search_worker(
    query: str, options: dict, *, deadline: float, should_stop: Callable[[], bool],
) -> list[dict]:
    import multiprocessing
    import time

    if should_stop():
        raise SearchCancelled()
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError()
    context = multiprocessing.get_context('spawn')
    reader, writer = context.Pipe(duplex=False)
    worker_opts = dict(options)
    worker_opts["timeout"] = max(1, int(remaining))
    worker = context.Process(target=_search_worker, args=(writer, query, worker_opts), daemon=True)
    try:
        worker.start()
        writer.close()
        while not should_stop():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError()
            if reader.poll(min(0.05, remaining)):
                try:
                    status, payload = reader.recv()
                except (EOFError, OSError) as exc:
                    raise SearchBackendError("Search worker exited without a response") from exc
                if should_stop():
                    raise SearchCancelled()
                if status == 'timeout' or time.monotonic() >= deadline:
                    raise TimeoutError()
                if status != 'ok':
                    raise SearchBackendError(payload)
                return payload
        raise SearchCancelled()
    finally:
        reader.close()
        writer.close()
        if worker.pid is not None:
            if worker.is_alive():
                worker.kill()
            worker.join()
        worker.close()


def search_web(query: str, *, proxy: Optional[str], backend: str, region: str, max_results: int,
               deadline: float, should_stop: Callable[[], bool]) -> list[dict]:
    """Run web search within a whole-request deadline and reap workers on exit.

    When ``backend == "auto"``, prefers a configured search API (Bocha > Tavily),
    otherwise combines DDGS and direct domestic engines (Bing RSS / 360 Search)
    so mainland China servers work out of the box without a proxy.
    """
    global _ddgs_direct_failed_at
    import time

    if should_stop():
        raise SearchCancelled()
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError()

    name = (backend or "auto").strip().lower() or "auto"
    if name in ("bocha", "tavily"):
        if configured_search_api(name) is None:
            raise SearchBackendError(f"{name} API key not configured")
        return _run_search_worker(
            query, {"engine": name, "max_results": max_results},
            deadline=deadline, should_stop=should_stop,
        )
    if name in ("bing", "so360", "domestic"):
        return _run_search_worker(
            query, {"engine": name, "region": region, "max_results": max_results, "proxy": proxy},
            deadline=deadline, should_stop=should_stop,
        )
    if name != "auto":
        return _run_search_worker(
            query, dict(proxy=proxy, backend=name, region=region, max_results=max_results),
            deadline=deadline, should_stop=should_stop,
        )

    plan: list[tuple[str, dict]] = []
    api = configured_search_api()
    if api is not None:
        plan.append((api[0], {"engine": api[0], "max_results": max_results}))

    has_ddgs = search_client_available()
    has_http = client_available()
    ddgs_step = ("ddgs", dict(proxy=proxy, backend="auto", region=region, max_results=max_results))
    domestic_step = ("domestic", {"engine": "domestic", "region": region, "max_results": max_results, "proxy": proxy})

    ddgs_cooled = (proxy is None) and ((time.monotonic() - _ddgs_direct_failed_at) < _DDGS_DIRECT_COOLDOWN_SECONDS)
    if has_ddgs and has_http:
        if proxy is None and ((region or "").lower().startswith("cn") or ddgs_cooled):
            plan.extend([domestic_step, ddgs_step])
        else:
            plan.extend([ddgs_step, domestic_step])
    elif has_ddgs:
        plan.append(ddgs_step)
    elif has_http:
        plan.append(domestic_step)

    last_error: Optional[Exception] = None
    saw_timeout = False
    saw_empty = False
    for index, (step_name, opts) in enumerate(plan):
        if should_stop():
            raise SearchCancelled()
        now = time.monotonic()
        left = deadline - now
        if left <= 0:
            saw_timeout = True
            break
        has_next = index + 1 < len(plan)
        if has_next and left > 3.0:
            cap = 6.0 if (step_name == "ddgs" and proxy is None) else 10.0
            share = 0.45 if (step_name == "ddgs" and proxy is None) else 0.65
            step_deadline = now + min(left * share, cap)
        else:
            step_deadline = deadline
        try:
            rows = _run_search_worker(query, opts, deadline=step_deadline, should_stop=should_stop)
        except SearchCancelled:
            raise
        except TimeoutError:
            if step_name == "ddgs" and proxy is None:
                _ddgs_direct_failed_at = time.monotonic()
            saw_timeout = True
            continue
        except SearchBackendError as exc:
            if step_name == "ddgs" and proxy is None:
                _ddgs_direct_failed_at = time.monotonic()
            last_error = exc
            continue
        if rows:
            return rows
        saw_empty = True

    if saw_empty:
        return []
    if saw_timeout or time.monotonic() >= deadline:
        raise TimeoutError()
    if last_error is not None:
        raise last_error
    return []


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
