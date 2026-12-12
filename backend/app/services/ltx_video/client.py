from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from .profiles import LtxProfile
from .workflow import LtxWorkflowError, build_ltx_prompt


class LtxComfyError(RuntimeError):
    pass


@dataclass(frozen=True)
class ComfyLtxClient:
    base_url: str
    timeout_seconds: float = 15.0

    async def readiness(self, *, strict: bool = False) -> dict[str, Any]:
        limit = min(self.timeout_seconds, 4.0) if strict else self.timeout_seconds
        try:
            async with asyncio.timeout(limit if strict else None), httpx.AsyncClient(
                timeout=limit, trust_env=not strict, follow_redirects=False
            ) as client:
                response = await client.get(f"{self.base_url.rstrip('/')}/system_stats")
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, TimeoutError) as exc:
            return {"ready": False, "error": str(exc)}
        devices = ((payload.get("devices") or []) if isinstance(payload, dict) else [])
        if strict:
            # Unknown or malformed devices do not establish GPU availability.
            devices = [
                item for item in (devices if isinstance(devices, list) else [])
                if isinstance(item, dict)
                and isinstance(item.get("name"), str) and item["name"].strip()
                and isinstance(item.get("type"), str) and item["type"].strip()
                and item["type"].strip().lower() != "cpu"
            ]
        gpu = next((item for item in devices if str(item.get("type") or "").lower() != "cpu"), None)
        return {
            "ready": gpu is not None,
            "device": (gpu or {}).get("name"),
            "vramTotal": (gpu or {}).get("vram_total"),
            "error": None if gpu is not None else "ComfyUI does not report a GPU device",
        }

    async def submit(self, prompt: dict[str, Any], *, client_id: str) -> str:
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.post(
                    f"{self.base_url.rstrip('/')}/prompt",
                    json={"prompt": prompt, "client_id": client_id},
                )
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise LtxComfyError(f"ComfyUI rejected the LTX job: {exc}") from exc
        prompt_id = str(payload.get("prompt_id") or "")
        if not prompt_id:
            raise LtxComfyError(f"ComfyUI returned no prompt id: {payload}")
        return prompt_id

    async def status(self, prompt_id: str) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.get(
                    f"{self.base_url.rstrip('/')}/history/{quote(prompt_id, safe='')}"
                )
                response.raise_for_status()
                payload = response.json()
                item = payload.get(prompt_id) if isinstance(payload, dict) else None
                if not isinstance(item, dict):
                    # ComfyUI may briefly omit a newly submitted/running prompt
                    # from history.  Check the live queue before treating the
                    # prompt as lost after a supervisor restart.
                    queue_response = await client.get(f"{self.base_url.rstrip('/')}/queue")
                    queue_response.raise_for_status()
                    queue_payload = queue_response.json()
                    if _queue_contains_prompt(queue_payload, prompt_id):
                        return {"status": "in_progress", "progress": 55}
        except (httpx.HTTPError, ValueError) as exc:
            raise LtxComfyError(f"Cannot read the LTX job status: {exc}") from exc
        if not isinstance(item, dict):
            # A supervisor restart clears ComfyUI's volatile history.  The
            # application must distinguish that from a prompt that is merely
            # waiting, otherwise the persistent job remains pending forever.
            return {"status": "missing", "progress": 15}
        status = item.get("status") if isinstance(item.get("status"), dict) else {}
        if status.get("status_str") == "error":
            messages = status.get("messages") if isinstance(status.get("messages"), list) else []
            return {"status": "failed", "progress": 100, "error": str(messages[-1] if messages else "LTX failed")}
        output = _video_output(item.get("outputs"))
        if output:
            return {"status": "completed", "progress": 100, "output": output}
        return {"status": "in_progress", "progress": 55}

    async def free_memory(self) -> None:
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.post(
                    f"{self.base_url.rstrip('/')}/free",
                    json={"unload_models": True, "free_memory": True},
                )
                response.raise_for_status()
        except httpx.HTTPError as exc:
            raise LtxComfyError(f"Cannot release LTX GPU memory: {exc}") from exc

    async def check_workflow_requirements(
        self, *, profile: LtxProfile, workflow_path: Path
    ) -> dict[str, Any]:
        """Inspect the exact full generation graph without submitting a job."""
        empty: dict[str, Any] = {"missing_nodes": [], "missing_models": [], "unverified_models": []}
        try:
            graph = build_ltx_prompt(
                workflow_path, profile=profile, text="readiness check",
                duration=min(profile.durations), filename_prefix="readiness",
            )
            classes = {node["class_type"] for node in graph.values()}
            fields = {
                "UnetLoaderGGUF": ("unet_name",),
                "DualCLIPLoaderGGUF": ("clip_name1", "clip_name2"),
                "VAELoaderKJ": ("vae_name",),
            }
            models: set[tuple[str, str, str]] = set()
            for node in graph.values():
                kind = node["class_type"]
                for name in fields.get(kind, ()):
                    model = node["inputs"].get(name)
                    if not isinstance(model, str) or not model.strip():
                        return {**empty, "code": "invalid_workflow", "ok": False}
                    models.add((kind, name, model))
            if not fields.keys() <= classes:
                return {**empty, "code": "invalid_workflow", "ok": False}
        except (LtxWorkflowError, OSError, TypeError, ValueError, KeyError, AttributeError):
            return {**empty, "code": "invalid_workflow", "ok": False}

        try:
            limit = min(self.timeout_seconds, 4.0)
            async with asyncio.timeout(limit), httpx.AsyncClient(
                timeout=limit, follow_redirects=False, trust_env=False
            ) as client:
                async with client.stream("GET", f"{self.base_url.rstrip('/')}/object_info") as response:
                    response.raise_for_status()
                    body = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        body.extend(chunk)
                        if len(body) > 8 * 1024 * 1024:
                            return {**empty, "code": "metadata_unavailable", "ok": False}
            metadata = json.loads(body)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, TimeoutError):
            return {**empty, "code": "metadata_unavailable", "ok": False}
        if not isinstance(metadata, dict) or not metadata:
            return {**empty, "code": "metadata_unavailable", "ok": False}

        missing_nodes = sorted(kind for kind in classes if not isinstance(metadata.get(kind), dict))
        missing_models: set[str] = set()
        unverified_models: set[str] = set()
        for kind, field, model in models:
            spec = metadata.get(kind)
            inputs = spec.get("input") if isinstance(spec, dict) else None
            choices = None
            for group in ("required", "optional"):
                group_fields = inputs.get(group) if isinstance(inputs, dict) else None
                field_spec = group_fields.get(field) if isinstance(group_fields, dict) else None
                if isinstance(field_spec, list) and field_spec:
                    if isinstance(field_spec[0], list):
                        choices = field_spec[0]
                    elif field_spec[0] == "COMBO" and len(field_spec) > 1 and isinstance(field_spec[1], dict):
                        choices = field_spec[1].get("options")
                if isinstance(choices, list):
                    break
            if not isinstance(choices, list) or not all(isinstance(item, str) for item in choices):
                unverified_models.add(model)
            elif model not in choices:
                missing_models.add(model)
        ok = not (missing_nodes or missing_models or unverified_models)
        return {
            "code": "ready" if ok else "dependencies",
            "ok": ok,
            "missing_nodes": missing_nodes,
            "missing_models": sorted(missing_models),
            "unverified_models": sorted(unverified_models),
        }

    def view_url(self, output: dict[str, str]) -> str:
        filename = quote(output["filename"], safe="")
        subfolder = quote(output.get("subfolder") or "", safe="")
        kind = quote(output.get("type") or "output", safe="")
        return f"{self.base_url.rstrip('/')}/view?filename={filename}&subfolder={subfolder}&type={kind}"


def _video_output(outputs: Any) -> dict[str, str] | None:
    if not isinstance(outputs, dict):
        return None
    for output in outputs.values():
        if not isinstance(output, dict):
            continue
        candidates = output.get("gifs") or output.get("videos") or []
        if isinstance(candidates, list):
            for candidate in candidates:
                if isinstance(candidate, dict) and str(candidate.get("filename") or "").lower().endswith((".mp4", ".webm", ".mov")):
                    return {
                        "filename": str(candidate["filename"]),
                        "subfolder": str(candidate.get("subfolder") or ""),
                        "type": str(candidate.get("type") or "output"),
                    }
    return None


def _queue_contains_prompt(payload: Any, prompt_id: str) -> bool:
    if not isinstance(payload, dict):
        return False
    for key in ("queue_running", "queue_pending"):
        entries = payload.get(key)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, (list, tuple)) and len(entry) > 1 and str(entry[1]) == prompt_id:
                return True
            if isinstance(entry, dict) and str(entry.get("prompt_id") or "") == prompt_id:
                return True
    return False
