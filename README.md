# Zoramine Store

A 5tratumOS custom store with one app: a pruned Zcash full node.

## Install

1. Create a **public** GitHub repo called `zoramine-store`, default branch `main`.
2. Push everything in this folder to it, including the hidden `.github` folder:

   ```bash
   git init -b main && git add -A && git commit -m "Zcash Node"
   git remote add origin https://github.com/Lowryo/zoramine-store.git
   git push -u origin main
   ```

3. In 5tratumOS: **App Store > Add custom store**, paste the repo URL, install **Zcash Node**.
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

| | Node | Dashboard |
|---|---|---|
| CPU | 1 core, low priority | 0.25 core |
| Memory cap | 3 GB | 32 MB |

To change them, edit `zoramine-zcash/docker-compose.yml`.

The dashboard is read-only and open to your LAN. The node's RPC port is not published.
