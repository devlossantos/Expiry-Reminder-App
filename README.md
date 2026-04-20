# Expiry Reminder

A lightweight CLI + Docker service that tracks expiring SSL certificates, software licenses, and any time-limited service — and sends email alerts via Microsoft Graph (Entra / Azure AD).

```
$ expiry add "SSL cert api.example.com" 2026-09-01
✓ Added: 'SSL cert api.example.com' — expires 2026-09-01 (recorded by jsmith)

$ expiry list

ID    Name                                    Expires       Days Left   Added By              Notes
──────────────────────────────────────────────────────────────────────────────────────────────────
1     SSL cert api.example.com                2026-09-01    134d        jsmith
2     Adobe CC License                        2026-06-30    71d         mgarcia               IT portal
3     Wildcard cert *.internal.net            2026-05-10    20d         jsmith
```

---

## How It Works

| Alert | Sent When |
|-------|-----------|
| ⚠️ 1 Month Warning | ≤ 30 days remaining (sent once) |
| 🔶 2 Weeks Warning | ≤ 14 days remaining (sent once) |
| 🚨 Expiring Tomorrow | ≤ 1 day remaining (sent once) |

- Each alert is sent **once** and recorded so you never get duplicate emails.
- The scheduler runs inside Docker and checks daily at a configurable hour (UTC).
- Anyone with SSH access to the machine can add/list/remove reminders using the `expiry` CLI.
- All data is stored in a SQLite file — zero external database needed.

---

## Architecture

```
EC2 instance
├── /opt/expiry-reminder/
│   ├── config/config.yaml       ← credentials & email settings
│   └── data/reminders.db        ← SQLite (shared between host CLI and Docker)
│
├── Docker container (expiry-reminder)
│   └── expiry.py scheduler      ← wakes every minute, sends emails at check_hour
│
└── /usr/local/bin/expiry        ← CLI wrapper, callable by any user
    └── expiry.py (add/list/remove/check)
```

---

## Part 1 — Microsoft Entra App Registration

You need an Entra app with **Mail.Send** permission so the app can send emails from a shared mailbox without a user session.

### 1.1  Register the application

