# Polza text-video: durable admission boundary

Not connected to an endpoint or a provider. There is no public launch, model, key, price or test purchase in this slice.

- A future route must first authenticate the user, normalize a single supported request and verify its server-side quote. Replay the caller's existing user-scoped command before repeating quote/provider checks. Use `generation_admission` to commit the owned job, storage reservation and one paid balance debit together. Never replay a worker dispatch from this receipt.
- Only a queued `polza` `text_to_video` job with one matching admission and one matching unrefunded debit can get a permit. The stored debit must match the server's normalized positive RUB total for the whole clip and the approved model, credits and request fingerprint. Free daily tokens are not accepted here.
- The worker calls `claim_submit` on a separate committed SQLite transaction before contacting the supplier. Only `send` includes the internal one-time grant. No worker sends on `hold` even after restart or elapsed time. Only the original grant can record a verified upstream identifier. `poll` is read-only status continuation, not permission to send again.
- An unknown acknowledgement is not proof of failure; no automatic retry or refund. A later safe profile, bounded private relay, manual receipt reconciliation, MP4 validation and settlement are separate work. Never pass the internal grant to a browser or expose account, billing or vendor credentials.
- Acceptance tests use only synthetic file-backed SQLite and never call a service.
