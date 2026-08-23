# Papyrus Rex dashboard

Grafana reads consistent snapshots created after every `run-once` and `digest`:
`/data/dashboard.db` for AICR and `/tihon-data/dashboard.db` for Tihon. It never
opens either live WAL database. Use the `Project database` variable in the
dashboard to switch between isolated instances. Both provisioned SQLite
datasources use `immutable=1`, plugin `query_only`, and disable `ATTACH`.

Pinned components:

- Grafana OSS `13.0.3`;
- `frser-sqlite-datasource` `4.0.6`.

## Install

Build the current Papyrus Rex image first so migration `0004_run_history.sql` is available:

```bash
cd /opt/papyrus-rex
sudo -u prex docker build -t papyrus-rex:latest .
```

Create the initial snapshot:

```bash
sudo -u prex docker run --rm \
  --env-file /etc/papyrus-rex.env \
  -v /var/lib/papyrus-rex/data:/data \
  -v /opt/papyrus-rex/config:/app/config:ro \
  papyrus-rex:latest dashboard-snapshot
```

Create `/etc/papyrus-rex-grafana.env` with permissions `600 root:root`:

```dotenv
GF_SECURITY_ADMIN_USER=admin
GF_SECURITY_ADMIN_PASSWORD=<long-random-password>
GF_USERS_ALLOW_SIGN_UP=false
GF_AUTH_ANONYMOUS_ENABLED=false
GF_DATE_FORMATS_DEFAULT_TIMEZONE=Europe/Moscow
GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH=/var/lib/grafana/dashboards/papyrus-rex.json
```

Install and start the unit:

```bash
sudo cp deploy/papyrus-rex-grafana.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now papyrus-rex-grafana.service
```

Open `http://<nettop-ip>:3000/` and sign in with the credentials above. The port is published on
all host interfaces; restrict TCP/3000 in the host or router firewall if the network is not trusted.

## Verify

```bash
systemctl status papyrus-rex-grafana.service --no-pager
docker logs papyrus-rex-grafana --tail 100
curl -fsS http://127.0.0.1:3000/api/health
```

The dashboard is provisioned as code and deliberately non-editable in the UI. Change
`deploy/grafana/dashboards/papyrus-rex.json` and restart the service to update it.