1. Go to [portal.azure.com](https://portal.azure.com) → **Microsoft Entra ID** → **App registrations** → **New registration**.
2. Fill in:
   - **Name**: `Expiry Reminder`
   - **Supported account types**: *Accounts in this organizational directory only*
   - **Redirect URI**: leave blank
3. Click **Register**.
4. On the overview page, note down:
   - **Application (client) ID** → `entra.client_id` in config
   - **Directory (tenant) ID** → `entra.tenant_id` in config

### 1.2  Grant API permissions

1. In your app registration → **API permissions** → **Add a permission**.
2. Choose **Microsoft Graph** → **Application permissions**.
3. Search for and select `Mail.Send`.
4. Click **Add permissions**.
5. Click **Grant admin consent for [your org]** and confirm.
   > ⚠️ This step requires a **Global Administrator** or **Privileged Role Administrator** to approve.

### 1.3  Create a client secret

1. In your app registration → **Certificates & secrets** → **Client secrets** → **New client secret**.
2. Set a description (e.g. `expiry-reminder-secret`) and an expiry (24 months recommended).
3. Click **Add**.
4. **Copy the secret Value immediately** — you cannot view it again.
   → This is `entra.client_secret` in your config.

### 1.4  Set the sender mailbox

The app sends email **as** a specific mailbox. You have two options:

**Option A — Shared mailbox (recommended):**
Create a shared mailbox in Exchange/M365 admin, e.g. `alerts@yourdomain.com`.
The Entra app with `Mail.Send` application permission can send from any mailbox in the tenant.

**Option B — Restrict to one mailbox (more secure):**
In Exchange Online PowerShell, scope the permission to a single mailbox:
```powershell
New-ApplicationAccessPolicy `
  -AppId "<your-client-id>" `
  -PolicyScopeGroupId "alerts@yourdomain.com" `
  -AccessRight RestrictAccess `
  -Description "Allow expiry-reminder to send from alerts@ only"
```

---

## Part 2 — EC2 Instance Setup

A **t4g.nano** (ARM64, ~$3.50/month) or **t3.micro** (free tier eligible) is more than sufficient.

### 2.1  Launch the instance

- **AMI**: Amazon Linux 2023 or Ubuntu 24.04 LTS
- **Instance type**: t4g.nano (ARM) or t3.micro
- **Storage**: 8 GB gp3 (default is fine)
- **Security group**: only port 22 (SSH) inbound — no inbound HTTP/HTTPS needed
- **IAM role**: none required (all credentials are in the config file)

### 2.2  Install Docker

**Amazon Linux 2023:**
```bash
sudo dnf update -y
sudo dnf install -y docker git
sudo systemctl enable --now docker
sudo usermod -aG docker $USER   # allow your user to run docker without sudo
# Log out and back in for the group change to take effect
```

**Ubuntu 24.04:**
```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
  -o /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
  https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
sudo systemctl enable --now docker
sudo usermod -aG docker $USER
```

Install Docker Compose (if not included):
```bash
sudo curl -SL "https://github.com/docker/compose/releases/latest/download/docker-compose-$(uname -s)-$(uname -m)" \
  -o /usr/local/bin/docker-compose
sudo chmod +x /usr/local/bin/docker-compose
```

---

## Part 3 — Deploy the Application

### 3.1  Copy files to the server

From your local machine:
```bash
scp -r expiry-reminder/ ec2-user@<your-ec2-ip>:~/expiry-reminder
# or for Ubuntu:
scp -r expiry-reminder/ ubuntu@<your-ec2-ip>:~/expiry-reminder
```

Or clone from your git repository if you push this there.

### 3.2  Run the installer (host CLI)

```bash
cd ~/expiry-reminder
sudo bash install.sh
```

This:
- Installs Python dependencies
- Creates `/opt/expiry-reminder/data/` and `/opt/expiry-reminder/config/`
- Copies `expiry.py` to `/opt/expiry-reminder/`
- Creates the `/usr/local/bin/expiry` wrapper (so all users can run it)
- Copies `config.example.yaml` to `/opt/expiry-reminder/config/config.yaml`

### 3.3  Edit the config

```bash
sudo nano /opt/expiry-reminder/config/config.yaml
```

Fill in your Entra credentials and email addresses. Example:
```yaml
entra:
  tenant_id:     "a1b2c3d4-..."
  client_id:     "e5f6g7h8-..."
  client_secret: "AbCdEfGhIjKlMn~..."

email:
  sender: "alerts@yourcompany.com"
  to: "oncall@yourcompany.com"
  cc:
    - "cto@yourcompany.com"
    - "devops@yourcompany.com"

scheduler:
  check_hour: 7   # 07:00 UTC
```

### 3.4  Test email sending before starting Docker

```bash
expiry add "TEST item — delete me" 2025-01-01
expiry check --dry-run        # See what would be sent
expiry check                  # Actually send (item is expired so all 3 alerts fire)
expiry remove 1               # Clean up
```

### 3.5  Build and start the Docker container

```bash
cd ~/expiry-reminder
docker compose up -d --build
```

Verify it's running:
```bash
docker compose ps
docker compose logs -f          # Watch live logs
```

You should see:
```
expiry-reminder  |  2026-04-20 07:00:01  INFO     Expiry Reminder scheduler started. Daily check at 07:00 UTC.
```

### 3.6  Auto-start on reboot

The `restart: unless-stopped` in `docker-compose.yml` handles this automatically once Docker itself is enabled (which `systemctl enable docker` above takes care of).

---

## Part 4 — Day-to-Day Usage

Any user with SSH access to the EC2 instance can run these commands:

```bash
# Add a reminder
expiry add "SSL cert prod.example.com" 2026-12-31
expiry add "GitHub Copilot License" 2026-09-15 --notes "Auto-renews unless cancelled"
expiry add "RapidSSL Wildcard" 2026-11-01 -n "Issued via Digicert portal"

# List all reminders (colour-coded: red = expired, yellow = ≤14 days)
expiry list

# Remove a reminder by its ID
expiry remove 5

# Manually trigger the check (useful to test or catch up)
expiry check

# Preview what would be sent without actually sending
expiry check --dry-run
```

---

## Part 5 — Maintenance & Operations

### View container logs
```bash
docker compose logs --tail=100 -f
```

### Restart after config change
```bash
sudo nano /opt/expiry-reminder/config/config.yaml
docker compose restart
```

### Update the application
```bash
cd ~/expiry-reminder
git pull  # or re-copy files
docker compose up -d --build
```

### Backup the database
```bash
# Simple one-liner — safe with WAL mode even while Docker is running
sqlite3 /opt/expiry-reminder/data/reminders.db ".backup /tmp/reminders-backup.db"
```

### Reset sent alerts for a reminder (re-trigger emails)
If you need to re-send alerts (e.g. after a team change):
```bash
sqlite3 /opt/expiry-reminder/data/reminders.db \
  "DELETE FROM sent_alerts WHERE reminder_id = <ID>;"
```

---

## Security Notes

- **Client secret**: The config file contains your Entra client secret. Protect it:
  ```bash
  sudo chmod 640 /opt/expiry-reminder/config/config.yaml
  sudo chown root:docker /opt/expiry-reminder/config/config.yaml
  ```
- **Rotate the secret** in Entra before it expires (set a calendar reminder for yourself using this very tool!).
- Consider storing the secret in **AWS Secrets Manager** and fetching it at startup if your security posture requires it.
- The `Mail.Send` application permission is broad — using an Exchange access policy (Part 1.4 Option B) to lock it to one mailbox is recommended.

---

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `Config file not found` | Check `EXPIRY_CONFIG` env var, ensure config.yaml exists |
| `401 Unauthorized` from Graph API | Client secret may have expired; regenerate in Entra |
| `403 Forbidden` from Graph API | Admin consent not granted for `Mail.Send` |
| `ErrorSendAsDenied` | The sender mailbox doesn't exist or the app lacks access |
| Emails not arriving | Check spam folder; verify the `to` address in config |
| Container not starting | `docker compose logs` — usually a missing/malformed config |

---

## File Reference

```
expiry-reminder/
├── expiry.py            Application — CLI and scheduler (single file)
├── Dockerfile           Container image definition
├── docker-compose.yml   Service definition with volume mounts and resource limits
├── requirements.txt     Python dependencies (requests, pyyaml)
├── config.example.yaml  Config template — copy to /opt/expiry-reminder/config/config.yaml
├── install.sh           Host CLI installer (run with sudo)
└── README.md            This file
```
