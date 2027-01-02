# Deploying ObliskIQ

How to run the bot unattended on a small always-on Linux machine, update it and roll it back,
back it up and restore it. Provider-agnostic: the same steps on an old laptop at home, any VPS or
Oracle's free ARM machine. Day-to-day operation (shadow, paper, the
digest, recovering from an alert) is `docs/RUNBOOK.md`; the design is MASTER_PLAN §5.20.

## 1. What runs on the machine

One image, `ghcr.io/almoon-d/obliskiq:<version>` (linux/amd64 and linux/arm64), published by
every release, run as two containers under systemd:

| Unit | Container | What it does |
|---|---|---|
| `obliskiq.service` | `obliskiq` | `obliskiq serve`: the bot. With transport `gateway` it also installs IBKR's pinned Client Portal Gateway, starts it and logs the paper username in, inside the same container (DECISIONS D175). |
| `obliskiq-cockpit.service` | `obliskiq-cockpit` | `obliskiq cockpit serve`: the MCP cockpit on `127.0.0.1:8765` and the Telegram bot. It opens no brokerage session. |
| `obliskiq-backup.timer` | (none) | `deploy/backup.sh` each night at 03:17 UTC. |

What lives on the machine (the image holds no state and no secret):

| Path | Owner, mode | What |
|---|---|---|
| `/etc/obliskiq/obliskiq.env` | root, 0600 | the secrets and switches (`deploy/obliskiq.env.example`) |
| `/etc/obliskiq/image.env` | root, 0644 | the image and the tag the units run (`deploy/update.sh` rewrites it) |
| `/etc/obliskiq/owner/owner.yaml` | 10001, 0600 | your settings (`config/owner.yaml`'s format) |
| `/var/lib/obliskiq/` | 10001, 0700 | the store, the settings audit, the heartbeat, the board and dashboard, the Gateway's install |
| `/var/backups/obliskiq/` | root, 0700 | the newest backup archives |
| `/opt/obliskiq-deploy/` | root | a checkout of this repository at the running release (the scripts and units) |

The containers run as uid 10001, never root.

## 2. Choose a machine

4 GB of memory, 40 GB of disk (the image is about 2 GB, the store grows some 0.1 GB a year and
each of its 14 backups is a compressed copy of it), x86_64 or ARM64, an address that does not
change from one hour to the next, and Debian 13 or Ubuntu 26.04 LTS (DECISIONS D96).

- **A machine at home** costs nothing and looks to IBKR like the home it always saw. An old laptop
  will do, and its battery rides out a short power cut. It must never sleep (§3), and it stops when
  the power or the internet of the house does.
- **Any VPS** with 4 GB, in Europe. IBKR's login from a data centre is not proven for this bot
  (`docs/knowledge/ibkr.md`): run §5's preflight there before anything is moved.
- **Oracle Cloud Always Free, Ampere A1 (ARM64)**, when Oracle has capacity, which it often does
  not. Reserve its public address: an ephemeral one changes on every stop and start.

Where the 4 GB go (measured on 2027-01-02, x86_64, store of 2.4 million daily bars): the nightly
stock screen peaks near 1 GB, and beside it run the Gateway (172 MB), the browser of a login
(168 MB) and the cockpit (141 MB). 2 GB works only with 2 GB of swap. 1 GB does not do.

## 3. Prepare the machine

**Installing Debian.** In the installer leave the root password empty, so that your own user gets
`sudo`; in the list of programs tick "SSH server" and "standard system utilities", and no desktop.
Do not encrypt the disk: after a power cut it would wait for its password and the bot would not come
back by itself. Whoever steals the machine can then read its files, so it holds paper keys only.

As that user, on the fresh machine (on Ubuntu leave out `docker-cli`, which `docker.io` brings):

```bash
sudo apt-get update && sudo apt-get install -y docker.io docker-cli git rclone sqlite3 zstd curl ca-certificates
```

```bash
sudo systemctl enable --now docker
```

Swap on a 2 GB machine:

```bash
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile && echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

The deployment's files, at the release you deploy (replace the version; the repository is public):

```bash
sudo git clone --branch v1.38.0 https://github.com/Almoon-D/ObliskIQ.git /opt/obliskiq-deploy
```

**On a laptop**, so that it neither sleeps nor stops when its lid is closed:

```bash
sudo install -D -m 0644 /opt/obliskiq-deploy/deploy/logind-obliskiq.conf /etc/systemd/logind.conf.d/obliskiq.conf && sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target suspend-then-hibernate.target && sudo reboot
```

Close the lid, wait five minutes and connect to it from another computer: if it answers, it stays
awake. Use a network cable if you can, and turn on "power on after a power cut" in its BIOS if it
has that setting.

```bash
sudo install -d -m 0755 /etc/obliskiq && sudo install -d -m 0700 -o 10001 -g 10001 /etc/obliskiq/owner /var/lib/obliskiq && sudo install -d -m 0700 /var/backups/obliskiq
```

## 4. Secrets

**The environment file.** Copy the template, fill it in, and keep it root's:

```bash
sudo install -m 0600 /opt/obliskiq-deploy/deploy/obliskiq.env.example /etc/obliskiq/obliskiq.env
```

```bash
sudoedit /etc/obliskiq/obliskiq.env
```

- **IBKR: the paper account only.** `OBLISK_IBKR_PROFILE=paper`, `OBLISK_IBKR_TRANSPORT=gateway`,
  the paper account id (it starts with `DU`) and the paper login. The bot refuses every broker
  write unless the account id has a paper prefix. The live account's OAuth keys never go on this
  machine until promotion (DECISIONS D42, MASTER_PLAN §5.19).
- **Telegram.** Create a bot with @BotFather (`/newbot`): its token is `TELEGRAM_BOT_TOKEN`. Send
  it any message, then read your chat id from `https://api.telegram.org/bot<token>/getUpdates`
  (`message.chat.id`): that is `TELEGRAM_CHAT_ID`. The bot serves that chat and no other.
- **The cockpit's token.** `OBLISK_MCP_AUTH_TOKEN`: generate one with
  `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`.
- **The dead man's switch.** `OBLISK_HEALTH_PING_URL`: a check at healthchecks.io (or any URL that
  alerts when it stops being fetched). The service fetches it after every heartbeat, so a dead
  machine is noticed from outside even when Telegram is down with it.
