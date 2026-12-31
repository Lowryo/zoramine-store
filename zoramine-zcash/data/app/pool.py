"""Zcash solo pool: a stratum server (ZIP 301), a status page, and nothing outside the standard library.

The node builds each block, including the coinbase that pays the saved address. The pool hands out
its header, checks every share, and sends solved blocks back to the node."""
import asyncio, hashlib, json, os, secrets, signal, struct, time, urllib.request
from collections import deque

NETWORK = os.environ.get("NETWORK", "main")
RPC = os.environ.get("RPC_URL", "http://node:8232")
DATA = os.environ.get("DATA_DIR", "/data")
PORT = int(os.environ.get("STRATUM_PORT", "3336"))
N, K = (48, 5) if NETWORK == "regtest" else (200, 9)
PREFIXES = {b"\x1c\xb8", b"\x1c\xbd"} if NETWORK == "main" else {b"\x1d\x25", b"\x1c\xba"}
SPACING = 25                       # seconds between blocks since NU7
MAX256 = 1 << 256
MIN_WORK, START_WORK = 8, 1 << 17  # solutions per share; vardiff takes it from there
SHARE_SECONDS = 15
APP = os.path.dirname(os.path.abspath(__file__))


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


# --- Equihash -----------------------------------------------------------------------------------
BITS = N // (K + 1)
PER_HASH = 512 // N
SOL_BYTES = (1 << K) * (BITS + 1) // 8
PERSON = b"ZcashPoW" + struct.pack("<II", N, K)


def compact_size(n):
    return bytes([n]) if n < 253 else b"\xfd" + struct.pack("<H", n) if n < 65536 else b"\xfe" + struct.pack("<I", n)


