import pytest

from daily import net


class Reply:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def read(self):
        return b"ok"


@pytest.mark.parametrize("drops, works", [(2, True), (3, False)])
def test_retries(monkeypatch, drops, works):
    outcomes, waits = [ConnectionResetError()] * drops + [Reply()], []

    def urlopen(*a, timeout, **kw):
        assert timeout <= 20
        if isinstance(o := outcomes.pop(0), Exception):
            raise o
        return o
    monkeypatch.setattr(net.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(net.time, "sleep", waits.append)
    if works:
        assert net.get("https://example.com") == b"ok"
    else:
        with pytest.raises(ConnectionResetError):
            net.get("https://example.com")
    assert len(waits) == 3
