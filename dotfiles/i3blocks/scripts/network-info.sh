#!/usr/bin/env bash
# i3blocks block: connected wired/wireless link and its IPv4 address.
set -u

link=""
ip_addr=""

if command -v nmcli >/dev/null 2>&1; then
  while IFS=: read -r dev type state connection; do
    if [[ ($type == wifi || $type == ethernet) && $state == connected ]]; then
      prefix="W"
      [[ $type == ethernet ]] && prefix="E"
      link="$prefix: $connection"
      ip_addr=$(ip -4 -o addr show dev "$dev" scope global 2>/dev/null |
        awk '{ split($4, a, "/"); print a[1]; exit }')
      break
    fi
  done < <(nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device status 2>/dev/null)
fi

# Fall back to the source address of the default route if nmcli gave no link.
if [[ -z $ip_addr ]]; then
  ip_addr=$(ip -4 route get 1.1.1.1 2>/dev/null |
    awk '{ for (i = 1; i <= NF; i++) if ($i == "src") { print $(i + 1); exit } }')
fi

if [[ -n $link && -n $ip_addr ]]; then
  printf '%s %s\n' "$link" "$ip_addr"
elif [[ -n $link ]]; then
  printf '%s\n' "$link"
elif [[ -n $ip_addr ]]; then
  printf '%s\n' "$ip_addr"
fi
