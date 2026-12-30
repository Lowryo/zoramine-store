#!/bin/sh
# Runs only when the page asks. Fixed read-only calls; takes no input.
rpc() {
  r=$(wget -qO- -T 4 --header 'Content-Type: application/json' \
    --post-data "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"$1\",\"params\":[]}" \
    http://node:8232 2>/dev/null)
  printf '%s' "${r:-null}"
}
chain=$(rpc getblockchaininfo)
info=null
[ "$chain" = null ] || info=$(rpc getinfo)
free=$(df -k /www | awk 'END{print $(NF-2)}')
printf 'Content-Type: application/json\r\nCache-Control: no-store\r\n\r\n'
printf '{"chain":%s,"info":%s,"freeKb":%s,"version":"%s","lastBlock":%s}\n' \
  "$chain" "$info" "${free:-0}" "$NODE_VERSION" "${NODE_LAST_BLOCK:-0}"