- **The backup's second place.** `OBLISK_BACKUP_REMOTE`: a USB stick or an rclone remote (§8).
- **Data sources and the analyst**: `FRED_API_KEY`, `EIA_API_KEY`, `SEC_USER_AGENT`,
  `GEMINI_API_KEY`, as in the repository's `.env.example`.

**Pulling the image.** The package is private. Create a GitHub token (classic) with
`read:packages` only, store it as a machine secret, and log Docker in with it:

```bash
sudo install -m 0600 /dev/null /etc/obliskiq/ghcr-token && sudoedit /etc/obliskiq/ghcr-token
```

```bash
sudo sh -c 'docker login ghcr.io -u <your GitHub user> --password-stdin < /etc/obliskiq/ghcr-token'
```

**The image the units run** (`OBLISK_IMAGE_TAG` is the version, without the `v`):

```bash
sudo install -m 0644 /opt/obliskiq-deploy/deploy/image.env.example /etc/obliskiq/image.env && sudoedit /etc/obliskiq/image.env
```

```bash
sudo docker pull ghcr.io/almoon-d/obliskiq:1.38.0
```

**Your settings.** Start from the repository's panel and edit it there; it is the source of truth
from now on (`obliskiq settings set` and the cockpit change it in place, audited):

```bash
sudo install -m 0600 -o 10001 -g 10001 /opt/obliskiq-deploy/config/owner.yaml /etc/obliskiq/owner/owner.yaml
```

Size the paper book like the real account: `capital.mode: cap` with `capital.cap_base` the amount
you will deploy live (MASTER_PLAN §5.15). A large paper balance then trades like the real account:
minimum trades, whole shares and commissions are simulated honestly.

**The command line on the machine:**

```bash
sudo install -m 0755 /opt/obliskiq-deploy/deploy/obliskiq-cli.sh /usr/local/bin/obliskiq
```

`sudo obliskiq <command>` runs any command in a one-off container of the running image, so the
commands in `docs/RUNBOOK.md` work as written (drop their `uv run`).

## 5. First boot, in shadow

The mode starts as `shadow` (`execution.modes.initial`): orders are simulated, never sent.

```bash
sudo obliskiq config validate
```

```bash
sudo obliskiq research data load-universe
```

