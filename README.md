# Video Scheduler - v0.2 (website + engine)

Schedule a video stored in Cloudflare R2 and have it uploaded to YouTube automatically at the chosen time.

**What you can do on the site:** register and log in, add products with several photos, upload videos and preview them,
schedule a video (title, description, tags, visibility, thumbnail from a product photo, date and time),
see a live countdown, and edit, cancel, retry or remove posts. "Connect YouTube" uses Google OAuth.
**Online:** a free hosting setup (GitHub + Render + Neon + Backblaze B2) is included. See *Put it online*.

## How it works

**Time count.** A scheduled time is saved once, in UTC (`publish_at`). You enter and see it in your local zone (`TIME_ZONE`).
Two separate things use it:
- The countdown on the dashboard runs in your browser and is display only. It is corrected against the server clock, so a wrong PC clock does not matter.
- The real trigger is `python manage.py run_scheduler`. Every 20 s it asks the database for posts that are due and not yet started. Jobs live in the database, so restarting the worker loses nothing.

**R2 -> YouTube.** YouTube's API takes the file bytes, not a link. When a post is due, the worker downloads the video from R2 to a temp file,
sends it to YouTube with a resumable chunked upload, then saves the YouTube video ID and link. Temp files are deleted afterwards.
The compute is your own PC, so nothing to pay for. Your internet upload speed is the bottleneck.

## Setup

```
python -m venv .venv
.venv\Scripts\activate            # Windows      (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
copy .env.example .env            # Windows      (macOS/Linux: cp .env.example .env)
python manage.py migrate
python manage.py createsuperuser
```
Fill in `.env` (below), then run two terminals with the venv active:
```
python manage.py runserver            # the website
python manage.py run_scheduler        # the worker that publishes
```
Open the site as **http://localhost:8000** (not 127.0.0.1): Google checks that the address matches exactly.

### Google Cloud (you do this once)
1. Create a project at console.cloud.google.com and enable **YouTube Data API v3**.
2. Configure the OAuth consent screen: user type External, leave it in **Testing**, add your Google account under **Test users**. If asked for scopes, add `youtube.upload` and `youtube.readonly`.
3. Create credentials -> **OAuth client ID** -> type **Web application**, authorized redirect URI exactly `http://localhost:8000/youtube/callback/`.
4. Copy the client ID and secret into `.env`.

### Cloudflare R2 (you do this once)
1. Create an R2 bucket.
2. Create an R2 API token with **Object Read & Write** on that bucket.
3. Put the Account ID, Access Key ID, Secret and bucket name in `.env`.

Using Backblaze B2 instead (free, no R2 needed)? See step 3 of *Put it online* and use the same values in `.env`.

### Encryption key
`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` -> paste into `FERNET_KEY`.

## First test (use a 10-second clip)
1. Open http://localhost:8000/register/ and create an account, then click **Connect YouTube**.
2. **Products** -> add a product with a few photos (optional, but good for thumbnails).
3. **Videos** -> upload a short clip. It goes through the website to R2, so you do not need any CORS setting.
4. **Schedule** -> choose the video, set a time about 2 minutes ahead, and save.
5. Make sure `python manage.py run_scheduler` is running. Watch the dashboard count down. At zero the worker uploads; the row then shows **Watch on YouTube**.

If a post fails, fix the cause, then press **Retry** on its row.
Without R2 keys in `.env` every page still opens, but photo and video uploads will show a storage error.
`python manage.py r2_upload` and the `/admin` pages still work if you prefer them.

## Put it online (free, everything in the browser)

You need free accounts on GitHub, Render, Neon, Backblaze, Google Cloud and UptimeRobot. Nothing is installed on your PC.

1. **GitHub.** Create a new public repository. Choose *uploading an existing file* and drag in everything inside the unzipped `videosched` folder (including `.github`), then commit. Open the repository's **Actions** tab: the tests run by themselves, and a green tick means they passed.
2. **Neon.** Create a project and copy its **connection string** (it starts with `postgresql://`). That is `DATABASE_URL`.
3. **Backblaze B2.** Create a **private** bucket. Under *App Keys* add a new application key limited to that bucket and copy the keyID and applicationKey straight away (the key is shown once). On the bucket page copy the **Endpoint**, for example `s3.us-west-004.backblazeb2.com`. The region is its middle part, `us-west-004`. You will enter:
   `STORAGE_ENDPOINT_URL` = `https://` + the endpoint, `STORAGE_REGION` = the region, `STORAGE_ACCESS_KEY_ID` = the keyID, `STORAGE_SECRET_ACCESS_KEY` = the applicationKey, `STORAGE_BUCKET` = the bucket name.
4. **Render.** *New* -> *Blueprint* -> choose your repository. Fill in the values it asks for (type `later` for the two Google ones). Wait until it says **Live**. Your address is at the top, like `https://videosched.onrender.com`.
5. **Google Cloud.** Do the *Google Cloud* steps above, but use the redirect URI `https://YOUR-ADDRESS/youtube/callback/` and add every Google account that will connect YouTube under **Test users**. Then in Render open *Environment*, replace `later` with the real client ID and secret, and save. Render redeploys.
6. **UptimeRobot.** Add an HTTP(s) monitor for `https://YOUR-ADDRESS/healthz` that checks every 5 minutes. This keeps the free site awake, and while it is awake the site publishes your videos itself.
7. **Test.** Register, click **Connect YouTube**, upload a 10-second clip under **Videos**, schedule it 2-3 minutes ahead and watch the dashboard.

Good to know online:
- Videos are limited to 50 MB there (`MAX_VIDEO_MB`). Publishing starts within about 30 seconds of the chosen time while the site is awake.
- If the site restarts during an upload, that post is retried after 20 minutes.
- Neon's free plan has limited compute hours. Pause the UptimeRobot monitor when you are not demoing.
- To use Cloudflare R2 instead, put the R2 keys into the `STORAGE_*` values, leave `STORAGE_ENDPOINT_URL` and `STORAGE_REGION` empty, and add `R2_ACCOUNT_ID`.

## Things that will surprise you
- Google's rule: new API projects that haven't passed its compliance audit can only upload **private** videos. The dashboard shows the visibility YouTube actually reports.
- While the OAuth app is in Testing, authorization expires after 7 days. The dashboard then shows **Reconnect YouTube**. Reconnect before your demo.
- The upload starts at the scheduled time, so the video appears when the upload finishes, a few minutes later for big files.
- Your PC and the worker must be running at publish time. Run only one worker (SQLite).

## Tests
`python manage.py test` runs about 55 offline tests (Google and R2 are mocked, no accounts needed).
