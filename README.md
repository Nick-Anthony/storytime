# Story Time

A simple audiobook request site for the family. Requested books are fetched through TorBox and stored on your server, with an alert once a month about how much space is left.

1. She searches for a title or author on the Story Time site.
2. Story Time searches **AudiobookBay** (built in) and any indexers you add to Prowlarr, then asks TorBox which results are already cached. **By default only cached books are shown**, so whatever she picks is ready in minutes.
3. Each result gets a cover image and a clean title and author, from Apple Books (or Open Library if Apple has no match).
4. When she taps **Get this book**, the book is added to your TorBox account and downloaded from there into an `Author/Title` folder in the library. If your disk is nearly full, Story Time adds links to the book on TorBox instead (its WebDAV is mounted by rclone), and it streams from there.
5. Story Time triggers an Audiobookshelf scan, then a quick match against Audible for the cover, title, author and narrator. Audiobookshelf only ever sees the library folder, not the rest of your TorBox account (Stremio, movies, music).
6. The book shows up in **AudioBooth** on her iPhone. She can stream it or download it for offline listening, and her place is saved on the server.

```
iPhone ─ Safari ─► Cloudflare ─► storytime:8080 ─► storytime-prowlarr ─► indexers (via flaresolverr)
                                      ├─► TorBox API: cached check, add to account, download
                                      │        └─► library/Author/Title ─► storytime-abs
                                      └─► rescan + match in Audiobookshelf

TorBox WebDAV ─► storytime-rclone mount /mnt/torbox (read-only, 5 GB / 3-day cache)
                     └─► links in library/Author/Title, for books that didn't fit
iPhone ─ AudioBooth ─► Cloudflare ─► storytime-abs:80 ◄───────────────────────────────────┘
```

**Every few hours (6 by default), Story Time checks that every book she has requested is still in your TorBox account.** If TorBox has dropped one, Story Time adds it back. The same torrent comes back under the same folder name, so Audiobookshelf keeps her listening position.

## Storage

Books are stored in `APPDATA_DIR/library` (`/home/nick/storytime/library`), usually 0.3 to 1 GB each.

- **Monthly alert:** on the 1st at 9am (`STORAGE_REPORT_DAY`), you get an ntfy alert with the free space, how many books are stored, roughly how many more fit, and the biggest ones. The first one comes soon after you deploy this version.
- **Nearly full:** Story Time always leaves 10 GB free (`MIN_FREE_GB`). A book that doesn't fit streams from TorBox instead, and you get an alert.
- **To free up space,** delete a book's audio files on the server, for example `sudo rm -r "/home/nick/storytime/library/Author/Title"`. If it was requested through Story Time, it comes back within a few hours as links to TorBox, taking no space, and her place is kept. Books you copied there yourself are gone for good.
- **To store nothing here,** set `DOWNLOAD_BOOKS=false`. New books then only stream from TorBox.
- Books requested before this version stay as links to TorBox.

## What you need

- A Linux Docker host running Portainer. The rclone mount uses FUSE, so Docker Desktop on Windows or macOS won't work.
- The external Docker network **`homelab`**, which your Cloudflare tunnel (`cloudflared`) is also on. Every container in this stack joins it.
- A TorBox plan that includes WebDAV. In TorBox's integration settings, make sure **WebDAV flatten is off**, so each download stays in its own folder.

## Deploy in Portainer

