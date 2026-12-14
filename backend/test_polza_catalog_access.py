"""Catalog-wide tariff controls with synthetic suppliers and isolated SQLite."""
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from test_polza_retail_admin import admin, put, PATH, MODEL, BASE
from backend.app.integrations.polza import parse_polza_models
from backend.app.services import polza_catalog as cache, polza_catalog_access as access
from backend.app.services.polza_catalog_autorefresh import refresh_if_due
from backend.app.services.polza_catalog_supplier_rates import with_catalog_supplier_rates
from backend.app.services.polza_text_route import polza_chat_models

ROUTE = "/api/admin/polza/catalog-access"


def rows(count):
    data = {"data":[dict(id=f"author/chat-{i}", name=f"Chat {i}", type="chat",
                         output_modalities=["text"], endpoints=["/api/v1/chat/completions"],
                         top_provider={"name":"example","pricing":{"currency":"RUB",
                            "prompt_per_million":"10","completion_per_million":"20"}})
                    for i in range(count)]}
    return with_catalog_supplier_rates(data,parse_polza_models(data))


def test_admin_choices_and_archived_prices(admin):
    c,db,install = admin
    assert c.get(ROUTE,headers={"Authorization":"guest"}).status_code==403
    initial=c.get(ROUTE).json()
    key=MODEL[6:]
    command={"model":key,"enabled":True,"plans":["business","mini"],"revision":initial["selections"][key]["revision"]}
    assert c.put(ROUTE,json=command,headers={"Authorization":"guest"}).status_code==403
    for plans in ([],["all"],["mini","mini"]):
        assert c.put(ROUTE,json=command|{"plans":plans}).status_code==422
    assert c.put(ROUTE,json=command).status_code==200
    assert c.put(ROUTE,json=command).status_code==409
    assert not c.get(PATH).json()["retail"]["rows"]
    async def fetch():
        return rows(550)
    assert asyncio.run(refresh_if_due(db,fetch))=="refreshed"
    snapshot=c.get(ROUTE).json()
    assert len(snapshot["archive"])==2 and len(snapshot["selections"])==552
    assert snapshot["selections"][key]["plans"]==["business","mini"]
    assert snapshot["selections"][key]["changed"]
    assert not snapshot["selections"]["author/chat-549"]["enabled"]
    assert snapshot["archive"][0]["inputPerMillionRub"]=="10.0"
    with db() as conn:
        assert not polza_chat_models(conn,"business")
        cache.save_refreshed(conn,snapshot["archive"][:1],now=datetime.now(timezone.utc).isoformat())
    assert len(c.get(ROUTE).json()["archive"])==551


def test_catalog_chat_projection_and_explicit_sale(admin,monkeypatch):
    c,db,install=admin
    catalog=rows(210)
    install(catalog)
    monkeypatch.delenv("POLZA_CHAT_RELAY_MODELS",raising=False)
    assert not c.get(PATH).json()["routedModels"]
    monkeypatch.setenv("IZO_POLZA_CHAT_CATALOG_ENABLED","1")
    assert len(c.get(PATH).json()["routedModels"])==210
    model="polza:author/chat-209"
    assert put(c,model).status_code==200
    with db() as conn:
        assert len(polza_chat_models(conn,"mini"))==1
        assert not polza_chat_models(conn,"business")
    monkeypatch.setenv("POLZA_CHAT_RELAY_MODELS","other/only")
    assert c.get(PATH).json()["routedModels"]==["polza:other/only"]
    with db() as conn:
        assert not polza_chat_models(conn,"mini")


def test_relay_requires_current_catalog_member(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parent.parent/"ops/docker/dev"))
    import polza_catalog_chat as relay
    calls=[]
    def mock(deadline):
        calls.append(deadline)
        return 200,json.dumps({"data":[{"id":"a/chat","type":"chat","output_modalities":["text"],"endpoints":[relay.chat.CHAT_PATH],
            "top_provider":{"pricing":{"currency":"RUB","prompt_per_million":"1","completion_per_million":"2"}}},
            {"id":"a/video","type":"video"}]}).encode()
    monkeypatch.setattr(relay,"fetch_catalog",mock)
    monkeypatch.setattr(relay,"_catalog_until",0)
    monkeypatch.setattr(relay,"_catalog_ids",frozenset())
    monkeypatch.delenv("POLZA_CHAT_RELAY_MODELS",raising=False)
    monkeypatch.setenv("IZO_POLZA_CHAT_CATALOG_ENABLED","1")
    assert relay.approved_ids()=={"a/chat"}
    assert relay.approved_ids()=={"a/chat"}
    assert len(calls)==1


def test_conditions_and_time_rates_do_not_authorize_sale():
    price={"currency":"RUB","prompt_per_million":"1","completion_per_million":"2",
           "overrides":[{"min_prompt_tokens":100,"prompt_per_million":"4"},
                        {"utc_start":1500,"utc_end":100,"completion_per_million":"5"}]}
    raw={"data":[dict(id="a/chat",type="chat",output_modalities=["text"],endpoints=["/api/v1/chat/completions"],
                      top_provider={"pricing":price})]}
    row,=with_catalog_supplier_rates(raw,parse_polza_models(raw))
    assert "catalogChatRoute" not in row
    assert [r["amount"] for r in row["catalogSupplierRates"]]==["4","5"]
    assert row["catalogSupplierRates"][0]["conditions"]==["min_prompt_tokens=100"]
