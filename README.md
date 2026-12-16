# drama-api

Live data for the Drama app, served by GitHub Pages:

| File | URL |
|---|---|
| App config (ads, unlock, VIP, coins, content) | https://bubivideocall.github.io/drama-api/app_config.json |
| Video list (source A — DigitalOcean mp4s) | https://bubivideocall.github.io/drama-api/video_list.csv |
| Posters | https://bubivideocall.github.io/drama-api/posters.csv |
| Drama catalog (source B — HuntShorts, HLS) | https://bubivideocall.github.io/drama-api/dramas.json |

Edit a file, commit and push: the app picks up the change on its next launch (GitHub Pages caches for up to ~10 minutes).

## Second content source: HuntShorts (`dramas.json`)

The app uses **two** catalog sources so there is always a fallback and far more
content. Source A is the `video_list.csv` above. Source B is this `dramas.json`,
mirrored from the HuntShorts SDK catalog (appid `95981463`) by
[`huntshorts_crawler.py`](huntshorts_crawler.py).

`dramas.json` is already in the app's catalog shape, so the app loads it directly:

```json
[{ "id": "hs-84585648", "title": "Falling For My Rival",
   "updated": "...", "poster": "https://.../cover.webp",
   "episodes": [ {"240p": "https://...m3u8", "480p": "https://...m3u8", "720p": "https://...m3u8"} ] }]
```

Each episode's URL is an adaptive **HLS** master (360/540/720 in one). The DRM is
Tencent "SimpleAES" — plain `AES-128` HLS whose key is a public GET, so
`video_player` (ExoPlayer / AVPlayer) plays it with no extra SDK.

### Important: the URLs expire (~10-12 days)

The HLS `playInfoUrl` carries a signed, time-limited token. A committed
`dramas.json` therefore goes stale in ~10-12 days. The
[`refresh-huntshorts`](.github/workflows/refresh-huntshorts.yml) GitHub Action
re-crawls every 3 days and commits a fresh `dramas.json` automatically, so the
URLs never expire in practice. You can also run it by hand from the **Actions** tab.

### Credentials (GitHub Secrets)

The crawler needs no private key — it replays captured request signatures and
only varies the page number and `vid` (the server does not bind the signature to
those). Add these repo **Secrets** (Settings → Secrets and variables → Actions):

| Secret | From |
|---|---|
| `HS_UID` | the `uid` header |
| `HS_LIST_SIG` `HS_LIST_NONCE` `HS_LIST_TS` `HS_LIST_TOKEN` | a `getDefaultDramasList` request with `size=12, sortType=4, dataType=1` |
| `HS_EP_SIG` `HS_EP_NONCE` `HS_EP_TS` `HS_EP_TOKEN` | a `getDefaultDramasList` request with `size=1, sortType=1, dataType=0` (the `vid` request) |
| `HS_CAT_*` | *(optional)* a `getCategoryList` request |

If `dramas.json` stops updating, the `token` has rotated: recapture one list and
one episode request from the app and update the secrets. For local runs, copy
`huntshorts_creds.example.json` to `huntshorts_creds.json` (git-ignored) and run
`python huntshorts_crawler.py`.
