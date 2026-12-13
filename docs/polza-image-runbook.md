# Polza image generation

The application accepts two reviewed text-to-image routes through the private Polza image relay. Catalogue-only rows are not executable.

| IZO model ID | Vendor request | Model settings key |
| --- | --- | --- |
| `polza:bytedance/seedream-4` | One square image, `image_resolution=1K` | `polza_image_retail_v1` |
| `polza:google/gemini-2.5-flash-image` (Nano Banana) | One square image, no Seedream-only resolution parameter | `polza_image_nano_banana_retail_v1` |

The existing public Seedream offer retains its established Flux2 label; its vendor identity remains Seedream 4 in admin and the ledger. Both require a nonempty one-line prompt, use the same verified Polza Media endpoint and return measured dimensions. No attachments, caller-supplied URLs, alternate routes or fallback. A supplier response must identify the same model and job; download is allowed only from the verified supplier image CDN via the existing socket. The relay has no public port, sends no credentials to the CDN and never follows redirects.

## Admin controls and rollout

- The administrator's Polza Images tab shows the supplier catalogue unit, calculated sale amount, the model's own display checkbox and subscription choices. Missing or conditional supplier prices never turn into a fixed charge. The existing `GET/PUT /api/admin/polza/image-policy` defaults to Seedream; pass the exact `model` query parameter for Nano Banana. Saving one policy does not alter the other. The supplier quote must be a fresh, unconditional positive RUB price per request. A stale revision or over-cap quote prevents activation. Policy and audit are committed together.
- The private relay remains mounted at `/run/izo-polza-image/polza-image.sock`. `/healthz` checks liveness; `/readyz` is checked before paying. General image admission requires `IZO_POLZA_IMAGE_ADMISSION_ENABLED=1`; Nano Banana also requires `IZO_POLZA_NANO_BANANA_ADMISSION_ENABLED=1`. Its independent publication policy starts disabled, even with both flags set.
- For a closed smoke test, set `IZO_POLZA_NANO_BANANA_QA_OWNER` only in the approved deployment environment to the verified test owner's legacy ID. Other accounts, even on the selected tariff, cannot receive a Nano Banana offer or submit. Do not write the actual ID, provider key, session or private access details in Git or logs. Leave the restriction in place until the owner actually authorizes broader availability. Do not alter the existing Seedream or local ComfyUI policy to test Nano Banana.
- Check authenticated owner admin, eligible/locked/hidden user behavior and generation through the IZO interface. Use one real paid request only when its cap and budget are independently verified. Confirm one supplier receipt, one IZO debit, correct model and an image in history after reload before reporting that production generation works.

## Charges and recovery

The authenticated `X-IZO-Image-Quote-Only: 1` request is read-only. Its quote fingerprint binds amount, model and account. Submit the same model and the displayed fingerprint with one idempotency key. A repeat reuses the same model, prompt and idempotency key. Changing model does not permit a second send when an earlier attempt is still unconfirmed.

The existing paid ledger holds the reservation and once-only dispatch marker. On restart a known supplier ID is polled, never recreated. The supplier may use its documented ID variants and a one-element output array. Unknown submit, missing cost and above-quote receipt remain held rather than retried, refunded or reported as free. Preserve receipt and image evidence before operator reconciliation. Stop new Nano Banana admissions via its separate flag; leave read-only status intact for already admitted jobs, and never restore an old live DB to roll back code.
