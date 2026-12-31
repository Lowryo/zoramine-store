#!/bin/bash
# Starts the node with the payout address saved on the Settings page, and restarts it when that changes.
file=/pool/payout child=
stop() { [ -n "$child" ] && kill -TERM "$child" 2>/dev/null; wait "$child" 2>/dev/null; exit 0; }
trap stop TERM INT
payout() { local a; a=$(head -c 64 "$file" 2>/dev/null | tr -d '\r\n'); [[ $a =~ ^t[0-9A-Za-z]{34}$ ]] && printf %s "$a"; }
while :; do
  address=$(payout)
  if [ -n "$address" ]; then export ZAKURA_MINING__MINER_ADDRESS=$address; else unset ZAKURA_MINING__MINER_ADDRESS; fi
  entrypoint.sh zakurad & child=$!
  while kill -0 "$child" 2>/dev/null; do
    sleep 5 & wait $!
    if [ "$(payout)" != "$address" ]; then
      echo "Payout address changed. Restarting the node."
      kill -TERM "$child"; wait "$child"; continue 2
    fi
  done
  wait "$child"; exit $?
done
