from papyrus_rex import healthcheck


class FakeResponse:
    def __init__(self, status_code=200):
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeClient:
    def __init__(self, response):
        self._response = response

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, timeout):
        return self._response


async def test_ping_success_does_not_raise(monkeypatch):
    monkeypatch.setattr(healthcheck.httpx, "AsyncClient", lambda: FakeClient(FakeResponse(200)))
    await healthcheck.ping("https://hc-ping.com/xyz")  # не должно бросить исключение


async def test_ping_failure_is_swallowed_and_logged(monkeypatch, caplog):
    caplog.set_level("WARNING")
    monkeypatch.setattr(healthcheck.httpx, "AsyncClient", lambda: FakeClient(FakeResponse(500)))
    await healthcheck.ping("https://hc-ping.com/xyz")  # не должно бросить исключение
    assert any("healthcheck ping" in rec.message for rec in caplog.records)


async def test_ping_network_error_is_swallowed(monkeypatch):
    class RaisingClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, timeout):
            raise ConnectionError("no route to host")

    monkeypatch.setattr(healthcheck.httpx, "AsyncClient", lambda: RaisingClient())
    await healthcheck.ping("https://hc-ping.com/xyz")  # не должно бросить исключение
