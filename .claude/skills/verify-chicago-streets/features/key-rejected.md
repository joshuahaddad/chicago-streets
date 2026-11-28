# A rejected key

When CTA refuses the API key, it says so inside a normal HTTP 200 body. The client raises `KeyRejected`
at once instead of retrying, because a retry cannot fix configuration, and its message names CTA's
reason, never the key or the URL.

## Sub-features

- `key-raise` raises `KeyRejected` for an invalid key.
- `key-no-retry` sends exactly one request.
- `key-no-leak` keeps the key and URL out of the exception message and the evidence.

## How to get to it (user POV)

- Point `CTA_BUS_TRACKER_KEY_FILE` at a file with a wrong key, call `read_key`, build `CTABusAPI`, call `get_vehicles`.

## Driving it with verify.py

Preconditions:

- `uv sync --locked --check` passes. No real key or budget is needed: the call uses a made-up key.
- Unlike the baseline, the doctor is not needed: it would spend a real-key request on a check this
  feature doesn't use.

- **Call with a bad key.** Run `verify.py bad-key`. Exit code 0, `ok: true`.
- **Raised.** `outcome` is `KeyRejected` and `message` is `bus tracker: Invalid API access key supplied`.
- **Not retried.** `checks.not_retried` is `true` and `http_requests` is `1`.
- **No leak.** `checks.no_key_in_evidence` is `true`; the check covers both the made-up key and, when
  `CTA_BUS_TRACKER_KEY_FILE` is set, the real one.
- **Proof.** `raw-1-http200.json` holds `{"bustime-response": {"error": [{"msg": "Invalid API access key supplied"}]}}`
  (CTA sends it with CRLF line endings and stray whitespace; it parses the same).

## Gotchas

- Never prove this by editing the real key file. `bad-key` writes its own key to a temporary file and
  reads it through `read_key`, so the real file is never touched.
- The error entry names no route. A body with `KeyRejected` and an `rt` would be a new CTA shape: report it.
- A `RequestRejected` outcome means CTA sent a key message the client does not know; that is a finding.
