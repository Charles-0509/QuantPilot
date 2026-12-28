# QuantPilot CD

release.yml publishes a multi-architecture GHCR image only after tag parity
checks and all verification jobs pass. The server runner polls stable GitHub
Releases every ten minutes and has no GitHub write token.

The runner deploys outside the New York 09:00-16:00 window. It checks release
workflow jobs, tag ancestry, unresolved signals, risk actions, execution
incidents, research jobs, and the current Paper account. It creates a private
SQLite backup, builds the tagged commit locally, verifies the non-root image,
starts the container, and checks health and database state. A failed check
restores the previous Compose image. A lock prevents overlapping deployments.

Install on the server as root:

    install -d -m 0755 /usr/local/lib/quantpilot-cd
    install -m 0755 scripts/quantpilot-cd.py /usr/local/lib/quantpilot-cd/quantpilot-cd.py
    install -m 0644 deploy/quantpilot-cd.service /etc/systemd/system/
    install -m 0644 deploy/quantpilot-cd.timer /etc/systemd/system/
    systemctl daemon-reload
    systemctl enable --now quantpilot-cd.timer
    systemctl start quantpilot-cd.service

The first run is a no-op until a newer stable Release exists. Logs use
journalctl -u quantpilot-cd.service.
