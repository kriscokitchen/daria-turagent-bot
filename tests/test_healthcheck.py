from __future__ import annotations

from aiohttp.test_utils import TestClient, TestServer

from bot.main import create_health_app


async def test_healthcheck_endpoints_support_get_and_head() -> None:
    app = create_health_app()
    async with TestClient(TestServer(app)) as client:
        resp_root = await client.get("/")
        assert resp_root.status == 200
        assert await resp_root.text() == "OK"

        resp_head = await client.head("/")
        assert resp_head.status == 200

        resp_health = await client.get("/health")
        assert resp_health.status == 200
        assert await resp_health.json() == {"status": "ok"}

        resp_health_head = await client.head("/health")
        assert resp_health_head.status == 200