1. **Add the stack:** Portainer → **Stacks → Add stack → Repository**.
   - Name: `storytime`.
   - Repository URL: `https://github.com/Nick-Anthony/storytime`.
   - The repo is private, so turn on **Authentication**. Use your GitHub username, and as the password a [fine-grained personal access token](https://github.com/settings/personal-access-tokens/new) with read-only *Contents* access to this repo.
   - Compose path: `docker-compose.yml`.
2. **Environment variables:** click **Advanced mode** and paste the contents of [`.env.example`](.env.example). For the first deploy, only `TORBOX_API_KEY` must be filled in. That's enough for real searches, because AudiobookBay is built in. Check `APPDATA_DIR`, which defaults to `/home/nick/storytime`.
3. Click **Deploy the stack**. Portainer builds the Story Time image from the repo and starts everything. The site opens at `http://<minilab>:8080` (in demo mode until `TORBOX_API_KEY` is set).
4. **Check the TorBox mount:** run `ls /mnt/torbox/live` on the host. You should see your TorBox downloads. If not, check the `storytime-rclone` container logs.

## Set up Prowlarr (`http://<minilab>:9696`), optional

AudiobookBay is built into Story Time, because Prowlarr no longer includes it. Prowlarr is only needed for **extra** sources, such as Knaben, The Pirate Bay or 1337x. Skip this section if AudiobookBay finds enough.


1. Settings → Indexers → add a **FlareSolverr** proxy with host `http://storytime-flaresolverr:8191` and tag `flare`.
2. Indexers → Add Indexer → add extra sources, for example **Knaben** (turn on *Prefer Magnet URL*). Give the tag `flare` to any that sit behind Cloudflare.
   - General sites don't always file audiobooks under *Audio/Audiobook*. If their results show in Prowlarr but not on the site, clear `PROWLARR_CATEGORIES`.
3. To check it works, search something in Prowlarr's own Search page with the category set to *Audio/Audiobook*.
4. Settings → General → copy the **API key** into `PROWLARR_API_KEY`.
5. Settings → General → **Allowed Hosts** (if Prowlarr asks for it): include `storytime-prowlarr`, then restart the container.

## Set up Audiobookshelf (`http://<minilab>:13378`)

1. Create the admin account.
2. Add a Library of type **Books** with the folder **`/audiobooks`**. That's Story Time's library folder (`APPDATA_DIR/library` on the host): links to requested books only.
3. In the library's settings, turn **off** the folder watcher. Story Time triggers scans itself.
4. Settings → Users → create a **non-admin user for your mom**, so her listening progress is her own.
5. Copy your admin user's **API token**, and the **library id**: the long id in the address bar after `/library/` when the library is open.

## Finish the settings

In Portainer, open the stack. Under **Environment variables**, fill in `ABS_TOKEN` and `ABS_LIBRARY_ID` (and `PROWLARR_API_KEY` if you set up Prowlarr), then click **Update the stack**.

## Cloudflare tunnel

In Cloudflare Zero Trust → **Networks → Tunnels** → your tunnel → **Public hostnames**, add:

| Hostname | Service | Used by |
|---|---|---|
| `books.yourdomain.com` | `http://storytime:8080` | the request site, in Safari |
| `listen.yourdomain.com` | `http://storytime-abs:80` | AudioBooth |

`cloudflared` reaches these by container name because it's on the same `homelab` network. **Never add Prowlarr** to the tunnel. Then set `PUBLIC_URL=https://books.yourdomain.com` in the stack's environment variables.

## Google sign-in

Only the Google accounts listed in `ALLOWED_EMAILS` can get in. Removing someone from that list signs them out on their next visit.

1. Go to https://console.cloud.google.com, create a project, and open **APIs & Services → OAuth consent screen**:
   - User type: **External**. Fill in the app name and your email.
   - Under *Audience*, either publish the app, or leave it in testing and add each allowed email as a test user.
   - Scopes: the default `openid`, `email` and `profile` are enough. Google doesn't need to verify the app for these.
2. **Credentials → Create credentials → OAuth client ID → Web application.**
   - Authorized redirect URI: `https://books.yourdomain.com/auth/google/callback`. This must be your `PUBLIC_URL` followed by `/auth/google/callback`.
3. In the stack's environment variables, set `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `ALLOWED_EMAILS` (for example `mom@gmail.com,you@gmail.com`). Then update the stack.

She taps **Sign in with Google** once on her phone, and stays signed in for a year.

Audiobookshelf has its own Google login too, if you want her to use the same account in AudioBooth. In its web UI, go to **Settings → Authentication → OpenID Connect**, with issuer `https://accounts.google.com`. That page lists the redirect URIs it needs; add them to the same Google client.

## Her phone

- **Listening:** install **AudioBooth** from the App Store (free, iOS 17 or later). Add the server `https://listen.yourdomain.com` and sign in as her Audiobookshelf user. Her books appear with their covers. She can stream them or download them for offline listening, it saves her place, and it works with CarPlay.
- **Requesting:** open `https://books.yourdomain.com` in Safari, then tap Share → **Add to Home Screen**. It then opens like an app.

## Alerts and book requests (ntfy)

Story Time can send alerts to your phone through [ntfy](https://ntfy.sh), a free push-notification app.

1. Install **ntfy** on your phone (App Store or Play Store).
2. Subscribe to a topic with a long, random name, for example `storytime-8f3k2m9q7x`. Anyone who knows the name can read the alerts, so don't use something guessable.
3. Set `NTFY_TOPIC` to the same name in Portainer, and make sure `PUBLIC_URL` is set. Then redeploy.

You'll get an alert when:
- **She asks for a book that isn't cached on TorBox.** Instead of "not ready", she sees an **Ask for it** button. The alert opens a page with **Add to TorBox** (starts a real download; it appears in her library by itself when it finishes) and **Not available**. You can also just add the book in TorBox yourself: Story Time checks every 30 minutes and picks it up. If it becomes cached on its own, it's fetched automatically.
- **A request fails**, with the reason.
- **Something breaks:** the TorBox mount, TorBox itself, Audiobookshelf, AudiobookBay or Prowlarr. One alert when it breaks, one when it's working again. Checked every 10 minutes. AudiobookBay is the exception: it's only loaded every 6 hours if nobody has searched, and hourly while it's failing, so it can take a few hours to hear about.
- **Once a month:** how much storage is left (see Storage).
- **A book doesn't fit** on the server and will stream from TorBox instead.
- **A backup fails**, if you turn backups on.

Without `NTFY_TOPIC`, requests still go on the wishlist, but you only see them in `docker logs storytime`.

## Backups

**Off by default.** To turn them on, set `BACKUP_ENABLED=true` and redeploy. Without them, a dead disk means losing her listening progress and the request list (books requested through Story Time are still on TorBox).

When on: every night at 3am (`BACKUP_HOUR`, in `TZ`), Story Time saves the whole app-data folder to `BACKUP_DIR` as `storytime-YYYY-MM-DD-HHMM.tar.gz`, keeping the newest 14 (`BACKUP_KEEP`). That covers her listening progress, bookmarks and users (Audiobookshelf), the request list and library links (Story Time) and Prowlarr's setup. Audiobook files aren't included.

- Databases are copied safely while running, so there's no need to stop anything.
- Put `BACKUP_DIR` on another disk (a NAS share or USB drive) if you can, so a dead disk doesn't take the backups with it.
- **To restore:** stop the stack in Portainer, then on the host:
  ```
  sudo tar -xzf /home/nick/storytime-backups/storytime-2026-12-14-0300.tar.gz -C /home/nick/storytime
  ```
  and start the stack again.

## AudiobookBay through Proton VPN

AudiobookBay blocks home IPs that load too many of its pages. To keep searching while blocked (or to avoid it), Story Time can send **only** its AudiobookBay traffic through Proton VPN, using the `storytime-vpn` container (gluetun). TorBox, Prowlarr, Audiobookshelf and everything else on your network stay on your normal connection. If the VPN drops, its kill switch blocks the traffic rather than falling back to your home IP.

1. Sign in at **account.protonvpn.com** → **Downloads** → **WireGuard configuration**.
2. Give it a name (`storytime`), platform **Router** or **GNU/Linux**, leave **NAT-PMP** and **VPN Accelerator** at their defaults, pick any server, and click **Create**.
3. In the config it shows, copy only the value after `PrivateKey = `. Treat it like a password: paste it straight into Portainer, not into chats or the repo.
4. In Portainer, set `PROTON_WIREGUARD_KEY` to it. On the **free** Proton plan, also set `PROTON_FREE_ONLY=on`. Optionally set `VPN_COUNTRIES` (for example `Netherlands`). **Pull and redeploy.**
5. Check it connected: `docker logs storytime-vpn --tail 20` should show `Public IP address is ...` with a Proton address, not yours.
6. Set `ABB_PROXY=http://storytime-vpn:8888` and **Pull and redeploy** again. Story Time's log then shows AudiobookBay results again.

If `storytime-vpn` keeps restarting, the key is missing or wrong (its log says which).

**If AudiobookBay blocks the VPN's address too,** Story Time moves to another Proton server by itself, then tries again after its usual 15-minute pause. It does this at most 3 times a day (`VPN_MAX_SWITCHES`), and if AudiobookBay still doesn't work you get an alert. List several countries in `VPN_COUNTRIES` (for example `Netherlands,Switzerland,Canada`), or leave it blank, so there are plenty of servers to pick from. To switch by hand, restart the `storytime-vpn` container.

## Updating

When this repo changes, open the stack in Portainer and click **Pull and redeploy**. The Story Time image is rebuilt from the repo on every deploy (`pull_policy: build`), so code changes always apply. You can also turn on Portainer's **GitOps updates** to redeploy automatically when the repo changes.

## Settings

| Variable | What it does |
|---|---|
| `TORBOX_API_KEY` | **Required.** Used for the cached check, adding books, and the WebDAV mount |
| `ABB_ENABLED` | Built-in AudiobookBay search (default `true`) |
| `ABB_URL` | AudiobookBay's address (default `https://audiobookbay.lu`). Change it if the site moves |
| `ABB_PROXY` | Send only AudiobookBay traffic through a proxy, e.g. `http://storytime-vpn:8888` (the Proton VPN container) |
| `ABB_MAX_RESULTS`, `ABB_PAGES` | How many AudiobookBay results to look up per search (default 10, from 1 results page). Each result is one page load on the site |
| `PROTON_WIREGUARD_KEY`, `PROTON_FREE_ONLY`, `VPN_COUNTRIES` | Proton VPN for AudiobookBay searches, see below |
| `VPN_MAX_SWITCHES` | How many times a day to move to another VPN server when AudiobookBay blocks this one (default `3`, `0` = never) |
| `ABB_CHECK_HOURS` | How often to load AudiobookBay just to check it works, when no search has (default `6`) |
| `PROWLARR_API_KEY` | Optional: adds the indexers you set up in Prowlarr |
| `ABS_TOKEN`, `ABS_LIBRARY_ID` | **Required** for books to appear quickly and get matched |
| `APPDATA_DIR` | Settings and databases for all the containers (default `/home/nick/storytime`) |
| `TORBOX_MOUNT_DIR` | Mount point on the host (default `/mnt/torbox`) |
| `PUBLIC_URL` | The site's Cloudflare address, used for Google sign-in and the link in request alerts |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `ALLOWED_EMAILS` | Google sign-in |
| `APP_PASSWORD` | A shared password instead of Google |
| `APP_NAME` | Title shown on the site |
| `PROWLARR_CATEGORIES` | Default `3030` (audiobooks). Clear it to search all categories |
| `PROWLARR_INDEXER_IDS` | Only search these indexers |
| `ALLOW_UNCACHED` | `true` lets her start uncached downloads herself, instead of asking you |
| `NTFY_TOPIC` | Your ntfy topic for alerts and book requests (see above) |
| `NTFY_URL`, `NTFY_TOKEN` | Your own ntfy server and its token (default `https://ntfy.sh`, no token) |
| `DOWNLOAD_BOOKS` | Store requested books on this server (default `true`). `false` streams them from TorBox |
| `MIN_FREE_GB` | Disk space to always leave free (default `10`) |
| `STORAGE_REPORT_DAY` | Day of the month for the storage alert (default `1`, `0` = never) |
| `BACKUP_ENABLED` | `true` turns on nightly backups (default `false`) |
| `BACKUP_DIR` | Where nightly backups go on the host (default `/home/nick/storytime-backups`) |
| `BACKUP_KEEP`, `BACKUP_HOUR`, `TZ` | How many backups to keep (`14`), when (`3`), in which time zone (`America/New_York`) |
| `RCLONE_CACHE_MAX_SIZE` / `RCLONE_CACHE_MAX_AGE` | Read cache limits (default `5G` / `72h`) |
| `HEAL_INTERVAL_HOURS` | How often to check books are still on TorBox (default `6`) |
| `STORYTIME_PORT`, `PROWLARR_PORT`, `ABS_PORT` | LAN ports (defaults `8080`, `9696`, `13378`) |

## Things to know

- **Your whole TorBox account shows up in the mount, but not in Audiobookshelf.** Audiobookshelf reads `/audiobooks`, which only holds the books requested through Story Time and any you add yourself. Using the same TorBox account for Stremio is fine.
- **Don't point an Audiobookshelf library at `/torbox`.** That's the raw mount, with everything in your TorBox account.
- **Deleting a book from TorBox's dashboard** (or through the read-only mount) removes it. The re-add check will bring it back if it's still in her request list.
- **If the rclone container restarts,** the others pick up the fresh mount by themselves. If a book won't play, restart `storytime-abs`.
- **"transport endpoint is not connected" on deploy** (older versions of this stack): run `sudo umount -l /mnt/torbox` on the host, then deploy again.
- **Port clashes:** if you already run something on 8080, 9696 or 13378, change `STORYTIME_PORT`, `PROWLARR_PORT` or `ABS_PORT`. The Cloudflare hostnames don't change, because they use the internal ports.

## Troubleshooting

- **The stack won't start, or `storytime-rclone` stays unhealthy:** `TORBOX_API_KEY` is missing or wrong, or WebDAV isn't on your TorBox plan. Check the `storytime-rclone` logs.
- **"Couldn't find that one" for everything:** check `docker logs storytime`. Each search logs how many results AudiobookBay and Prowlarr returned.
  - **AudiobookBay errors or 0 results:** if it opens on your phone's mobile data but not at home, it has blocked your home IP: use the Proton VPN section above, or wait a day or two. If it doesn't open anywhere, the site may have moved: find its current address and set `ABB_URL` to it.
  - **Prowlarr shows 0:** search in Prowlarr itself. If it finds nothing there either, the indexer is broken, or needs the FlareSolverr tag.
- **Results found but nothing "Ready now":** nothing is cached on TorBox for that title. She can tap **Ask for it**, and you get an alert to add it.
- **Stuck on "Adding it to your library":** run `ls /mnt/torbox` on the host. TorBox's WebDAV can take up to 15 minutes to list a new download.
- **"Audiobookshelf didn't pick it up":** the library folder must be `/audiobooks`, and `ABS_TOKEN` must be an admin user's token.

## Code

- `app/bookdrop/main.py`: the API and the page. `static/` holds the web page itself.
- `abb.py`: built-in AudiobookBay search. It reads the search results, then each book's page for its info hash and trackers (cached in `storytime/abb_hashes.json`).
- `prowlarr.py`: searches Prowlarr and works out each result's info hash.
- `notify.py`, `health.py`: alerts through ntfy, and the checks that send them.
- `vpn.py`: moves the VPN to another server when AudiobookBay blocks the current one.
- `backup.py`: nightly backups of the app-data folder.
- `suggest.py`: spelling help. Type-ahead titles from Apple Books, and when a search finds nothing, a retry with the corrected title or author ("Showing results for …").
- `torbox.py`: the cached check, adding books, and status.
- `download.py`: downloads a book's files from TorBox into the library.
- `storage.py`: free-space checks and the monthly storage alert.
- `library.py`: for books that aren't downloaded, refreshes the WebDAV listing, finds the folder in the mount, links its audio files into `library/Author/Title`, then scans and matches in Audiobookshelf.
- `jobs.py`: requests (saved in `storytime/jobs.json` under `APPDATA_DIR`), plus the re-add check.
- `covers.py`: covers and titles from Apple Books, then Open Library.
- `auth.py`: Google and password sign-in.
