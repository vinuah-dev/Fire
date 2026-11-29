# SAFEX Responder on Google Cloud

What runs where:

| Piece | Google service | Job |
|---|---|---|
| Edge laptop (`python run.py`) | — | detection, approval, local alarm, offline outbox |
| Incident stream | **Pub/Sub** `safex-incidents` | edge → cloud, queued while offline |
| Responder app (`cloud/`) | **Cloud Run** | phone web app: incidents, map, floor plan, ack |
| Incident + volunteer state | **Firestore** | survives restarts, shared across instances |
| Push alerts | **Firebase Cloud Messaging** | edge sends to topic `safex-responders` |
| Map + ETA | **Maps JavaScript API**, **Routes API** | site, live volunteers, drive time |
| Acks + receipts back to site | **Pub/Sub** `safex-acks` → `safex-acks-edge` | closes detect→responder latency |
| Snapshot hosting | **Cloud Storage** (private, signed URLs) | image for Twilio / responder app |
| AI check + Copilot | **Gemini API** | false-alarm second opinion |

Region below is `asia-south1` (Mumbai); change it if you like.

## 1. Project and APIs
```bash
gcloud config set project YOUR_PROJECT
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com pubsub.googleapis.com firestore.googleapis.com storage.googleapis.com fcm.googleapis.com routes.googleapis.com maps-backend.googleapis.com
gcloud firestore databases create --location=asia-south1
```

## 2. Pub/Sub and storage
```bash
gcloud pubsub topics create safex-incidents
gcloud pubsub topics create safex-acks
gcloud pubsub subscriptions create safex-acks-edge --topic=safex-acks --ack-deadline=30
gcloud storage buckets create gs://YOUR_PROJECT-safex-snaps --location=asia-south1 --uniform-bucket-level-access
```

## 3. Edge service account (the laptop)
```bash
gcloud iam service-accounts create safex-edge
SA=safex-edge@YOUR_PROJECT.iam.gserviceaccount.com
gcloud pubsub topics add-iam-policy-binding safex-incidents --member=serviceAccount:$SA --role=roles/pubsub.publisher
gcloud pubsub subscriptions add-iam-policy-binding safex-acks-edge --member=serviceAccount:$SA --role=roles/pubsub.subscriber
gcloud storage buckets add-iam-policy-binding gs://YOUR_PROJECT-safex-snaps --member=serviceAccount:$SA --role=roles/storage.objectAdmin
gcloud projects add-iam-policy-binding YOUR_PROJECT --member=serviceAccount:$SA --role=roles/firebasecloudmessaging.admin
gcloud iam service-accounts keys create safex-edge-service-account.json --iam-account=$SA
```
Keep the JSON out of git (`.gitignore` already covers `*service-account*.json`).

## 4. Firebase + Maps keys (console)
- Firebase console → add Firebase to the same project → add a **Web app** → copy its config JSON.
- Cloud Messaging → **Web Push certificates** → generate key pair → that is `FIREBASE_VAPID_KEY`.
- Google Cloud console → Credentials → two API keys:
  - browser key: *Maps JavaScript API* only, HTTP-referrer restricted to the Cloud Run URL;
  - server key: *Routes API* only.

## 5. Deploy the responder app
```bash
cp cloud/env.example.yaml cloud/env.yaml   # fill it in
gcloud run deploy safex-responder --source cloud --region asia-south1 --allow-unauthenticated --env-vars-file cloud/env.yaml
```
Then set `SERVICE_URL` in `env.yaml` to the printed URL and deploy again. The
Cloud Run runtime service account needs `roles/datastore.user`,
`roles/pubsub.publisher` on `safex-acks` and `roles/firebasecloudmessaging.admin`.

Push incidents to it:
```bash
gcloud pubsub subscriptions create safex-incidents-push --topic=safex-incidents --push-endpoint="https://SERVICE_URL/pubsub/push?token=PUSH_TOKEN"
```

## 6. Edge `.env`
```
GCP_PROJECT=YOUR_PROJECT
GOOGLE_APPLICATION_CREDENTIALS=D:\codin\Fire-main\safex-edge-service-account.json
SAFEX_PUBSUB_TOPIC=safex-incidents
SAFEX_PUBSUB_ACK_SUB=safex-acks-edge
SAFEX_FCM_TOPIC=safex-responders
SAFEX_GCS_BUCKET=YOUR_PROJECT-safex-snaps
SAFEX_RESPONDER_URL=https://SERVICE_URL
SAFEX_SITE_LAT=..
SAFEX_SITE_LNG=..
```
Restart `python run.py`; the Emergency Dispatch card lights up each configured
service. Check the cloud side at `https://SERVICE_URL/healthz`.

## Run locally (no Google account needed)
```bash
pip install -r cloud/requirements.txt
python cloud/main.py      # http://localhost:8080, in-memory store
```

## Known limits
- The app is public unless `RESPONDER_PIN` is set; a PIN is a demo-grade gate, not auth.
- Without Firestore, state is per-instance memory — fine locally, wrong on Cloud Run.
- FCM web push needs HTTPS (Cloud Run gives it) and a browser that supports it
  (iOS only for an installed home-screen web app).
