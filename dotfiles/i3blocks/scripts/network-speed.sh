#!/usr/bin/env bash
# i3blocks persistent block: total upstream/downstream speed across physical
# network interfaces. Virtual interfaces (WireGuard, container veth, bridges)
# are skipped so tunneled/bridged traffic isn't counted twice.
set -u

read_totals() {
  local iface line rest rx=0 tx=0
  local -a fields
  local have_physical=0

  for _ in /sys/class/net/*/device; do
    [[ -e $_ ]] && have_physical=1 && break
  done

  while IFS= read -r line; do
    [[ $line == *:* ]] || continue
    iface=${line%%:*}
    iface=${iface//[[:space:]]/}
    rest=${line#*:}
    read -ra fields <<<"$rest"

    [[ $iface == lo ]] && continue
    if ((have_physical)) && [[ ! -e /sys/class/net/$iface/device ]]; then
      continue
    fi

    rx=$((rx + ${fields[0]:-0}))
    tx=$((tx + ${fields[8]:-0}))
  done </proc/net/dev

  printf '%s %s\n' "$rx" "$tx"
}

fmt_rate() {
  awk -v b="$1" 'BEGIN {
    split("B/s KiB/s MiB/s GiB/s TiB/s", unit, " ")
    i = 1
    while (b >= 1024 && i < 5) { b /= 1024; i++ }
    if (i == 1) printf "%.0f%s", b, unit[i]
    else printf "%.1f%s", b, unit[i]
  }'
}

read -r prev_rx prev_tx < <(read_totals)
prev_time=$(date +%s%N)
printf '↓ 0B/s ↑ 0B/s\n'

while true; do
  sleep 1
  read -r rx tx < <(read_totals)
  now=$(date +%s%N)

  elapsed_ms=$(((now - prev_time) / 1000000))
  ((elapsed_ms < 1)) && elapsed_ms=1

  drx=$((rx - prev_rx))
  dtx=$((tx - prev_tx))
  ((drx < 0)) && drx=0
  ((dtx < 0)) && dtx=0

  rx_rate=$((drx * 1000 / elapsed_ms))
  tx_rate=$((dtx * 1000 / elapsed_ms))

  printf '↓ %s ↑ %s\n' "$(fmt_rate "$rx_rate")" "$(fmt_rate "$tx_rate")"

  prev_rx=$rx
  prev_tx=$tx
  prev_time=$now
done
