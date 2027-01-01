import logging
from datetime import timedelta, timezone

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

log = logging.getLogger(__name__)

TW_TZ = timezone(timedelta(hours=8))

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    )
}

_ssl_initialized = False
_session = None


def init_ssl():
    """顯式啟用作業系統信任庫(供 TDCC 等 TWCA 憑證鏈使用),避免在單一 provider
    import 階段產生隱性全域副作用。重複呼叫為冪等操作。"""
    global _ssl_initialized
    if _ssl_initialized:
        return
    try:
        import truststore

        truststore.inject_into_ssl()
    except Exception as e:
        log.warning(f"truststore 初始化失敗,沿用預設 SSL 驗證: {e}")
    _ssl_initialized = True


def build_session(retries=3, backoff_factor=0.5):
    """建立含自動重試(429/5xx)與連線重用的 requests.Session。"""
    session = requests.Session()
    retry = Retry(
        total=retries,
        connect=retries,
        read=retries,
        status=retries,
        backoff_factor=backoff_factor,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET", "POST"]),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update(DEFAULT_HEADERS)
    return session


def get_session():
    global _session
    if _session is None:
        init_ssl()
        _session = build_session()
    return _session


def get_response(url, *, params=None, headers=None, timeout=20, encoding=None):
    r = get_session().get(url, params=params, headers=headers, timeout=timeout)
    r.raise_for_status()
    if encoding:
        r.encoding = encoding
    return r


def get_json(url, *, params=None, headers=None, timeout=20, encoding="utf-8"):
    return get_response(
        url, params=params, headers=headers, timeout=timeout, encoding=encoding
    ).json()


def post_response(url, *, data=None, headers=None, timeout=20, encoding="utf-8"):
    r = get_session().post(url, data=data, headers=headers, timeout=timeout)
    r.raise_for_status()
    if encoding:
        r.encoding = encoding
    return r
