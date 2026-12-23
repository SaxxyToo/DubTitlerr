# Install DubTitlerr

Set up the container on your server, then follow [the first run](#first-run), which is the same everywhere.

**[Pick your image](#pick-your-image)** · **[Unraid](#unraid)** · **[TrueNAS](#truenas)** · **[Synology](#synology)** · **[Other Docker hosts](#other-docker-hosts)** · **[Updating from 0.8.0](#updating-from-080)** · **[Updating from 0.7.3 or earlier](#updating-from-073-or-earlier)**

> This page is for version **0.9.0 and later**: 0.8.0 has no built-in speech-to-text. The Unraid template and the TrueNAS and Synology steps are
> new and have not been tried on real servers yet. Please
> [report](https://github.com/SaxxyToo/DubTitlerr/issues/new/choose) anything that does not match.

You also need a language model. See [what you need](../../README.md#what-you-need).

---

## Pick your image

Speech-to-text is built in. The two images differ only in where it runs:

| Image | For | An episode takes about | It needs |
| --- | --- | --- | --- |
| `latest` | Any 64-bit Intel or AMD computer | 6 minutes on a desktop processor, longer on a small NAS | 4 GB of free RAM |
| `latest-gpu` | An NVIDIA graphics card | 20 seconds | 3 GB free on the card, and the [NVIDIA container toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) (Unraid: the Nvidia-Driver plugin) |

`latest` is a 0.75 GB download and takes 2.4 GB of disk. `latest-gpu` is 4.7 GB and takes 9 GB, because of NVIDIA's and
PyTorch's graphics card libraries.

The memory is only in use while a show is transcribed. The first transcription downloads about 2 GB of speech
models to appdata, where updates leave them alone.

**Is your graphics card in another computer?** Use `latest`, run the [WhisperX server](../../asr_server/README.md)
on that computer, and set `ASR_URL` and `ASR_MODEL` to it. The built-in speech-to-text then never starts. A hosted service
works the same way: see [Choose where speech-to-text runs](How-To-Guides.md#choose-where-speech-to-text-runs).

For a slower processor or a bigger card, [another model](Choosing-an-ASR-Model.md#pick-one-for-your-hardware) may
suit you better.

---

## Folders

DubTitlerr uses the folder layout from the
[TRaSH Guides](https://trash-guides.info/File-and-Folder-Structure/), so it fits beside Sonarr, Radarr,
Jellyfin, Plex and Bazarr:

```text
data
├── torrents
├── usenet
└── media
    ├── anime-tv   <- the only folder DubTitlerr gets
    ├── movies
    └── tv
```

You set **one** library path: your anime folder. On Unraid that is `/mnt/user/data/media/anime-tv`, and it
appears in the container as `/data/media/anime-tv`.

- **DubTitlerr cannot see the rest of your media**, so it can never touch your other shows or movies.
- **The folder must hold only anime.** DubTitlerr treats everything in it as anime.
- **`anime-tv` is our addition.** TRaSH Guides do not define an anime folder. If yours has another name,
  change only the server side of the mapping.
- **Sonarr webhooks work as they are** when Sonarr also sees the folder as `/data/media/anime-tv`. With
  another name, set [`REMOTE_PATH_MAPPINGS`](How-To-Guides.md), for example
  `/data/media/anime=/data/media/anime-tv`.

**Anime mixed in with your other shows?** Give it its own folder first. In Sonarr, add
`/data/media/anime-tv` as a root folder, then change the root folder of your anime series and let Sonarr
move the files. Add the new folder to Jellyfin or Plex as well.

---

## Unraid

**1. Get the template.** Open a terminal on your server and run:

```sh
wget -O /boot/config/plugins/dockerMan/templates-user/my-dubtitlerr.xml \
  https://raw.githubusercontent.com/SaxxyToo/DubTitlerr/main/deploy/unraid/dubtitlerr.xml
```

DubTitlerr is not in Community Applications yet.

**2. Add the container.** Go to **Docker > Add Container** and choose **dubtitlerr** in the **Template** list.

**3. Check these fields.**

| Field | Default | Change it when |
| --- | --- | --- |
| Anime folder | `/mnt/user/data/media/anime-tv` | Yours is somewhere else or has another name |
| Appdata | `/mnt/user/appdata/dubtitlerr` | You keep appdata elsewhere |
| Speech-to-text address and model | The built-in one | You use a speech server elsewhere |

**With an NVIDIA card**, install the Nvidia-Driver plugin. Then set **Repository** to
`ghcr.io/saxxytoo/dubtitlerr:latest-gpu` and add `--gpus=all` to **Extra Parameters** (switch on **Advanced View** to
see it).

Files are written as `99:100` (`nobody:users`), Unraid's usual owner. It is under the advanced fields.

**4. Press Apply**, then open the **WebUI** from the container's icon and continue with
[the first run](#first-run).

**Before you stop or update the container**, press **Pause** in **Settings > General** and let the current
episode finish. Unraid's own Docker stop timeout can be shorter than an episode takes.

**Prefer Compose?** Use the Compose Manager plugin with this repository's `compose.yaml` and
`.env.example`. The values in it are already set for Unraid.

---

## TrueNAS

For TrueNAS versions whose apps run on Docker.

**1. Create the folders.** You need your anime folder and one for DubTitlerr's settings, such as
`/mnt/tank/apps/dubtitlerr`. Give the `apps` user (`568`) permission to change files in both.

**2. Add the app.** Go to **Apps > Discover Apps**, open the menu (⋮), choose **Install via YAML**, name it
`dubtitlerr` and paste this. Change the two `/mnt/tank/…` paths on the left:

```yaml
services:
  dubtitlerr:
    image: ghcr.io/saxxytoo/dubtitlerr:latest
    restart: unless-stopped
    stop_grace_period: 15m
    ports:
      - "8842:8842"
    environment:
      MEDIA_UID: "568"
      MEDIA_GID: "568"
    volumes:
      - /mnt/tank/data/media/anime-tv:/data/media/anime-tv
      - /mnt/tank/apps/dubtitlerr:/config
    extra_hosts:
      - "host.docker.internal:host-gateway"
```

If another user owns your media, use that user's ids instead of `568`.

**With an NVIDIA card**, change `latest` to `latest-gpu` and add this below `restart`, at the same depth:

```yaml
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: 1
              capabilities: [gpu]
```

**3. Save**, then continue with [the first run](#first-run).

---

## Synology

For models with Container Manager.

**1. Find the owner ids.** The TRaSH Guides use a user named `docker`. Over SSH, run `id docker` and note the
`uid` and `gid`.

**2. Create a project.** In **Container Manager > Project**, create one from the YAML in
[TrueNAS](#truenas), with these changes:

| Setting | Synology value |
| --- | --- |
| Anime volume | `/volume1/data/media/anime-tv:/data/media/anime-tv` |
| Settings volume | `/volume1/docker/appdata/dubtitlerr:/config` |
| `MEDIA_UID`, `MEDIA_GID` | The numbers from step 1 |

Create `/volume1/docker/appdata/dubtitlerr` first.

**3. Start the project**, then continue with [the first run](#first-run).

---

## Other Docker hosts

```sh
git clone https://github.com/SaxxyToo/DubTitlerr && cd DubTitlerr
cp .env.example .env
```

Edit `.env`. It is filled in for Unraid, so change these:

| Setting | What to enter |
| --- | --- |
| `ANIME_FOLDER` | Your anime folder on the server, such as `/data/media/anime-tv` |
| `CONFIG_ROOT` | Where to keep DubTitlerr's settings, such as `/docker/appdata/dubtitlerr` |
| `MEDIA_UID`, `MEDIA_GID` | The owner of your media. Run `id` as that user to see the numbers |
| `COMPOSE_FILE` | With an NVIDIA card, take the `#` away from this line |

Then start it and continue with [the first run](#first-run):

```sh
docker compose pull && docker compose up -d
```

<details>
<summary>Use <code>docker run</code> instead of Compose</summary>

```sh
docker run -d --name dubtitlerr --restart unless-stopped --stop-timeout 900 \
  -p 8842:8842 --add-host=host.docker.internal:host-gateway \
  -v /data/media/anime-tv:/data/media/anime-tv \
  -v /docker/appdata/dubtitlerr:/config \
  -e MEDIA_UID=1000 -e MEDIA_GID=1000 \
  ghcr.io/saxxytoo/dubtitlerr:latest
```

With an NVIDIA card, add `--gpus all` and use `latest-gpu`.

</details>

---

## First run

DubTitlerr starts **paused**, so nothing is processed until you say so. This tries it on one season.

1. **Create your account** at `http://<your-server>:8842/review/setup`.
2. **Turn off the library sweep.** In **Settings > Schedule**, turn off **Sweep the whole library**, so only
   what you ask for is processed.
3. **Add your language model** in **Settings > Connections**. Test it, then select it for the repair and
   punctuation stages.
4. **Queue one season** on the **Runs** page.
5. **Press Start** in **Settings > General**.
6. **Correct the glossary,** if a name comes out wrong. The **Glossary** page lists the names from the show's wiki. They
   are used without asking; you can drop one, add one, or type a correction.

When it finishes, each episode has a new file beside it ending in `.eng.dubtitles.ass` or
`.eng.dubtitles.srt`. Rescan your library if your player does not show it. When you are happy with the
result, turn the library sweep back on.

**Show missing, or nothing happens?** Check that the container's anime folder points at the
right folder on your server. **Anime library** in **Settings > General** is the path inside the container;
on a new install, leave it at `/data/media/anime-tv`.

[Your first show](Your-First-Show.md) explains each step in more detail.

---

## What is in appdata

A new install starts with an empty appdata folder. DubTitlerr creates everything in it, and never adds
glossaries, settings or keys from anyone else.

| File or folder | What it is | Back it up? |
| --- | --- | --- |
| `artifacts.db` | The record of finished episodes and everything waiting for review | **Yes.** Without it every episode is processed again |
| `glossaries/`, `decisions/` | Your names lists and review answers | **Yes** |
| `settings.json`, `secrets.json`, `users.json`, `apikey` | Your settings, provider keys, accounts and API key | **Yes**, and keep the copy private |
| `anime_order.txt`, `schedule.json`, `requests/`, `processing.json` | Show order, schedule, queue, and whether it is paused | Useful |
| `wiki_cache/`, `heartbeat.json`, `effective.env` | Rebuilt when needed | No |
| `speech-models/` | The built-in speech-to-text's models, about 2 GB. Downloaded again when missing | No |
| `backups/` | Daily snapshots, see below | Copy this folder to another disk |
| `*.lock`, `migrations.json`, `apikey.retired`, `review_token` | Internal. Leave them alone | With the rest |

**Editing over a network share:** the show order (`anime_order.txt`) and `glossaries/` belong to the file owner you
set (`99:100` on Unraid), so you can open and change them. Everything else belongs to `root` on purpose,
because it holds keys, accounts and settings. Change those on the web page.

### Automatic backups

DubTitlerr saves a snapshot of this folder in `backups/` once a day, and before the first start of a new
version. It keeps the newest seven and makes none while nothing changes. There is nothing to set up. Each one is
about as large as `artifacts.db` and your settings together.

**They are on the same disk,** so they help after a bad update, a mistake or a damaged file, but not when the
disk dies. Copy `backups/` to another disk or server as well. It holds your keys and accounts, so keep the
copy private. If a backup fails, the log says why and a **Pass failed** notification is sent.

**Settings > General > Backups** shows the last one and has a **Back up now** button, for administrators.

To go back to one:

1. Stop the container.
2. List the snapshots, using your own appdata path and the version you want to run:

   ```bash
   docker run --rm -v /mnt/user/appdata/dubtitlerr:/config --entrypoint python3 \
     ghcr.io/saxxytoo/dubtitlerr:latest -m dubtitlerr.core.config_backup list
   ```

3. Run the same command with `restore` and the name in place of `list`.
4. Start the container.

What the restore replaces is saved as one more snapshot first, so you can undo it the same way. Files made
since the snapshot stay. If you changed `GLOSSARY_DIR`, `DECISIONS_DIR` or `ARTIFACT_STORE`, pass them and their
folders too.

**Keep `/config` on a disk in the server, not on a network share.** A network share (NFS, SMB, sshfs, rclone and the like)
can damage `artifacts.db`, and the log warns about it at the start. Your anime can be on a share.

`artifacts.db-wal` and `artifacts.db-shm` belong to `artifacts.db`. Stop the container before copying the
folder, so the three match.

---

## Updating from 0.8.0

Update the container as usual. **It keeps using the speech-to-text server and model you have now,** and finished episodes
are not transcribed again.

To use the built-in speech-to-text instead, [switch to it](How-To-Guides.md#choose-where-speech-to-text-runs) when it suits
you: a new model transcribes your whole library again. With an NVIDIA card, change the image to `latest-gpu` first.

---

## Updating from 0.7.3 or earlier

Version 0.8.0 has new defaults: the `/data/media/anime-tv` folder, file owner `99:100`, and subtitles saved beside
the video. **An existing install keeps the values it has.** Anything you never set is saved in **Settings**
at the first start after the update.

**Do not change the container paths of a working install.** DubTitlerr recognises finished episodes by their
path inside the container. With a new path, it would process your whole library again.

| How you run it | What to do |
| --- | --- |
| Your own container settings or Compose file | Nothing. Keep your current volumes and variables |
| This repository's `compose.yaml` | Before taking the new file, make the changes below |

The new `compose.yaml` maps only your anime folder. In `.env`:

1. Add `ANIME_FOLDER`: the anime folder **on your server**, such as `/mnt/user/media/Anime Library`. Until
   you do, Compose stops with a message and starts nothing.
2. Set `ANIME_ROOT` to the path you use now **inside the container**. It is **Anime library** in
   **Settings > General**, and was `/media/Anime Library` by default.
3. Check that `CONFIG_ROOT`, `MEDIA_UID` and `MEDIA_GID` are set to what you use now.

`MEDIA_ROOT` is no longer used by `compose.yaml`. If you use several library folders, keep your own volumes.

**After the update, each show gets a new glossary built from its wiki** on the first sweep, and uses it without
approval. Names and fixes you accepted yourself are kept; guesses the earlier glossary made are not. Subtitles you
already have stay. The earlier files are kept in `glossaries/replaced/`.
