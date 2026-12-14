# Deploying to the cloud (Azure)

Three ways to run the monitor 24×7, from simplest to most "cloud-native".
All of them use the same Docker image, so test it locally first:

```bash
docker compose up -d --build        # monitor + dashboard on http://localhost:8000
docker compose logs -f monitor      # watch the checks
```

---

## Option A: Azure Virtual Machine (recommended for this project)

A small Linux VM runs both containers and keeps the SQLite file on its disk.

1. **Create the VM** (Azure Portal → *Virtual machines* → *Create*, or the CLI):
   ```bash
   az login
   az group create -n uptime-rg -l centralindia
   az vm create -g uptime-rg -n uptime-vm --image Ubuntu2204 \
     --size Standard_B1s --admin-username azureuser --generate-ssh-keys
   ```
   `Standard_B1s` (1 vCPU, 1 GB) is enough and is covered by the Azure for Students free credit.
   The **Central India** region means the latencies are measured from India.
2. **Install Docker** on the VM:
   ```bash
   ssh azureuser@<public-ip>
   curl -fsSL https://get.docker.com | sudo sh
   sudo usermod -aG docker $USER && exit      # log in again afterwards
   ```
3. **Copy the project, configure, and start it**:
   ```bash
   git clone https://github.com/Manish01137/website-uptime-monitor.git && cd website-uptime-monitor
   cp .env.example .env && nano .env     # set DASHBOARD_PASSWORD at least
   docker compose up -d --build
   docker compose ps                     # wait until both show "(healthy)"
   ```
   `restart: unless-stopped` brings both containers back after a reboot.
4. **Open the dashboard**. Either use an SSH tunnel (safest, nothing exposed):
   ```bash
   ssh -L 8000:localhost:8000 azureuser@<public-ip>   # then browse http://localhost:8000
   ```
   or open port 8000 to your own IP only:
   `az vm open-port -g uptime-rg -n uptime-vm --port 8000` and then restrict the
   rule's *Source* to your IP in the Network Security Group. The dashboard has no
   login, so don't leave it open to the whole internet.
5. **Stop paying when done**: `az group delete -n uptime-rg`.

*Without Docker:* `sudo apt install python3-venv`, create a venv,
`pip install -r requirements.txt`, and run `python monitor.py run --report` as a
systemd service, or use cron: `*/5 * * * * cd ~/website-monitor && .venv/bin/python monitor.py once`.

---

## Option B: Azure Container Instances (ACI)

ACI runs a container without managing a VM: you pay per second.

```bash
# 1. Push the image to Azure Container Registry
az acr create -g uptime-rg -n <uniqueacrname> --sku Basic --admin-enabled true
az acr build -r <uniqueacrname> -t uptime-monitor:v1 .

# 2. Persistent storage for the DB and reports (an Azure Files share)
az storage account create -g uptime-rg -n <uniquestorage> --sku Standard_LRS
az storage share create --account-name <uniquestorage> -n monitordata
KEY=$(az storage account keys list -g uptime-rg -n <uniquestorage> --query [0].value -o tsv)

# 3. Run the dashboard + monitor loop in one container
az container create -g uptime-rg -n uptime-monitor \
  --image <uniqueacrname>.azurecr.io/uptime-monitor:v1 \
  --registry-username <uniqueacrname> \
  --registry-password $(az acr credential show -n <uniqueacrname> --query passwords[0].value -o tsv) \
  --command-line "python monitor.py serve --host 0.0.0.0 --port 8000 --monitor" \
  --ports 8000 --dns-name-label <unique-label> --cpu 1 --memory 1 \
  --azure-file-volume-account-name <uniquestorage> \
  --azure-file-volume-account-key $KEY \
  --azure-file-volume-share-name monitordata \
  --azure-file-volume-mount-path /app/data \
  --environment-variables MONITOR_INTERVAL=300 \
  --secure-environment-variables DASHBOARD_PASSWORD=<choose-a-password>
```
`--secure-environment-variables` keeps the password hidden in the portal and in `az container show`.

Dashboard: `http://<unique-label>.centralindia.azurecontainer.io:8000`.

