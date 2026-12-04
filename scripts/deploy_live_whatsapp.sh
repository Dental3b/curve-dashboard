#!/usr/bin/env bash
# Update the existing receiver, keeping its identity, secrets, URL and capture boundary.
set -euo pipefail
D3B_PROJECT="${1:?Usage: bash scripts/deploy_live_whatsapp.sh PROJECT_ID}"
D3B_REGION="${D3B_REGION:-us-east1}"
D3B_SERVICE="d3b-whatsapp-webhook"
D3B_INGEST_SECRET="d3b-wa-ingest-api-token"
D3B_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
D3B_CONFIG="$(mktemp)"
trap 'rm -f "$D3B_CONFIG"' EXIT

gcloud run services describe "$D3B_SERVICE" --project="$D3B_PROJECT" --region="$D3B_REGION" --format=json > "$D3B_CONFIG"
D3B_CAPTURE_SINCE="$(python3 - "$D3B_CONFIG" <<'PY'
import json, sys
from datetime import datetime, timezone
service = json.load(open(sys.argv[1]))
env = {e['name']: e for e in service['spec']['template']['spec']['containers'][0].get('env', [])}
for key in ['META_APP_SECRET', 'META_VERIFY_TOKEN', 'CONTACT_HASH_KEY', 'REPORT_API_TOKEN', 'META_PHONE_NUMBER_ID']:
    if key not in env:
        raise SystemExit('Missing receiver configuration: ' + key)
print(env.get('LIVE_CAPTURE_SINCE', {}).get('value') or datetime.now(timezone.utc).isoformat())
PY
)"

# Separate from REPORT_API_TOKEN so the dashboard credential cannot write activity.
if ! gcloud secrets describe "$D3B_INGEST_SECRET" --project="$D3B_PROJECT" >/dev/null 2>&1; then
  openssl rand -base64 32 | tr -d '\n' | gcloud secrets create "$D3B_INGEST_SECRET" \
    --data-file=- --replication-policy=automatic --project="$D3B_PROJECT" --quiet
  echo "Created Secret Manager secret ${D3B_INGEST_SECRET}. The value was not printed."
fi

D3B_RUNTIME_SA="$(python3 - "$D3B_CONFIG" "$D3B_PROJECT" <<'PY'
import json, subprocess, sys
service = json.load(open(sys.argv[1]))
project = sys.argv[2]
account = (service.get('spec') or {}).get('template', {}).get('spec', {}).get('serviceAccountName') or ''
if '@' in account:
    print(account)
    raise SystemExit
number = subprocess.check_output(
    ['gcloud', 'projects', 'describe', project, '--format=value(projectNumber)'], text=True).strip()
if not number:
    raise SystemExit('Could not resolve the receiver service account.')
print(f'{number}-compute@developer.gserviceaccount.com')
PY
)"
echo "Receiver service account: ${D3B_RUNTIME_SA}"
gcloud secrets add-iam-policy-binding "$D3B_INGEST_SECRET" \
  --project="$D3B_PROJECT" \
  --member="serviceAccount:${D3B_RUNTIME_SA}" \
  --role="roles/secretmanager.secretAccessor" \
  --quiet >/dev/null
echo "Granted the receiver access to ${D3B_INGEST_SECRET}."

gcloud run deploy "$D3B_SERVICE" --project="$D3B_PROJECT" --region="$D3B_REGION" \
  --source="$D3B_ROOT/whatsapp_webhook" \
  --update-env-vars="LIVE_CAPTURE_SINCE=$D3B_CAPTURE_SINCE" \
  --update-secrets="INGEST_API_TOKEN=${D3B_INGEST_SECRET}:latest" --quiet

D3B_URL="$(gcloud run services describe "$D3B_SERVICE" --project="$D3B_PROJECT" --region="$D3B_REGION" --format='value(status.url)')"
python3 - "$D3B_PROJECT" "$D3B_URL" <<'PY'
import json, subprocess, sys, urllib.error, urllib.request, urllib.parse
from datetime import datetime
from zoneinfo import ZoneInfo
project, url = sys.argv[1:]
parsed = urllib.parse.urlsplit(url)
if parsed.scheme != 'https' or not (parsed.hostname or '').endswith('.run.app'):
    raise SystemExit('Unexpected receiver URL; verification stopped.')

def access_secret(name):
    return subprocess.check_output(['gcloud', 'secrets', 'versions', 'access', 'latest',
        '--secret=' + name, '--project=' + project], text=True).strip()

token = access_secret('d3b-wa-report-api-token')
today = datetime.now(ZoneInfo('America/New_York')).date().isoformat()
request = urllib.request.Request(url + '/api/live-contacts', method='POST',
    data=json.dumps({'start':today, 'end':today, 'patients':[]}).encode(),
    headers={'Authorization':'Bearer ' + token, 'Content-Type':'application/json'})
with urllib.request.urlopen(request, timeout=45) as response:
    data = json.load(response)
print('LIVE CHECK PASSED')
print('Capture since:', data['capture_since'])
print('People observed today:', len(data['contacts']))

bare = urllib.request.Request(url + '/api/ingest-events', data=b'{"events":[]}', method='POST',
    headers={'Content-Type':'application/json'})
try:
    urllib.request.urlopen(bare, timeout=45)
    raise SystemExit('Ingest endpoint accepted a request without a token.')
except urllib.error.HTTPError as error:
    if error.code != 401:
        raise SystemExit('Ingest endpoint without a token returned %s, expected 401.' % error.code)
ingest_token = access_secret('d3b-wa-ingest-api-token')
authed = urllib.request.Request(url + '/api/ingest-events', data=b'{"events":[]}', method='POST',
    headers={'Authorization':'Bearer ' + ingest_token, 'Content-Type':'application/json'})
with urllib.request.urlopen(authed, timeout=45) as response:
    ingest = json.load(response)
if ingest.get('accepted') != 0 or ingest.get('received') != 0 or ingest.get('duplicate') != 0:
    raise SystemExit('Empty ingest check wrote activity.')
print('INGEST CHECK PASSED')
print('received=0 accepted=0 duplicate=0 skipped_before_capture=' + str(ingest.get('skipped_before_capture')))
print('Refresh the dashboard. No further daily command is required.')
PY
