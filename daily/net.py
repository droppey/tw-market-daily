import http.client
import ssl
import time
import urllib.parse
import urllib.request

CTX = ssl.create_default_context()
CTX.verify_flags &= ~ssl.VERIFY_X509_STRICT  # 台灣交易所的憑證缺一個欄位，Python 3.13 起的嚴格模式會拒絕；憑證鏈和網域照樣驗證


def get(url: str, form: dict | None = None) -> bytes:
    data = urllib.parse.urlencode(form).encode() if form else None
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0"})
    for wait in (2, 15, 45):  # 交易所偶爾會中途斷線；第一次也等 2 秒，不要連續猛抓
        time.sleep(wait)
        try:
            with urllib.request.urlopen(req, timeout=60, context=CTX) as r:
                return r.read()
        except (OSError, http.client.HTTPException) as e:
            error = e
    raise error