**Caveat:** SQLite on a network share (Azure Files/SMB) works for one writer, but file
locking is weaker than on a local disk. That is why the single-container `serve --monitor`
mode is used here (one process owns the DB). For a multi-writer production setup, switch
to **Azure Database for PostgreSQL**: the schema and queries are standard SQL and port with small changes.

---

## Option D: Vercel (public demo dashboard)

Vercel runs **serverless functions**, not long-running processes, so it suits the
*dashboard* but not the 24×7 monitor:

| | Docker / Azure VM | Vercel |
|---|---|---|
| Checks | every 5 min, forever | a live round when someone opens the page (at most every `VERCEL_REFRESH_S`, default 300 s) |
| Storage | SQLite on a disk volume, permanent | SQLite in `/tmp`, **wiped when the function instance stops** |
| History | real, grows forever | 7-day **synthetic** demo history seeded on each cold start (labelled), plus the live checks since then |

How it is wired: Vercel finds `app.py` (a plain WSGI `app`, no framework) and routes
every request to it. `vercel.json` pins the function to **Mumbai (`bom1`)**, so latencies are
measured from India, and allows 60 s per request. `.python-version` selects Python 3.12.

1. Import the GitHub repo at vercel.com → *Add New → Project*. Framework preset: **Other**. No build command needed.
2. Optional *Environment Variables*: `DASHBOARD_PASSWORD` (login), `VERCEL_SEED_DEMO=0`
   (live data only), `VERCEL_REFRESH_S=120`.
3. Deploy. Every push to `main` redeploys; other branches get preview URLs.

Test the serverless app locally with `python app.py`, then open http://localhost:8001.
Vercel Cron cannot replace the scheduler on the Hobby plan (minimum: once a day), so
for real scheduled history use Option A, B or C.

---

## Production checklist

- [ ] `DASHBOARD_PASSWORD` set (or the dashboard reachable only through an SSH tunnel)
- [ ] `docker compose ps` shows both services **healthy**
- [ ] `docker compose logs monitor` shows a "Round done" line every interval
- [ ] Do **not** run `seed-demo` on a production deployment (keep data 100% live)
- [ ] Alerts: `ALERTS_ENABLED=1` plus Telegram or SMTP credentials in `.env`, then test by adding a broken URL
- [ ] Backups: `docker compose exec monitor python -c "import sqlite3; sqlite3.connect('data/monitor.db').backup(sqlite3.connect('data/backup.db'))"`,
      or snapshot the VM disk with Azure Backup
- [ ] Updates: `git pull && docker compose up -d --build` (data lives on named volumes, so it survives)

---

## Option C: Serverless with GitHub Actions (already included)

`.github/workflows/monitor.yml` runs every 30 minutes on GitHub's cloud runners:
check → append to the DB (kept between runs with `actions/cache`) → build the
report → upload it as a build **artifact** (Actions tab → run → *Artifacts*).
Push the repo to GitHub, then use **Run workflow** to trigger it on demand.
Limits: GitHub may delay schedules by several minutes, and runners are in US/EU
data centres, so the latency numbers are measured from there rather than from India.
The Azure equivalent is an **Azure Functions timer trigger** (`0 */5 * * * *`)
calling `runner.run_once()`.

---

## Future work: Azure Monitor and cloud alerts

| Today (this project) | With Azure Monitor |
|---|---|
| SQLite + HTML report | Send each check as a custom metric/log to **Log Analytics** (Azure Monitor Ingestion API) and query it with **KQL**, e.g. `Checks \| summarize avg(total_ms) by bin(TimeGenerated, 1h), site` |
| Our own checker | **Application Insights standard availability tests** ping URLs from up to 16 Azure regions worldwide and record availability and latency automatically |
| Telegram/e-mail alert after 3 failures | **Alert rules** (e.g. "availability < 90% over 15 min") → **Action Groups** that send e-mail, SMS, push notifications, Teams messages or webhooks |
| Static report | **Azure Workbooks / Azure Managed Grafana** dashboards |
| VM health unknown | Azure Monitor agent on the VM: CPU, memory, disk, and an alert if the monitor itself stops |

The main idea for the viva: the **monitor should not run on the same infrastructure it
monitors**, and multi-region probes tell you whether an outage is global or local
to one network.
