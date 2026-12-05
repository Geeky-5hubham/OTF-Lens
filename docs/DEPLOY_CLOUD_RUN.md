# Hosting OTF Lens on Google Cloud Run (+ Neon Postgres)

This runs OTF Lens 24/7 at a public HTTPS URL without any personal computer being on.
Every push to `main` on GitHub rebuilds and redeploys it automatically.

| Piece | Service | Cost |
|---|---|---|
| App (UI + API in one container, root [`Dockerfile`](../Dockerfile)) | Google Cloud Run, `us-central1` | $0 within the monthly free tier (about 50 active hours at 1 vCPU / 2 GiB); idle time is free. Beyond that roughly $0.08 per active hour. Image storage: a few cents/month. |
| Database (users, connections, investigations) | Neon Postgres, Free plan | $0, no card. Survives restarts and redeploys. |

Users sign in with accounts an administrator creates, and each user adds **their own** AWS keys
in **Connections** (stored encrypted in the database; the API never returns them).

---

## 1. Create the database (Neon) — 3 minutes

1. Sign up at <https://neon.com> (you can use "Continue with GitHub").
2. Create a project: any name (e.g. `otflens`), Postgres 16+, region **AWS US East** (closest to `us-central1`).
3. On the project dashboard click **Connect**, keep the defaults, and copy the connection string.
   It looks like `postgresql://USER:PASSWORD@ep-xxxx.us-east-2.aws.neon.tech/neondb?sslmode=require`.
   Paste it as-is later — OTF Lens converts it to its Postgres driver automatically.

## 2. Prepare two secrets on your computer

Run in PowerShell and keep the output somewhere safe (a password manager):

```powershell
python -c "import secrets; print('OTFLENS_SECRET_KEY=' + secrets.token_urlsafe(48)); print('OTFLENS_BOOTSTRAP_ADMIN_PASSWORD=' + secrets.token_urlsafe(18))"
```

* `OTFLENS_SECRET_KEY` signs sessions **and encrypts stored AWS keys**. Never change it after the first
  deploy, or every saved connection secret becomes unreadable.
* `OTFLENS_BOOTSTRAP_ADMIN_PASSWORD` is the password of the first account, `admin`.

## 3. Google Cloud project — 5 minutes

1. Go to <https://console.cloud.google.com>, sign in, and accept the free trial / create a billing account
   (a card is required by Google even for free-tier usage).
2. Create a project, e.g. `otf-lens`.
3. **Billing → Budgets & alerts → Create budget**: amount `$5`, alerts at 50/90/100 %. This e-mails you
   long before any real spend.

## 4. Create the Cloud Run service from GitHub — 5 minutes + first build

1. Open <https://console.cloud.google.com/run>, click **Connect repository**
   (enable the Cloud Build / Artifact Registry / Cloud Run APIs when asked).
2. Choose **Cloud Build → Set up with Cloud Build**.
3. Repository provider **GitHub** → **Authenticate** → install the Cloud Build app on
   `Geeky-5hubham/OTF-Lens` → select it → **Next**.
4. Build configuration: Branch `^main$`, Build type **Dockerfile**, Source location `/Dockerfile` → **Save**.
5. Back on *Create service*, set:

   | Setting | Value |
   |---|---|
   | Service name | `otflens` |
   | Region | `us-central1` (free-tier pricing) |
   | Authentication | **Allow public access** (the app has its own sign-in) |
   | Billing | **Request-based** |
   | Service scaling | Minimum instances `0`, Maximum instances `1` |
   | Ingress | All |
   | *Containers → Settings*: Container port | `8080` |
   | Memory / CPU | `2 GiB` / `1` |
   | Request timeout | `300` seconds |
   | Startup CPU boost | On |

6. *Containers → Variables & secrets* → add three environment variables:

   | Name | Value |
   |---|---|
   | `OTFLENS_DATABASE_URL` | the Neon connection string from step 1 |
   | `OTFLENS_SECRET_KEY` | from step 2 |
   | `OTFLENS_BOOTSTRAP_ADMIN_PASSWORD` | from step 2 |

   (Optional, stricter: store them in Secret Manager and use **Reference a secret** instead.)

7. Click **Create**. The first build takes about 8–12 minutes. When it finishes, the service page shows
   the URL, e.g. `https://otflens-123456789012.us-central1.run.app`. Share that URL.

**Maximum instances must stay `1`:** background jobs and rate limits are tracked in the server's memory.

## 5. First sign-in and adding people

1. Open the URL, sign in as `admin` with the bootstrap password.
2. **Administration → Users**: create an account (and role) for each teammate.
3. Each user: **Connections → New** → Glue or S3 → credential source **static** → their own access key /
   secret (and session token if temporary) → **Test** → save. Connections are private to their owner.

## Updating

Push (or merge a PR) to `main`. Cloud Build rebuilds and Cloud Run switches to the new version
with no downtime. Data in Neon is kept. The GitHub workflow
[`cloud-run-image.yml`](../.github/workflows/cloud-run-image.yml) builds the same image and smoke-tests it
against Postgres on every change, so a broken image is visible on GitHub first.

## Good to know

* **Cold start:** after ~15 idle minutes the container stops; the next visit takes ~10–20 s to load.
  Neon also sleeps after 5 minutes and wakes in about a second.
* **Image storage:** each deploy stores an image. In **Artifact Registry → cloud-run-source-deploy →
  Cleanup policies**, add "keep most recent versions: 2" to stay within the free 0.5 GB.
* **Assistant language model (optional):** set the same `OTFLENS_LLM_*` variables you use locally as
  Cloud Run variables/secrets. Without them the rule-based assistant is used.
* **Security:** the URL is on the public Internet. Use strong passwords, do not create shared accounts,
  and give users the least-privilege AWS keys they need (read-only Glue + S3 `GetObject`/`ListBucket`).
  Private / internal endpoints are blocked by default (`OTFLENS_ALLOW_PRIVATE_ENDPOINTS=false`).
  `/metrics` is disabled in this image.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Revision fails: `OTFLENS_DATABASE_URL is required` | Add the variable (step 4.6) and deploy a new revision. |
| Revision fails: `OTFLENS_SECRET_KEY must be set` | Add the variable. |
| `readyz` shows database error | Re-copy the Neon string; it must include `sslmode=require`. |
| Can't sign in as admin | The bootstrap password is only used when the `admin` user is first created. Reset it in Neon's SQL editor by deleting the `admin` row from `users`, then redeploy, or ask another admin. |
| Container exits with "Memory limit exceeded" | Raise memory to 4 GiB (Edit & deploy new revision). |
| Logs | Cloud Run → `otflens` → **Logs**. |
