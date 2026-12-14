"""Opt-in catalog variant of the serialized local chat service."""
import json
import http.client
import os
import time

import polza_chat_relay as chat
from polza_catalog_relay import fetch_catalog

_catalog_ids = frozenset()
_catalog_until = 0.0


def approved_ids():
    """Only when both deployment and application opt in to catalog chat."""
    global _catalog_ids, _catalog_until
    if (os.getenv("IZO_POLZA_CHAT_CATALOG_ENABLED")!="1" or os.getenv(chat.ALLOWLIST_ENV, "").strip()):
        return frozenset()
    if time.monotonic() >= _catalog_until:
        _catalog_ids = frozenset()
        _catalog_until = time.monotonic()+30
        try:
            status, body = fetch_catalog(time.monotonic()+6)
            if status!=200:
                return frozenset()
            rows = json.loads(body,object_pairs_hook=chat._unique_pairs)["data"]
            if not isinstance(rows,list) or len(rows)>3000:
                return frozenset()
            ids = set()
            for item in rows:
                if not isinstance(item,dict) or item.get("type")!="chat" or item.get("disabled"):
                    continue
                provider = item.get("top_provider")
                if not isinstance(provider,dict) or provider.get("disabled"):
                    continue
                price = provider.get("pricing")
                if (item.get("endpoints")==[chat.CHAT_PATH] and isinstance(price,dict) and price.get("currency")=="RUB"
                        and not {"tiers","overrides","internal_reasoning_per_million"}.intersection(price)
                        and {"prompt_per_million","completion_per_million"}<=price.keys()
                        and isinstance(item.get("id"),str) and chat.ALLOWLIST_ID.fullmatch(item["id"])
                        and sorted(item.get("architecture",{}).get("output_modalities",item.get("output_modalities",[])))==["text"]):
                    ids.add(item["id"])
            _catalog_ids=frozenset(ids)
            _catalog_until=time.monotonic()+300
        except (ValueError,TypeError,KeyError,AttributeError,OSError,http.client.HTTPException,RecursionError):
            return frozenset()
    return _catalog_ids


class CatalogHandler(chat.Handler):
    def auth_ok(self):
        auth = super().auth_ok()
        if auth is not None and self.command == "POST":
            # The pinned relay is single-threaded. Install the exact current
            # IDs before it validates the model, messages and output cap.
            chat.CHAT_MODEL_ALLOWLIST = approved_ids()
        return auth


if __name__ == "__main__":
    if os.getenv("IZO_POLZA_CHAT_CATALOG_ENABLED")!="1" or os.getenv(chat.ALLOWLIST_ENV):
        raise SystemExit("CATALOG_CHAT_NOT_CONFIGURED")
    chat.Handler = CatalogHandler
    chat.main()
