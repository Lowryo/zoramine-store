# Zoramine Store

A 5tratumOS custom store: a pruned Zcash node with a solo pool, and a Cheetahcoin (CHTA) solo pool for small miners.

## Install

1. Create a **public** GitHub repo called `zoramine-store`, default branch `main`.
2. Push everything in this folder to it, including the hidden `.github` folder:

   ```bash
   git init -b main && git add -A && git commit -m "Zcash Node"
   git remote add origin https://github.com/Lowryo/zoramine-store.git
   git push -u origin main
   ```

3. In 5tratumOS: **App Store > Add custom store**, paste the repo URL, install **Zcash Solo**.
4. Open it from its tile, or at `http://<pi-address>/apps/zoramine-zcash/`.

## Before installing

- App data must be on an SSD with at least 50 GB free.
- `docker info 2>&1 | grep -i "memory limit"` should print nothing. If it warns, the
  kernel is ignoring memory limits, so the 3 GB cap will not apply.

## Updates

Zcash node releases shut themselves down after a set block. The current one, 1.11.0,
stops after block 3,752,904, around 6 January 2027. The dashboard shows the date.

The GitHub workflow checks for a new Zakura 1.x release every 12 hours, pins it by
digest and commits it here. You then update the app in the 5tratumOS App Store. A 2.x
release needs a manual look first. Check the Actions tab if updates seem to stop.

## Limits

| | Node | Pool and page |
|---|---|---|
| CPU | 1 core, low priority | 0.5 core |
| Memory cap | 3 GB | 128 MB |

To change them, edit `zoramine-zcash/docker-compose.yml`.

## Mining Zcash

Save a transparent address (t1 or t3) on the page, then point an Equihash (200,9) miner at
`stratum+tcp://<pi-address>:3336` with any worker name. Blocks pay the saved address directly, with no fee.
Miners get work once the node has synced. Anyone on your LAN can open the page and change the address.
The node's RPC port is not published. `data/app/pool.py` is the whole pool, using only Python's standard library.

## CHTA Solo

A Cheetahcoin (CHTA) node and solo pool for small miners. Packages Craig Donnachie's Cheetahcoin
Core and Cheetahcoin Solo Pool images, unchanged.
Point a miner at `stratum+tcp://<pi-address>:54327`, username `CHTA_ADDRESS.worker`, password `x`.
New miners start at difficulty 0.001. Larger miners can use the password `d=1024`.
Rewards go to the address in the username. The node's own wallet is turned off. The node is pruned to about 2 GB of block files, plus its index.
Updates are manual: bump the two image tags and digests.
