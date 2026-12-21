#!/usr/bin/env bash
# Install or update the service; run as root from /opt/cheap-flights. Keeps settings and saved searches.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
[[ $EUID -eq 0 && $PWD == /opt/cheap-flights ]] || { echo "run as root from /opt/cheap-flights" >&2; exit 1; }
id cheapflights >/dev/null 2>&1 || useradd --system --home-dir /var/lib/cheap-flights --no-create-home --shell /usr/sbin/nologin cheapflights
install -d -m 750 -o cheapflights -g cheapflights /var/lib/cheap-flights
[[ -x .venv/bin/pip ]] || python3 -m venv .venv
.venv/bin/pip install --quiet --disable-pip-version-check -r requirements.txt
chmod -R a+rX cheapflights static .venv
install -m 644 cheap-flights.service /etc/systemd/system/cheap-flights.service
systemctl daemon-reload
systemctl enable --quiet cheap-flights
systemctl restart cheap-flights
for _ in $(seq 20); do curl -fsS http://127.0.0.1:8091/healthz 2>/dev/null && { echo; exit 0; }; sleep 1; done
echo "not answering; see: journalctl -u cheap-flights -n 50" >&2; exit 1
