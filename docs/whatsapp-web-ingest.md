# WhatsApp Web ingest

The clinic number used in WhatsApp Web does not deliver Meta Cloud API webhooks, so the live funnel stays empty when that is the only session receiving patient messages. An assistant machine that already has WhatsApp Web open can record inbound activity and submit it to the same Cloud Run receiver. The dashboard, `/api/live-contacts`, and the Curve join do not change.

Meta webhook delivery, signature checks, and the daily summary send path are unchanged. Do not turn Meta webhooks on for this same number while Web ingest is running: the two sources use different message ids, so the same inbound message would be counted twice.

## What is stored

Each accepted record follows the existing capture path:

- The phone is normalized to digits (a 10-digit US number gets a leading `1`, the same rule the dashboard uses when it matches Curve) and then HMAC-SHA256 keyed with `CONTACT_HASH_KEY`. The same write stores the US area code, or a mark that the number is not a US number. The full phone is still not stored. The live funnel uses that area code only for first messages in December 2026; see [whatsapp-live.md](whatsapp-live.md).
- The stable id is prefixed with `waweb:` and hashed the same way. The clear-text id is not stored. Repeating an id does not increase the daily message count.
- The earliest coded contact (`d3b_whatsapp_first_contacts`) and the America/New_York daily activity document (`d3b_whatsapp_daily_activity`) are updated by the same helpers the Meta webhook uses.

Message text, names, media, and clear-text phones are not stored and are not written to logs. A record that contains any field other than `phone`, `timestamp`, and `id` is rejected. Nothing from that request is written.

## Capture boundary

`LIVE_CAPTURE_SINCE` stays the original receiver boundary. The deploy script does not move it.

Events at or after that instant are stored, including a backfill of messages since capture started. Events earlier than that instant are not stored. The response counts them as `skipped_before_capture`. The dashboard text that earlier messages have not been recovered, and the partial-coverage warning, still refer to that boundary and stay accurate. Historical verified snapshots remain separate and are not merged into live totals.

The assistant can leave older rows in the file. They will not appear in the funnel. To change the boundary, set `LIVE_CAPTURE_SINCE` deliberately and redeploy; this script will not do that on its own.

## Record file

UTF-8 JSON, either an object or a bare list. Fake example only:

```json
{
  "events": [
    {
      "phone": "+14045550123",
      "timestamp": "2026-11-15T18:42:11Z",
      "id": "msg-7f3a9c2e1b"
    }
  ]
}
```

- `phone`: E.164 (`+` and country code) or a US 10-digit number. Maximum 32 characters. This value is hashed and is not stored.
- `timestamp`: ISO-8601 with a timezone (`Z` or an offset), or Unix seconds. Naive datetimes are rejected. The clinic day is America/New_York. Times more than 15 minutes in the future, or before 2020-01-01, are rejected.
- `id`: a stable per-message id, 8 to 200 characters, from the set `A-Za-z0-9@._:+/=-`. Reuse the same id on the next run. Do not use the raw phone, a timestamp alone, or message text. Two records that share an id count as one message. The client must not add a `waweb:` prefix; the receiver adds it.

At most 500 events are accepted per request. The push script splits a larger file into batches of 500. If one record in a request is invalid, that request writes nothing. Batches already accepted stay stored; run the same file again after fixing it. Repeated ids come back as `duplicate`.

## Assistant machine

The machine needs Python 3 and this script. It does not need the dashboard dependencies.

```bash
export WHATSAPP_INGEST_URL="https://SERVICE_URL"
export INGEST_API_TOKEN="VALUE_FROM_SECRET_MANAGER"
python3 scripts/push_whatsapp_web_events.py events.json
```

`WHATSAPP_INGEST_URL` is the Cloud Run origin only, for example `https://d3b-whatsapp-webhook-xxxxx-ue.a.run.app`. Do not put the token in the URL.

The script prints four lines and nothing else:

```text
received=1
accepted=1
duplicate=0
skipped_before_capture=0
```

`accepted` is newly stored. `duplicate` was already stored. `skipped_before_capture` is older than `LIVE_CAPTURE_SINCE` and was not stored. A non-zero skip count means those rows are still absent from the funnel.

On failure the script exits 2 and writes one `ingest failed: ...` line to stderr. That line has a status, an error code, and maybe a record index. It does not include the phone or the file body. The request uses `Authorization: Bearer` and the token value.

## One-time deploy from Cloud Shell

Open the repo in an authenticated Cloud Shell. This is the deploy command:

```bash
bash scripts/deploy_live_whatsapp.sh YOUR_PROJECT_ID
```

The script:

1. Keeps the current Cloud Run identity, Meta secrets, `REPORT_API_TOKEN`, service URL, and `LIVE_CAPTURE_SINCE`.
2. Creates Secret Manager secret `d3b-wa-ingest-api-token` if it does not exist. The value is random and is not printed.
3. Grants the receiver's runtime service account `roles/secretmanager.secretAccessor` on that secret.
4. Deploys `whatsapp_webhook` and mounts the secret as `INGEST_API_TOKEN`.
5. Checks `/api/live-contacts` with the existing report token, checks that `/api/ingest-events` rejects a missing token, and posts an empty event list. The empty check does not create activity.

The Cloud Shell identity needs permission to deploy Cloud Run from source, create a secret, and set that secret's IAM policy. Secret Manager is already used by `d3b-wa-report-api-token`.

Copy the ingest token to the assistant machine once. Run this in Cloud Shell only while setting that environment, and do not commit or paste the value into the repo:

```bash
gcloud secrets versions access latest --secret=d3b-wa-ingest-api-token --project=YOUR_PROJECT_ID
```

Set it as `INGEST_API_TOKEN` on the assistant machine. Rotate it by adding a new secret version and running the deploy command again. `REPORT_API_TOKEN` is a different secret (`d3b-wa-report-api-token`) and must stay the dashboard read credential. It is not accepted by the ingest endpoint.

After the first real file is pushed, open the dashboard. The live section refreshes about every 60 seconds while it is open. Activity is in Firestore even if the dashboard is closed. No Curve data is written.

## Checks

```bash
python3 -m unittest discover -s tests -v
python3 -m unittest discover -s whatsapp_webhook/tests -v
```
