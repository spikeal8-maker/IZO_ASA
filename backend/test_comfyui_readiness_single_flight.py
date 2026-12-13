import asyncio

import httpx

from backend.app.integrations.comfyui_client import comfyui_flux_klein_available


def test_parallel_readiness_uses_one_request_and_does_not_cache():
    async def case():
        started = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def handler(request):
            nonlocal calls
            calls += 1
            if calls == 1:
                started.set()
                await release.wait()
                return httpx.Response(200, json={"FluxKleinOneNode": {}})
            return httpx.Response(503)

        transport = httpx.MockTransport(handler)

        async def check():
            return await comfyui_flux_klein_available(base_url="http://test", transport=transport)

        first = asyncio.create_task(check())
        await started.wait()
        second = asyncio.create_task(check())
        third = asyncio.create_task(check())
        await asyncio.sleep(0)
        first.cancel()
        release.set()
        outcomes = await asyncio.gather(first, second, third, return_exceptions=True)
        assert isinstance(outcomes[0], asyncio.CancelledError)
        assert outcomes[1:] == [True, True]
        assert calls == 1
        assert await check() is False
        assert calls == 2

    asyncio.run(case())


def test_independent_comfy_sources_do_not_share_readiness():
    async def case():
        async def handler(request):
            data = {"FluxKleinOneNode": {}} if request.url.host == "first" else {}
            return httpx.Response(200, json=data)

        transport = httpx.MockTransport(handler)
        outcomes = await asyncio.gather(*[
            comfyui_flux_klein_available(base_url="http://" + host, transport=transport)
            for host in ("first", "second")
        ])
        assert outcomes == [True, False]

    asyncio.run(case())


def test_total_deadline_cancels_stalled_transport():
    async def case():
        cancelled = asyncio.Event()
        async def handler(request):
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        result = await comfyui_flux_klein_available(
            base_url="http://test", transport=httpx.MockTransport(handler), timeout_seconds=0.02,
        )
        assert result is False
        assert cancelled.is_set()

    asyncio.run(case())