The second fills the research store the service reads once a day (the selector's tracking
correlations, the swap partners'). Then the full preflight, once, before the bot runs: it installs
the Gateway, logs the paper username in, walks the read path, reads the core vehicle's venue,
previews (never places) a minimum order of it, and sends a Telegram test message:

```bash
sudo obliskiq preflight --full
```

Every step should pass. Then the units:

```bash
sudo cp /opt/obliskiq-deploy/deploy/systemd/obliskiq*.service /opt/obliskiq-deploy/deploy/systemd/obliskiq-backup.timer /etc/systemd/system/ && sudo systemctl daemon-reload
```

```bash
sudo systemctl enable --now obliskiq.service obliskiq-cockpit.service obliskiq-backup.timer
```

Within a few minutes:

```bash
sudo obliskiq status
```

shows `mode shadow`, a fresh heartbeat and session `open`; `sudo docker ps` shows `obliskiq` as
`healthy` (its health check is `obliskiq health`). From here, `docs/RUNBOOK.md` takes over: the
ten shadow days, then paper.

**One brokerage session per username.** Once the bot runs, it holds the paper login. A Claude
session, a browser or a second machine that logs in with it takes the session over, and each
breaks the other's work mid-order. So cloud sessions make no IBKR call while the bot runs. Before
a session that needs one, stop the service (a pause is not enough: it keeps the session):

```bash
sudo systemctl stop obliskiq.service
```

and start it again afterwards.

## 6. The cockpit

**From Claude.** The cockpit listens on the machine's loopback. Reach it through an SSH tunnel:

```bash
ssh -N -L 8765:127.0.0.1:8765 <you>@<machine>
```

then add an MCP server at `http://127.0.0.1:8765/mcp` with the header
`Authorization: Bearer <OBLISK_MCP_AUTH_TOKEN>`. The skill in
`.claude/skills/obliskiq-cockpit/SKILL.md` tells Claude how to read it. To reach it without a
tunnel, put a TLS reverse proxy on the machine (Caddy, for one) in front of `127.0.0.1:8765`; the
token is then the only thing between the internet and the cockpit, so keep it long and private.
`/healthz` answers without the token and says only that the process is alive.

**From Telegram.** Send `/status`, `/positions`, `/intents`, `/theses`, `/questions`,
`/settings`, or write it ("I added 1.000 € to your cash", "en 15 días necesito retirar 500 €").
Anything that records money, answers a question or changes a setting is echoed with a code and
done only on `/confirm <code>`. `/pause` and `/kill` act at once. Open questions arrive by
themselves, with their options and deadline.

**The dashboard.** After each daily digest the service writes `dashboard.html` and sends it on
Telegram; `http://127.0.0.1:8765/dashboard` (with the token) serves the latest one.

**Settings from afar.** Telegram `/set` and the cockpit's `update_setting` may only tighten a risk
limit or move a budget or cash-flow setting inside its bounds (`remote_settings` in
`config/defaults/server.yaml`). Loosening a risk limit, turning the kill switch off and every other
setting are done on the machine: `sudo obliskiq settings set <key> <value> --reason "…" --confirm`.
The service applies a change at its next cycle boundary by starting again on it.

## 7. Updating and rolling back

A release publishes its image a few minutes after the GitHub release appears. Bring the scripts
to the release first, then update:

```bash
sudo git -C /opt/obliskiq-deploy fetch --tags && sudo git -C /opt/obliskiq-deploy checkout v1.38.0
```

```bash
sudo /opt/obliskiq-deploy/deploy/update.sh 1.38.0
```

`update.sh` pulls the image (nothing changes if the pull fails), reads the kill switch, backs the
store up, stops both units, points `image.env` at the new tag and starts them (the store's
migrations run on start). It then waits up to `OBLISK_UPDATE_TIMEOUT` seconds (900) for health: a
heartbeat written after the update began, `obliskiq status` succeeding and the kill switch as it
was. If any of that fails, if a unit will not stop or start, or if the script is interrupted (a
signal, a closed terminal), it stops the units, restores the backup, starts the previous tag and
alerts you on Telegram, saying whether the previous version started and whether the backup was
restored (the journal has the reason: `journalctl -t obliskiq-deploy`). To go back by hand, run it
with the previous version.

If a release changes a unit file, copy it again (§5) and `sudo systemctl daemon-reload` before
`update.sh`.

## 8. Backups

Each night `deploy/backup.sh` copies each database online with SQLite's backup (the service keeps
running), checks the copy with `PRAGMA integrity_check`, adds the state files and your settings,
compresses everything with zstd into `/var/backups/obliskiq/`, keeps the newest 14 there and copies
the archive to a second place, `OBLISK_BACKUP_REMOTE`. If any step fails, or the second place is
not there, it alerts you on Telegram, and no half-made archive is left behind.

**On a USB stick** (DECISIONS D256). Plug it in and find its line, by its size:

```bash
lsblk -o NAME,SIZE,FSTYPE,UUID
```

Give the machine that stick, with its `UUID` in place of `XXXX-XXXX` (nothing on it is erased; on a
stick formatted as ext4 leave `,umask=0077` out):

```bash
sudo mkdir -p /mnt/obliskiq-backup && echo 'UUID=XXXX-XXXX /mnt/obliskiq-backup auto noauto,nofail,umask=0077 0 0' | sudo tee -a /etc/fstab && sudo systemctl daemon-reload
```

