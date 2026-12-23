#!/usr/bin/env bash
# i3blocks block: battery charge, status, and estimated time remaining/full.
set -u

fmt_duration() {
  local seconds=$1
  if ((seconds < 60)); then
    printf '<1m'
    return
  fi
  local hours=$((seconds / 3600))
  local mins=$(((seconds % 3600) / 60))
  if ((hours > 0)); then
    printf '%dh %02dm' "$hours" "$mins"
  else
    printf '%dm' "$mins"
  fi
}

for bat in /sys/class/power_supply/BAT* /sys/class/power_supply/battery; do
  [[ -r $bat/capacity ]] || continue

  capacity=$(cat "$bat/capacity" 2>/dev/null || echo "?")
  status=$(cat "$bat/status" 2>/dev/null || echo "Unknown")
  remaining=""

  energy_now=""
  energy_full=""
  rate=""

  if [[ -r $bat/energy_now && -r $bat/power_now ]]; then
    energy_now=$(cat "$bat/energy_now")
    rate=$(cat "$bat/power_now")
    [[ -r $bat/energy_full ]] && energy_full=$(cat "$bat/energy_full")
  elif [[ -r $bat/charge_now && -r $bat/current_now ]]; then
    energy_now=$(cat "$bat/charge_now")
    rate=$(cat "$bat/current_now")
    [[ -r $bat/charge_full ]] && energy_full=$(cat "$bat/charge_full")
  fi

  rate=${rate#-}
  if [[ -n $energy_now && -n $rate ]] && ((rate > 0)); then
    if [[ $status == Discharging ]]; then
      seconds=$(((energy_now * 3600 + rate / 2) / rate))
      remaining=" $(fmt_duration "$seconds")"
    elif [[ $status == Charging && -n $energy_full ]] && ((energy_full > energy_now)); then
      seconds=$((((energy_full - energy_now) * 3600 + rate / 2) / rate))
      remaining=" $(fmt_duration "$seconds")"
    fi
  fi

  printf 'BAT %s%% %s%s\n' "$capacity" "$status" "$remaining"
  exit 0
done