def valid_solution(header, sol):
    """header is the 140 bytes up to and including the nonce."""
    if len(sol) != SOL_BYTES:
        return False
    packed, count, mask = int.from_bytes(sol, "big"), 1 << K, (1 << (BITS + 1)) - 1
    idx = [(packed >> ((count - 1 - i) * (BITS + 1))) & mask for i in range(count)]
    if len(set(idx)) != count:
        return False
    base = hashlib.blake2b(header, digest_size=PER_HASH * N // 8, person=PERSON)
    rows = []
    for i in idx:
        h = base.copy()
        h.update(struct.pack("<I", i // PER_HASH))
        at = i % PER_HASH * N // 8
        rows.append((int.from_bytes(h.digest()[at:at + N // 8], "big"), i))
    for level in range(1, K + 1):
        rest, merged = N - BITS * (level if level < K else K + 1), []
        for (a, first), (b, second) in zip(rows[::2], rows[1::2]):
            x = a ^ b
            if x >> rest or first >= second:
                return False
            merged.append((x, first))
        rows = merged
    return True


def sha256d(b):
    return hashlib.sha256(hashlib.sha256(b).digest()).digest()


def valid_address(a):
    alphabet, n = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz", 0
    if not isinstance(a, str) or len(a) != 35 or any(c not in alphabet for c in a):
        return False
    for c in a:
        n = n * 58 + alphabet.index(c)
    if n >> 208:
        return False
    raw = n.to_bytes(26, "big")
    return raw[:2] in PREFIXES and sha256d(raw[:-4])[:4] == raw[-4:]


# --- Node ---------------------------------------------------------------------------------------
class RpcError(Exception):
    pass


def _rpc(method, params, timeout):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(RPC, body, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            reply = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            reply = json.load(e)
        except ValueError:
            raise OSError(f"HTTP {e.code}")
    if reply.get("error"):
        raise RpcError(reply["error"].get("message", "error"))
    return reply.get("result")


async def rpc(method, *params, timeout=15):
    return await asyncio.to_thread(_rpc, method, list(params), timeout)


class Job:
    def __init__(self, number, t):
        self.id = format(number, "x")
        roots = t["defaultroots"]
        rev = lambda h: bytes.fromhex(h)[::-1]
        self.version = struct.pack("<I", t["version"])
        self.prev, self.merkle = rev(t["previousblockhash"]), rev(roots["merkleroot"])
        self.commitments, self.bits = rev(roots["blockcommitmentshash"]), rev(t["bits"])
        self.time, self.min_time, self.max_time = t["curtime"], t["mintime"], t["maxtime"]
        self.target, self.height = int(t["target"], 16), t["height"]
        self.txs = [t["coinbasetxn"]["data"]] + [x["data"] for x in t["transactions"]]
        self.seen = set()

    def params(self, clean):
        return [self.id, self.version.hex(), self.prev.hex(), self.merkle.hex(), self.commitments.hex(),
                struct.pack("<I", self.time).hex(), self.bits.hex(), clean]


# --- Pool ---------------------------------------------------------------------------------------
class Worker:
    def __init__(self, name):
        self.name, self.accepted, self.rejected, self.best = name, 0, 0, 0
        self.last, self.miners, self.minutes = 0, 0, deque()   # minutes: [minute, work]

    def add(self, work):
        add_minute(self.minutes, work)


def add_minute(d, work):
    m = int(time.time() // 60)
    if d and d[-1][0] == m:
        d[-1][1] += work
    else:
        d.append([m, work])
    while d and d[0][0] < m - 1440:
        d.popleft()


def rate(d, minutes):
    """Solutions per second over the window, or since the first share if that is shorter."""
    now = time.time()
    part = [x for x in d if x[0] > now / 60 - minutes]
    if not part:
        return 0
    return sum(x[1] for x in part) / max(60, min(minutes * 60, now - d[0][0] * 60))


class Pool:
    def __init__(self):
        self.jobs, self.number, self.current = {}, 0, None
        self.miners, self.workers, self.minutes = set(), {}, deque()
        self.best, self.blocks, self.points, self.payout, self.dirty = 0, [], [], "", False
        self.chain, self.info, self.eos, self.subsidy = None, {}, 0, 0
        self.problem = "Starting"
        try:
            with open(f"{DATA}/state.json") as f:
                s = json.load(f)
            self.best, self.blocks, self.points = s["best"], s["blocks"], s["points"]
        except (OSError, ValueError, KeyError):
            pass
        try:
            with open(f"{DATA}/payout") as f:
                a = f.read().strip()
            self.payout = a if valid_address(a) else ""
        except OSError:
            pass

    def write(self, name, text):
        tmp = f"{DATA}/{name}.tmp"
        with open(tmp, "w") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, f"{DATA}/{name}")

    def save(self):
        self.dirty = False
        try:
            self.write("state.json", json.dumps({"best": self.best, "blocks": self.blocks, "points": self.points}))
        except OSError as e:
            log("Could not save:", e)

    def set_payout(self, a):
        self.write("payout", a)
        self.payout, self.current = a, None
        self.jobs.clear()                 # work that pays the old address is refused from here on
        log("Payout address set to", a)

    # Work: a long poll returns as soon as the chain tip or the transactions change.
    async def follow_templates(self):
        poll_id = None
        while True:
            if not self.payout or not self.miners:
                poll_id, self.current = None, None
                self.jobs.clear()
                await asyncio.sleep(1)
                continue
            address = self.payout
            try:
                t = await rpc("getblocktemplate", {"longpollid": poll_id} if poll_id else {}, timeout=300)
            except RpcError as e:
                self.problem, poll_id = str(e), None
                self.current = None
                await asyncio.sleep(5)
                continue
            except (OSError, ValueError):
                self.problem, poll_id, self.current = "The node is not answering", None, None
                await asyncio.sleep(3)
                continue
            if address != self.payout or not await self.pays(t, address):
                self.current = poll_id = None
                self.problem = "Waiting for the node to use the new payout address"
                await asyncio.sleep(3)
                continue
            poll_id, self.problem = t["longpollid"], ""
            self.number += 1
            job = Job(self.number, t)
            clean = self.current is None or self.current.prev != job.prev
            if clean:
                self.jobs.clear()
            self.jobs[job.id] = self.current = job
            for old in list(self.jobs)[:-20]:
                del self.jobs[old]
            for m in list(self.miners):
                m.send_job(clean)
            await asyncio.sleep(0 if clean else 5)

    async def pays(self, t, address):
        """The coinbase must contain an output to the saved address."""
        n = 0
        for c in address:
            n = n * 58 + "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz".index(c)
        raw = n.to_bytes(26, "big")
        key = raw[2:22].hex()
        script = f"76a914{key}88ac" if raw[:2] in (b"\x1c\xb8", b"\x1d\x25") else f"a914{key}87"
        return script in t["coinbasetxn"]["data"]

    async def follow_node(self):
        turn = 0
        while True:
            try:
                self.chain = await rpc("getblockchaininfo")
                self.info = await rpc("getinfo")
                if turn % 60 == 0:
                    eos = await rpc("getdeprecationinfo")
                    self.eos = (eos.get("end_of_service") or {}).get("block_height", 0)
                    if self.synced():
                        self.subsidy = (await rpc("getblocksubsidy")).get("miner", 0)
                if turn % 6 == 0:
                    await self.check_blocks()
                turn += 1
            except RpcError as e:
                log("Node:", e)
                turn += 1
            except (OSError, ValueError):
                self.chain, turn = None, 0
            await asyncio.sleep(10)

    def synced(self):
        c = self.chain
        return bool(c and (NETWORK == "regtest" or c["blocks"] > 0 and c["estimatedheight"] - c["blocks"] < 40))

    async def check_blocks(self):
        for b in self.blocks:
            if b["status"] in ("confirmed", "orphaned", "rejected") or self.chain["blocks"] < b["height"]:
                continue
            on_chain = await rpc("getblockhash", b["height"]) == b["hash"]
            depth = self.chain["blocks"] - b["height"] + 1
            status = ("confirmed" if depth >= 100 else "maturing") if on_chain else ("orphaned" if depth > 10 else b["status"])
            if status != b["status"] or b.get("depth") != depth:
                self.dirty = self.dirty or status != b["status"]
                b["status"], b["depth"] = status, depth

    async def housekeeping(self):
        """A chart point every 10 minutes, and one write to disk only if something changed."""
        while True:
            await asyncio.sleep(600)
            r = rate(self.minutes, 10)
            if r or (self.points and self.points[-1][1]):
                self.points = (self.points + [[int(time.time()), round(r, 1)]])[-144:]
                self.dirty = True
            for name in [n for n, w in self.workers.items() if not w.miners and time.time() - w.last > 86400]:
                del self.workers[name]
            if self.dirty:
                self.save()

    async def solved(self, job, header, sol, value, worker):
        raw = header + compact_size(len(sol)) + sol
        block = {"height": job.height, "hash": sha256d(raw)[::-1].hex(), "time": int(time.time()),
                 "worker": worker, "reward": self.subsidy, "status": "submitted"}
        log("BLOCK FOUND", job.height, block["hash"], "by", worker)
        data = raw.hex() + compact_size(len(job.txs)).hex() + "".join(job.txs)
        self.blocks = [block] + self.blocks[:199]
        self.save()                       # on disk before anything can go wrong
        for attempt in range(5):
            try:
                answer = await rpc("submitblock", data, timeout=60)
                log("Node's answer:", answer or "accepted")
                if answer == "rejected":
                    block["status"] = "rejected"
                elif answer in (None, "duplicate"):
                    block["status"] = "maturing"
                else:
                    await asyncio.sleep(2)
                    continue
                break
            except (RpcError, OSError, ValueError) as e:
                log("Submitting failed, trying again:", e)
                await asyncio.sleep(1)
        self.save()

    def status(self):
        c = self.chain or {}
        job = self.current
        difficulty = MAX256 // (job.target + 1) if job else 0
        if not difficulty and c.get("difficulty") and self.synced():
            difficulty = c["difficulty"] * 8192
        now = time.time()
        pool_rate = rate(self.minutes, 10)
        return {
            "network": NETWORK, "port": PORT, "payout": self.payout, "problem": self.problem if self.miners else "",
            "node": {"up": bool(c), "blocks": c.get("blocks", 0), "tip": c.get("estimatedheight", 0),
                     "disk": c.get("size_on_disk", 0), "peers": self.info.get("connections", 0),
                     "synced": self.synced(), "version": os.environ.get("NODE_VERSION", ""),
                     "lastBlock": self.eos or int(os.environ.get("NODE_LAST_BLOCK", "0"))},
            "rates": [pool_rate, rate(self.minutes, 60), rate(self.minutes, 1440)],
            "networkRate": difficulty / SPACING, "difficulty": difficulty, "best": self.best, "subsidy": self.subsidy,
            "eta": difficulty / pool_rate if pool_rate and difficulty else 0,
            "miners": len(self.miners), "points": self.points,
            "workers": [{"name": w.name, "online": w.miners, "rate": rate(w.minutes, 10), "accepted": w.accepted,
                         "rejected": w.rejected, "best": w.best, "last": int(now - w.last) if w.last else -1}
                        for w in sorted(self.workers.values(), key=lambda w: (-w.miners, w.name))],
            "blocks": self.blocks[:50]}


class Miner:
    """One stratum connection."""
    def __init__(self, pool, reader, writer):
        self.pool, self.reader, self.writer = pool, reader, writer
        self.nonce1, self.worker, self.subscribed = secrets.token_bytes(4), None, False
        self.work, self.previous, self.times, self.since = START_WORK, START_WORK, deque(maxlen=30), time.time()

    def send(self, obj):
        if self.writer.transport.get_write_buffer_size() > 1 << 20:
            self.writer.close()           # not reading any more
        elif not self.writer.is_closing():
            self.writer.write(json.dumps(obj).encode() + b"\n")

    def send_target(self):
        self.send({"id": None, "method": "mining.set_target", "params": [format((MAX256 - 1) // self.work, "064x")]})

    def send_job(self, clean):
        if self.worker and self.subscribed and self.pool.current:
            self.retarget()
            self.send({"id": None, "method": "mining.notify", "params": self.pool.current.params(clean)})

    def retarget(self):
        """New difficulty goes out just before a job, aiming at one share every 15 seconds."""
        now, n = time.time(), len(self.times)
        waited = now - self.since
        if n < 8 and waited < 60:
            return
        wanted = self.work * max(n, 0.5) * SHARE_SECONDS / max(waited, 1)
        wanted = int(max(MIN_WORK, min(self.work * 8, max(self.work / 8, wanted))))
        self.times.clear()
        self.since = now
        if not 0.7 < wanted / self.work < 1.4:
            self.previous, self.work = self.work, wanted
            self.send_target()

    async def run(self):
        pool = self.pool
        try:
            while line := await asyncio.wait_for(self.reader.readline(), 900):
                try:
                    m = json.loads(line)
                    method, params, ident = m.get("method"), m.get("params") or [], m.get("id")
                    if not isinstance(params, list):
                        raise ValueError
                except (ValueError, AttributeError):
                    return
                if method == "mining.subscribe":
                    self.subscribed = True
                    self.send({"id": ident, "result": [None, self.nonce1.hex()], "error": None})
                elif method == "mining.authorize":
                    self.authorize(str(params[0]) if params else "")
                    self.send({"id": ident, "result": True, "error": None})
                    self.send_target()
                    self.send_job(True)
                elif method == "mining.submit":
                    error = self.submit(params)
                    if self.worker:
                        if error:
                            self.worker.rejected += 1
                        else:
                            self.worker.accepted += 1
                    self.send({"id": ident, "result": not error, "error": error})
                elif method == "mining.extranonce.subscribe":
                    self.send({"id": ident, "result": True, "error": None})
                elif ident is not None:
                    self.send({"id": ident, "result": None, "error": [20, "Not supported", None]})
                await self.writer.drain()
        except (asyncio.TimeoutError, ConnectionError, ValueError, asyncio.LimitOverrunError):
            pass
        finally:
            pool.miners.discard(self)
            if self.worker:
                self.worker.miners -= 1
            self.writer.close()

    def authorize(self, user):
        address, _, name = user.partition(".")
        name = "".join(c for c in (name or ("" if valid_address(address) else address)) if c.isalnum() or c in "-_ ")[:32] or "miner"
        if self.worker:
            self.worker.miners -= 1
        if name not in self.pool.workers and len(self.pool.workers) >= 200:
            name = "other"
        self.worker = self.pool.workers.setdefault(name, Worker(name))
        self.worker.miners += 1
        log("Miner connected:", name)

    def submit(self, p):
        if not self.worker:
            return [24, "Log in first", None]
        try:
            job = self.pool.jobs.get(p[1])
            ntime, nonce2, sol = bytes.fromhex(p[2]), bytes.fromhex(p[3]), bytes.fromhex(p[4])
        except (IndexError, TypeError, ValueError):
            return [20, "Malformed share", None]
        if not job:
            return [21, "Job not found", None]
        size = compact_size(SOL_BYTES)
        if len(ntime) != 4 or len(nonce2) != 28 or not sol.startswith(size) or len(sol) != len(size) + SOL_BYTES:
            return [20, "Malformed share", None]
        if not job.min_time <= struct.unpack("<I", ntime)[0] <= job.max_time:
            return [20, "Time out of range", None]
        header = job.version + job.prev + job.merkle + job.commitments + ntime + job.bits + self.nonce1 + nonce2
        value = int.from_bytes(sha256d(header + sol), "little")
        block = value <= job.target
        # A share sent just before a rise in difficulty still counts
        credit = self.work if value <= MAX256 // self.work else self.previous
        if not block and value > MAX256 // min(self.work, self.previous):
            return [23, "Low difficulty share", None]
        if value in job.seen:
            return [22, "Duplicate share", None]
        if not valid_solution(header, sol[len(size):]):
            return [20, "Invalid solution", None]
        job.seen.add(value)
        w, difficulty = self.worker, MAX256 // (value + 1)
        self.times.append(time.time())
        w.last = time.time()
        w.best = max(w.best, difficulty)
        w.add(credit)
        add_minute(self.pool.minutes, credit)
        if difficulty > self.pool.best:
            self.pool.best, self.pool.dirty = difficulty, True
        if block:
            task = asyncio.create_task(self.pool.solved(job, header, sol[len(size):], value, w.name))
            TASKS.add(task)
            task.add_done_callback(TASKS.discard)
        return None


TASKS = set()


async def main():
    pool = Pool()

    async def stratum(reader, writer):
        if len(pool.miners) >= 100:
            return writer.close()
        m = Miner(pool, reader, writer)
        pool.miners.add(m)
        await m.run()

    async def web(reader, writer):
        def reply(code, body, kind="application/json"):
            body = body if isinstance(body, bytes) else json.dumps(body).encode()
            writer.write(f"HTTP/1.1 {code}\r\nContent-Type: {kind}\r\nContent-Length: {len(body)}\r\n"
                         "Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\n".encode() + body)
        try:
            head = (await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)).decode("latin-1").split("\r\n")
            method, path, _ = head[0].split(" ", 2)
            path = path.split("?")[0]
            headers = {k.lower(): v.strip() for k, _, v in (h.partition(":") for h in head[1:])}
            if method == "GET" and path == "/":
                with open(f"{APP}/index.html", "rb") as f:
                    reply("200 OK", f.read(), "text/html; charset=utf-8")
            elif method == "GET" and path == "/api/status":
                reply("200 OK", pool.status())
            elif method == "POST" and path == "/api/payout":
                size = int(headers.get("content-length", "0"))
                # Another website cannot send this header without the browser asking first, and we never agree
                if headers.get("x-zcash-pool") != "1" or not 0 < size < 500:
                    reply("403 Forbidden", {"error": "Refused."})
                else:
                    a = json.loads(await asyncio.wait_for(reader.readexactly(size), 10)).get("address")
                    a = a.strip() if isinstance(a, str) else a
                    if not valid_address(a):
                        reply("400 Bad Request", {"error": "That isn't a valid transparent Zcash address. It should start with t1 or t3."})
                    else:
                        if a != pool.payout:
                            pool.set_payout(a)
                        reply("200 OK", {"ok": True})
            else:
                reply("404 Not Found", {"error": "Not found"})
            await writer.drain()
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, ValueError, AttributeError):
            pass
        except OSError as e:
            log("Page:", e)
            reply("500 Internal Server Error", {"error": "Could not save. Check the app's disk space and logs."})
        finally:
            writer.close()

    await asyncio.start_server(stratum, "0.0.0.0", PORT, limit=8192)
    await asyncio.start_server(web, "0.0.0.0", int(os.environ.get("WEB_PORT", "8080")), limit=16384)
    log("Pool ready on port", PORT)
    stop = asyncio.Event()
    for s in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(s, stop.set)
    jobs = [asyncio.create_task(f()) for f in (pool.follow_templates, pool.follow_node, pool.housekeeping)]
    done, _ = await asyncio.wait([*jobs, asyncio.create_task(stop.wait())], return_when=asyncio.FIRST_COMPLETED)
    for t in done:
        t.result()                        # a crash in a loop ends the process, and Docker restarts it
    if TASKS:
        await asyncio.wait(TASKS, timeout=20)
    pool.save()
    os._exit(0)                           # a long poll may still be waiting in a thread


if __name__ == "__main__":
    asyncio.run(main())
