#!/usr/bin/env bash
# i3blocks block: health summary of selected systemd services.
# Reads "scope unit [label]" entries from ~/.config/i3blocks/services.conf.
set -u

list_file="${HOME}/.config/i3blocks/services.conf"

total=0
active=0
failed_units=()
down_units=()

if [[ ! -r $list_file ]]; then
  printf 'SVC n/a\nSVC n/a\n#888888\n'
  exit 0
fi

while read -r scope unit label _; do
  [[ -z ${scope:-} || $scope == '#'* ]] && continue
  [[ -n ${unit:-} ]] || continue

  total=$((total + 1))
  case $scope in
    user) state=$(systemctl --user is-active "$unit" 2>/dev/null || true) ;;
    *) state=$(systemctl is-active "$unit" 2>/dev/null || true) ;;
  esac

  display=${label:-$unit}
  display=${display%.service}

  if [[ $state == active ]]; then
    active=$((active + 1))
  elif [[ $state == failed ]]; then
    failed_units+=("$display")
  else
    down_units+=("$display")
  fi
done <"$list_file"

if ((total == 0)); then
  text="SVC n/a"
  color="#888888"
elif ((${#failed_units[@]} == 0 && ${#down_units[@]} == 0)); then
  text="SVC ${active}/${total}"
  color="#a6e3a1"
else
  issues=("${failed_units[@]}" "${down_units[@]}")
  joined=$(printf '%s, ' "${issues[@]}")
  joined=${joined%, }
  text="SVC ${active}/${total}: ${joined}"
  if ((${#failed_units[@]} > 0)); then
    color="#ff5555"
  else
    color="#f9e2af"
  fi
fi

printf '%s\n%s\n%s\n' "$text" "$text" "$color"
