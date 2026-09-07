# Ghostframes

Ghostframes is a self-hosted Plex media stack built around debrid-backed streaming. Sonarr and Radarr retain their familiar monitoring, quality, and release-management workflows while Decypharr presents remotely cached media as local files through a FUSE virtual filesystem. Plex combines that streaming library with the existing physical archive.

## Architecture

```text
                         +-------------------+
 Plex users ------------>| Plex              |
                         | physical + stream |
                         +---------+---------+
                                   ^
                                   | library scan
                                   |
 Plex requests ----------> Seerr --+--> Sonarr / Radarr
                                             |
                                             v
                                          Prowlarr
                                  Torrentio / Zilean
                                     EZTV / Nyaa
                                             |
                                             v
                                         Decypharr
                                  TorBox / Premiumize
                                             |
                                     FUSE VFS + symlinks
                                             |
                    /mnt/streaming/TV, Anime, and Movies
```

A second, parallel acquisition path exists for content worth keeping. It runs
its own Radarr and Sonarr instances against RDT Client, which downloads
complete files onto the 15 TB `tank` volume instead of symlinking a stream:

```text
 Plex requests ----------> Seerr --+--> Sonarr / Radarr (streaming, default)
                                   |
                                   +--> Sonarr / Radarr archive ("4K server")
                                             |
                                             v
                                         Prowlarr
                                             |
                                             v
                                        RDT Client
                                             |
                                       complete files
                                             |
                       /mnt/tank/media/TV, Anime, and Movies
```

The acquisition path is:

1. A user requests a title in Seerr, or an administrator adds it directly to Sonarr or Radarr.
2. Sonarr or Radarr searches Prowlarr. Torrentio and Zilean have priority `1`; EZTV and Nyaa are fallback indexers at priority `25`.
3. The selected release is sent to Decypharr through its qBittorrent-compatible API.
4. Decypharr finds or adds the release on TorBox or Premiumize and exposes it under `/mnt/decypharr`.
5. Sonarr or Radarr imports a symlink into the appropriate `/mnt/streaming` library.
6. Plex scans the streaming library and plays through the resolved Decypharr VFS path.

No video data is copied into `/mnt/streaming`; it contains directory structures and symlinks. The legacy library under `/mnt/media` remains a physical archive.

Docker communication is split across two bridge networks. `frontend` contains Caddy and client-facing services, while `backend` contains the media automation stack and internal dependencies such as PostgreSQL, Zilean, Byparr, and Recyclarr. Only Caddy and Seerr bridge both networks: Caddy proxies internal services without exposing them to frontend peers, and Seerr connects public requests to Plex and the Arr applications.

## Storage Layout

| Host path | Purpose | Filesystem |
| --- | --- | --- |
| `/mnt/media/TV` | Legacy physical TV archive | exFAT |
| `/mnt/media/Anime` | Legacy physical anime archive | exFAT |
| `/mnt/media/Movies` | Legacy physical movie archive | exFAT |
| `/mnt/streaming/TV` | Sonarr-managed TV symlinks | ext4 |
| `/mnt/streaming/Anime` | Sonarr-managed anime symlinks | ext4 |
| `/mnt/streaming/Movies` | Radarr-managed movie symlinks | ext4 |
| `/mnt/decypharr` | Decypharr FUSE mount | virtual |
| `/mnt/tank/media` | Archival library, real files | virtiofs, 15 TB |
| `/mnt/tank/downloads` | RDT Client download directory | virtiofs, 15 TB |

`ARCHIVE_ROOT` (`/mnt/tank`) is mounted whole as `/data` in RDT Client and both
archival Arr containers, so downloads at `/data/downloads` and libraries under
`/data/media` share one filesystem and imports hardlink rather than copy.

The streaming roots must remain on a filesystem that supports symbolic links. Plex has both physical and streaming paths attached to each corresponding library. Automatic trash emptying is disabled so a temporary VFS outage does not remove library entries.

## Services

### Client Facing

- **Plex** serves physical and debrid-backed media.
- **Seerr** handles requests from Plex users and sends them to Sonarr or Radarr.
- **Wizarr** supports Plex user invitations and onboarding.