Set `OBLISK_BACKUP_REMOTE=/mnt/obliskiq-backup` in the environment file: the stick's mount point, not
a folder inside it. The script mounts the stick, copies the archive, keeps the newest 14 of its own
there and releases it, so it can be pulled out at any other hour. It never takes the machine's own
disk for the stick. A stick in the same house does not survive a fire or a theft: now and then copy
its newest archive to another computer.

**Or off the machine**, with `sudo rclone config` (any of S3, Backblaze B2, Google Drive, SFTP) and
`OBLISK_BACKUP_REMOTE=<remote>:<path>`. Keep the remote's own retention (an rclone or bucket
lifecycle rule) longer than the machine's.

Check it once, whichever it is:

```bash
sudo systemctl start obliskiq-backup.service; sudo journalctl -u obliskiq-backup.service -n 20
```

## 9. Restore from a backup

Pick an archive in `/var/backups/obliskiq/`, or fetch one from the stick (`sudo mount
/mnt/obliskiq-backup`, and `sudo umount /mnt/obliskiq-backup` afterwards) or from the remote:

```bash
sudo rclone copy <remote>:<path>/obliskiq-20261116T031700Z.tar.zst /var/backups/obliskiq/
```

The script stops the units, checks that the archive is whole and its databases sound before replacing
anything, and starts them again:

```bash
sudo /opt/obliskiq-deploy/deploy/restore.sh /var/backups/obliskiq/obliskiq-20261116T031700Z.tar.zst
```

On a new machine: §3 and §4 first, then the restore, then `sudo systemctl enable --now` the units.
After any restore, read `sudo obliskiq status` and run `sudo obliskiq reconcile run` with the
service stopped: the broker is the truth, and the store now remembers an earlier day.

## 10. Logs, rotation and health

Both containers log to the journal (`journalctl -u obliskiq.service`, `-u
obliskiq-cockpit.service`). Cap what it keeps, and rotate the Gateway's own log:

```bash
sudo install -D -m 0644 /opt/obliskiq-deploy/deploy/journald-obliskiq.conf /etc/systemd/journald.conf.d/obliskiq.conf && sudo systemctl restart systemd-journald
```

```bash
sudo install -m 0644 /opt/obliskiq-deploy/deploy/logrotate-obliskiq /etc/logrotate.d/obliskiq
```

Health has three layers: the heartbeat file (`sudo obliskiq health`, the container's health
check), the dead man's switch (`OBLISK_HEALTH_PING_URL`, which notices a machine that is gone),
and Telegram's alerts (a failed re-login reaches you within one heartbeat).

## 11. Moving from another machine

From a checkout run with `uv run` (T1's setup, a laptop) or from another deployment. The store goes
with its whole history, so the bot carries on in the mode it was in, paper included.

**Never two bots at once.** Both would use the same IBKR login and each would send the orders. The old
one is stopped first and is not started again.

1. **Prepare the new machine** (§2 to §4) at the **same version** as the old one: an older version
   refuses a newer store. From the old `.env` copy the secrets only. Leave out every `OBLISK_*_DIR`,
   `OBLISK_OWNER_FILE` and `OBLISK_IBKR_GATEWAY_JAVA_HOME`: the image sets its own, and the old
   machine's paths would replace them.
2. **Prove the login there first.** With the old bot stopped, `sudo obliskiq preflight --full` on the
   new machine. If it does not pass, start the old bot again: nothing has been moved.
3. **Stop the old bot for good** and pack its data directory (`OBLISK_DATA_DIR`), in the folder itself:

```bash
tar --exclude=./ibkr-gateway --exclude=./service.lock -czf ~/obliskiq-data.tar.gz . && sha256sum ~/obliskiq-data.tar.gz && scp ~/obliskiq-data.tar.gz <you>@<new machine>:
```

4. **On the new machine**, check that the long number is the same one:

```bash
sha256sum ~/obliskiq-data.tar.gz
```

   Then set the preflight's trial store aside and unpack the real one:

```bash
sudo mv /var/lib/obliskiq /var/lib/obliskiq-trial && sudo install -d -m 0700 /var/lib/obliskiq && sudo tar -C /var/lib/obliskiq -xzf ~/obliskiq-data.tar.gz && sudo chown -R 10001:10001 /var/lib/obliskiq && sudo chmod 0700 /var/lib/obliskiq
```

```bash
sudo sqlite3 /var/lib/obliskiq/obliskiq.db "PRAGMA integrity_check;"
```

   It must say `ok`. Copy the old `config/owner.yaml` over the new one (§4).
5. **Read it before it runs:** `sudo obliskiq mode show`, `sudo obliskiq status` and `sudo obliskiq
   reconcile run`, which must find no difference. Then install and start the units (§5), and run the
   backup once (§8).

Keep the old machine's data directory, untouched, until the new one has run a few days.
