#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

BASE_URL='https://raw.githubusercontent.com/dinhnhanmta/awg-relay-installer/main'
BOOTSTRAP_SHA256='2671ef88937bb4fe4d13e60d2809cb2f18fa35e2488fd02f2c88d85ea020594b'
CONFIG_SHA256='21ac68b64353c3bf9f23fb473b2b449a616860dfc4ea3fd747a1cf09f1f3cefb'
LUCX_SHA256='7df13052df563d82f3158e1bd1608f9ff42388be293d9b23bd6811f35f893492'
LUCX_CONFIG_SHA256='8ff92621f0f75dba65a59050cdb988c51f617acaf54ff7d727225aecc93593fd'
PANEL_ACCESS_SHA256='2720d31207b76230f3bec799a5a9377504ff4a87212c61ebbcb6adeae2f34050'

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
  cat <<'HELP'
AWG relay installer — Ubuntu 24.04 amd64, chạy bằng root.
Không truyền tham số: menu chọn exit/relay/kiểm tra/đổi IP, hỏi IP và mật khẩu.
Tùy chọn: --role exit|relay|check-relay|check-exit|repoint-relay|allow-relay
          --relay-ip IP --exit-ip IP [--nic NIC] [--dry-run]
Mật khẩu nhập ẩn; không đưa mật khẩu lên dòng lệnh hoặc GitHub.
Relay tự cài LucX và in URL/đăng nhập panel; bạn chỉ Restore .db.
Sau Restore DB tren relay: them --ru-bypass de cai IP Nga + .ru.
Panel co dinh HTTPS cong 2444, duong dan /. Sua relay da cai: --panel-access [--relay-ip IP].
HELP
  exit 0
fi

if [[ "${1:-}" == --panel-access ]]; then
  shift
  [[ "$EUID" -eq 0 ]] || { echo 'Run as root on the relay.' >&2; exit 1; }
  panel_work=$(mktemp -d /root/awg-panel-bootstrap.XXXXXXXX)
  trap 'rm -f -- "$panel_work/panel_access.py"; rmdir -- "$panel_work" 2>/dev/null || true' EXIT
  curl --fail --silent --show-error --location --proto '=https' --tlsv1.2 --retry 2 --connect-timeout 15 --max-time 120 \
    "$BASE_URL/panel_access.py" -o "$panel_work/panel_access.py"
  printf '%s  %s\n' "$PANEL_ACCESS_SHA256" "$panel_work/panel_access.py" | sha256sum -c -
  /usr/bin/python3 "$panel_work/panel_access.py" "$@"
  exit 0
fi

if [[ "${1:-}" == --ru-bypass ]]; then
  shift
  [[ "$EUID" -eq 0 ]] || { echo 'Run as root on the relay.' >&2; exit 1; }
  ru_work=$(mktemp -d /root/awg-ru-bootstrap.XXXXXXXX)
  trap 'rm -f -- "$ru_work/ru-bypass-all.sh"; rmdir -- "$ru_work" 2>/dev/null || true' EXIT
  curl --fail --silent --show-error --location --proto '=https' --tlsv1.2 --retry 2 --connect-timeout 15 --max-time 120 \
    https://raw.githubusercontent.com/dinhnhanmta/awg-relay-installer/main/ru-bypass-all.sh -o "$ru_work/ru-bypass-all.sh"
  printf '%s  %s\n' '6181c1a028cf33ac2de4cbc8aa6e0818e1b78f8864af4c7c67d67a3d1ed5d0eb' "$ru_work/ru-bypass-all.sh" | sha256sum -c -
  bash "$ru_work/ru-bypass-all.sh" "$@"
  exit 0
fi

[[ "$(uname -s)" == "Linux" && "$(uname -m)" == "x86_64" ]] || { echo 'Cần Ubuntu 24.04 amd64.' >&2; exit 1; }
[[ "$EUID" -eq 0 ]] || { echo 'Đăng nhập root để chạy bộ cài.' >&2; exit 1; }
. /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 ]] || { echo 'Bộ cài dành cho Ubuntu 24.04.' >&2; exit 1; }

dry_run=0
for arg in "$@"; do [[ "$arg" != --dry-run ]] || dry_run=1; done
if ! command -v curl >/dev/null || ! /usr/bin/python3 -c 'import cryptography' 2>/dev/null; then
  [[ "$dry_run" -eq 0 ]] || { echo 'Dry-run cần cài sẵn curl, python3 và python3-cryptography.' >&2; exit 1; }
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y --no-install-recommends ca-certificates curl python3 python3-cryptography
fi

work_dir=$(mktemp -d /root/awg-bootstrap.XXXXXXXX)
cleanup() {
  rm -f -- "$work_dir/bootstrap.py" "$work_dir/bundle.json" "$work_dir/lucx.py" "$work_dir/lucx.json" "$work_dir/panel_access.py"
  rmdir -- "$work_dir" 2>/dev/null || true
}
trap cleanup EXIT
curl --fail --silent --show-error --location --proto '=https' --tlsv1.2 --retry 3 --connect-timeout 15 --max-time 120 "$BASE_URL/bootstrap.py" -o "$work_dir/bootstrap.py"
curl --fail --silent --show-error --location --proto '=https' --tlsv1.2 --retry 3 --connect-timeout 15 --max-time 120 "$BASE_URL/bundle.json" -o "$work_dir/bundle.json"
curl --fail --silent --show-error --location --proto '=https' --tlsv1.2 --retry 3 --connect-timeout 15 --max-time 120 "$BASE_URL/lucx.py" -o "$work_dir/lucx.py"
curl --fail --silent --show-error --location --proto '=https' --tlsv1.2 --retry 3 --connect-timeout 15 --max-time 120 "$BASE_URL/lucx.json" -o "$work_dir/lucx.json"
curl --fail --silent --show-error --location --proto '=https' --tlsv1.2 --retry 3 --connect-timeout 15 --max-time 120 "$BASE_URL/panel_access.py" -o "$work_dir/panel_access.py"
printf '%s  %s\n' "$BOOTSTRAP_SHA256" "$work_dir/bootstrap.py" "$CONFIG_SHA256" "$work_dir/bundle.json" "$LUCX_SHA256" "$work_dir/lucx.py" "$LUCX_CONFIG_SHA256" "$work_dir/lucx.json" "$PANEL_ACCESS_SHA256" "$work_dir/panel_access.py" | sha256sum -c -
PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 "$work_dir/bootstrap.py" "$@"