Uptime Kuma monitors the public Plex and Seerr endpoints. Internal media automation services are intentionally excluded from client-facing uptime statistics.

### Media Automation

- **Sonarr** manages TV and anime under `/mnt/streaming/TV` and `/mnt/streaming/Anime`.
- **Radarr** manages movies under `/mnt/streaming/Movies`.
- **Prowlarr** provides centralized Cardigann indexers to both Arr applications.
- **Decypharr** connects the Arr applications to debrid providers and maintains the shared FUSE mount.
- **Zilean** supplies debrid-oriented search results backed by PostgreSQL.
- **Byparr** is available for indexers requiring anti-bot handling.
- **Radarr Archive** and **Sonarr Archive** are second instances rooted under `/mnt/tank/media`. They are the long-term download path: real files, no dependency on a debrid provider staying cached.
- **RDT Client** is the download client for those two instances. It writes complete local files, where Decypharr only exposes remote ones.
- **Recyclarr** syncs official TRaSH quality profiles and custom formats to all four Arr instances each Sunday.

The streaming instances stay streaming-only and the archival instances stay
download-only; neither shares a download client with the other. Seerr exposes
the pair through its "4K server" slots, so a requester chooses between an
immediately available but replaceable stream and a permanent local copy.

### Infrastructure

- **Caddy** terminates TLS, obtains a wildcard certificate through Route 53 DNS-01, and routes service domains from the static `caddy/Caddyfile`.
- **PostgreSQL** stores Zilean data.
- **Uptime Kuma** monitors client-facing availability.
- **Tautulli** records Plex playback history and drives archive curation decisions.

## Access

Public user services:

- `https://plex.${DOMAIN}`
- `https://seerr.${DOMAIN}` and the legacy `https://overseerr.${DOMAIN}` alias

Administrative services are restricted by Caddy to the local LAN and Tailscale address ranges, set through `TRUSTED_LAN_CIDR` and `TRUSTED_TAILSCALE_CIDR`. `TRUSTED_DOCKER_PROXY_CIDR` must contain only Caddy's Docker proxy gateway address so Tailscale connections retain access when Docker presents that gateway as their source; do not trust the full bridge subnet. Containers reach each other by service name rather than through Caddy. Decypharr is available at:

- `https://decypharr.${DOMAIN}`
- `https://tautulli.${DOMAIN}`
- `https://radarr-archive.${DOMAIN}`, `https://sonarr-archive.${DOMAIN}`, and `https://rdtclient.${DOMAIN}`
- `http://${LAN_IP}:8282` as a direct LAN fallback

Do not expose Arr applications, Prowlarr, Decypharr, Wizarr administration, or Uptime Kuma directly to the public internet. Caddy has no public administration endpoint and does not mount the Docker socket.

### Route 53 Credentials

Caddy solves the ACME DNS-01 challenge through Route 53. The keys are not passed as environment variables, where `docker inspect` and the container's own environment would expose them. They live in `caddy/aws-credentials`, which is untracked and mounted read-only as a Docker secret at `/run/secrets/aws_credentials`:

```ini
[default]
aws_access_key_id = ...
aws_secret_access_key = ...
```

The IAM user backing these keys needs nothing beyond DNS-01. Scope its policy to `route53:GetChange` on `*`, plus `route53:ListResourceRecordSets` and `route53:ChangeResourceRecordSets` on `arn:aws:route53:::hostedzone/${AWS_HOSTED_ZONE_ID}` only. It should have no other permissions and no console access.

Rotate the keys every 90 days, and immediately if the host is rebuilt or the file is ever copied off it:

1. Create a second access key for the IAM user in the AWS console.
2. Write the new key into `caddy/aws-credentials` (mode `600`).
3. `docker compose up -d --force-recreate caddy`, then confirm renewal works with `docker compose logs -f caddy`.
4. Delete the old access key in AWS.

## Playback

Plex Direct Play reads the source without re-encoding. Plex can still use the configured Intel GPU when bandwidth limits, codec compatibility, subtitles, or Plex Downloads require transcoding. Selecting Original Quality for a Plex Download normally avoids video conversion; lower download quality can trigger a complete server-side transcode of the remote source.

