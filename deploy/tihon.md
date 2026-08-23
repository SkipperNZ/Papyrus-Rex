# Isolated Tihon instance

Tihon uses the same application image and API credentials as AICR, but has its
own config, SQLite database, dashboard snapshot, run history and timer:

```text
/opt/papyrus-rex/config-tihon/topics.yaml
/opt/papyrus-rex/config-tihon/feeds/tihon.yaml
/var/lib/papyrus-rex/tihon/prex.db
/var/lib/papyrus-rex/tihon/dashboard.db
```

The production `topics.yaml` is intentionally not committed: its detailed
project context is internal. Start from `config/topics.tihon.example.yaml` and
place the private version in `/opt/papyrus-rex/config-tihon/topics.yaml`.

Install the isolated instance:

```bash
sudo install -d -o prex -g prex /var/lib/papyrus-rex/tihon
sudo install -d -o prex -g prex /opt/papyrus-rex/config-tihon/feeds
sudo cp deploy/papyrus-rex-tihon.service deploy/papyrus-rex-tihon.timer \
  /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now papyrus-rex-tihon.timer
```

For a one-time historical backfill, temporarily set `initial_backfill_days: 365`
and keep `judge_threshold: 8`. Install `papyrus-rex-tihon-backfill.service` and
run `deploy/run-tihon-backfill.sh`; it repeatedly resumes paginated sources and
the LLM queue until both are complete. The backfill unit raises only Tihon's LLM
budget and has no timer. For a curated launch, mark only the chosen historical
items as `pending_post`, mark the rest `judged_out`, and reset historical source
cursors before enabling the timer. Regular polls keep the 8/10 threshold and
therefore publish only new items scoring 8 or higher.

RSS feeds only expose the history retained by each publisher. Therefore a
365-day window is complete for APIs that retain history (arXiv, HF Daily Papers,
HN search) but best-effort for RSS/Atom.

Article questions for AICR and Tihon are consumed by one shared
`papyrus-rex-discussions.service`, because Telegram allows only one reliable
`getUpdates` consumer per bot token. Routing still writes each conversation to
the matching isolated project database. See `docs/discussions.md`.