High-bitrate remuxes depend on sustained debrid and internet throughput. Client-side Automatically Adjust Quality provides the safest fallback. A persistent Decypharr NVMe cache can absorb shorter throughput drops but does not replace sufficient sustained bandwidth.

## Archival

Streaming symlinks are not permanent local copies. To materialize selected media into the physical archive, dereference links while copying:

```bash
rsync -aL --partial --append-verify --info=progress2 \
  "/mnt/streaming/TV/Show/Season 01/" \
  "/mnt/media/TV/Show/Season 01/"
```

For regular automated archival, request the title against the archival instances instead. They are rooted under `/mnt/tank/media` and download through RDT Client, so the result is a complete local file rather than a symlink.

### Archive Curation

The goal for `/mnt/media` is to shrink it to a small curated set worth owning outright, which will later move to S3-compatible storage. Two independent signals drive that decision, and Tautulli only supplies one of them:

- **Is it watched?** Tautulli's play history answers this. Its History view records the file path of each play, so a title that exists both physically and as a stream shows which copy actually served. Useful reports live under Tautulli's Recently Added / Most Popular sections; for deletion candidates, sort library media by `Last Played` and treat anything never played, or not played in years, as a candidate.
- **Is it replaceable?** Tautulli cannot answer this. A physical copy is only safe to delete if the title is reliably available from the debrid providers, which is a Decypharr/Prowlarr availability question. Titles that are rare, region-locked, or exist only as a specific edition or transfer are the ones worth keeping regardless of play count.

Delete only where both hold: not meaningfully watched from the physical copy, and reliably re-obtainable. Because Plex merges both roots into one library item, removing a physical file leaves the library entry intact as long as the streaming copy remains.

## Operations

Validate and reconcile the stack:

```bash
docker compose config --quiet
docker compose up -d --remove-orphans
```

Inspect service state and logs:

```bash
docker compose ps
docker compose logs --since 10m decypharr sonarr radarr plex
```

Validate Caddy after changing `caddy/Caddyfile`, then reload the proxy without restarting other services:

```bash
docker compose exec caddy caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
docker compose logs --since 10m caddy
```

Caddy stores certificates and runtime state under `app-data/caddy/`. Its custom image is built from `caddy/Dockerfile` with the `github.com/caddy-dns/route53` module and uses the AWS credentials from `.env` for DNS-01 challenges.

Preview or manually apply TRaSH profile updates:

```bash
docker compose run --rm recyclarr sync --preview
docker compose run --rm recyclarr sync
```

Recyclarr manages `WEB-1080p`, `[Anime] Remux-1080p`, and `Remux + WEB 1080p` in the streaming Sonarr; the streaming Radarr has `Remux + WEB 2160p` and the optional `Remux + WEB 1080p`. The archival instances target `Remux + WEB 2160p` only, plus `[Anime] Remux-1080p` in Sonarr, since disk is the constraint there rather than debrid bandwidth. Assign the matching profile to each series or movie in its Arr application. Do not enable Profilarr synchronization against these instances because competing managers can overwrite profile scores.

Configuration and databases live under `app-data/`, while service definitions are split across `compose/`. The root `.env` contains deployment-specific values and secrets and must not be committed or shared.

Before editing an Arr SQLite database directly, create a consistent backup and stop the corresponding service. Never use the Arr root-folder move operation for a path-only migration because it physically relocates media.

## Recovery Data

Application data from the retired SFTPGo deployment is intentionally retained under `app-data/` for rollback. It is not part of the active Compose stack.

RDT Client reuses `app-data/rdtclient/db` from its earlier deployment, so its
settings, debrid credentials, and torrent history carry over. Confirm its
download path is `/data/downloads` before enabling it as a download client.

## Future Improvements

### Retire Physical Media Storage

Migrate the HDD contents to encrypted S3-compatible object storage and retire the physical drive. Because this archive would be used only for disaster recovery rather than continuous Plex access, a cold-storage tier such as Amazon S3 Glacier may be more economical than always-hot storage.
