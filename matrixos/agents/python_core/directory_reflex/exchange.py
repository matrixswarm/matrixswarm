"""Directory Reflex v1. Standalone Linux provisioner and local AI client."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.exceptions import InvalidSignature

BASE = Path("/var/lib/matrix-reflex")
JOBS = ("system.health", "alerts.summary", "directory.check")
LIMIT = 8192
TTL = 60


def require(ok):
    if not ok:
        raise ValueError("Invalid Directory Reflex record or permissions")


def encode(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True, allow_nan=False).encode()


def signed(key, kind, data):
    body = encode(data)
    sig = key.sign(b"matrixswarm.reflex.v1/" + kind + b"\0" + body)
    return encode({"data": data, "signature": sig.hex()})


def verified(public, kind, raw):
    require(len(raw) <= LIMIT)
    msg = json.loads(raw)
    require(isinstance(msg, dict) and set(msg) == {"data", "signature"} and encode(msg) == raw)
    require(isinstance(msg["data"], dict) and isinstance(msg["signature"], str))
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(public)).verify(
        bytes.fromhex(msg["signature"]), b"matrixswarm.reflex.v1/" + kind + b"\0" + encode(msg["data"]))
    return msg["data"]


def read_file(path, uid, private=False):
    # Examine the inode without opening devices, following links or blocking on FIFOs.
    handle = os.open(path, os.O_PATH | os.O_NOFOLLOW)
    try:
        info = os.fstat(handle)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1
                and info.st_size <= LIMIT and not info.st_mode & (0o077 if private else 0o022))
        with open(f"/proc/self/fd/{handle}", "rb") as stream:
            raw = stream.read(LIMIT+1)
        require(len(raw) == info.st_size)
        return raw
    finally:
        os.close(handle)


def publish(folder, name, raw):
    require(len(raw) <= LIMIT and re.fullmatch(r"[a-f0-9]{32}\.json", name))
    tmp = folder / ("." + secrets.token_hex(16))
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o640)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
        os.replace(tmp, folder / name)
    finally:
        tmp.unlink(missing_ok=True)


def location(pair):
    require(isinstance(pair, str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", pair))
    return BASE / pair


def provision(pair, client, swarm):
    """Create a new pairing, never replace an existing key or directory."""
    import pwd
    root = location(pair)
    ai, agent = pwd.getpwnam(client).pw_uid, pwd.getpwnam(swarm).pw_uid
    require(os.geteuid() == 0 and ai and agent and ai != agent)
    BASE.mkdir(mode=0o711, exist_ok=True)
    for p in (BASE.parent.parent, BASE.parent, BASE):
        st = p.lstat()
        require(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022)
    root.mkdir(mode=0o700)
    def acl(folder, grants):
        subprocess.run(["/usr/bin/setfacl", "-m", grants, str(folder)], check=True)
    record = dict(pair=pair, client_uid=ai, swarm_uid=agent)
    for name, uid in (("client", ai), ("reflex", agent)):
        key = Ed25519PrivateKey.generate()
        path = root / (name + ".key")
        with path.open("xb") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(key.private_bytes_raw())
        os.chown(path, uid, -1)
        record[name + "_public"] = key.public_key().public_bytes_raw().hex()
    for name in ("inbox", "outbox", "state"):
        folder = root / name
        folder.mkdir(mode=0o700)
        os.chown(folder, agent, -1)
        os.chmod(folder, 0o700)
    # Named ACLs isolate the two accounts without sharing a login group.
    acl(root/"inbox", f"u:{ai}:-wx,d:u:{agent}:r--,d:g::---,d:o::---")
    acl(root/"outbox", f"u:{ai}:r-x,d:u:{ai}:r--,d:g::---,d:o::---")
    (root/"pair.json").write_bytes(encode(record))
    os.chmod(root/"pair.json", 0o644)
    acl(root, f"u:{ai}:--x,u:{agent}:--x")
    return record


def open_pair(pair, side):
    root = location(pair)
    for directory in (BASE, root):
        info = directory.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0)
    record = json.loads(read_file(root/"pair.json", 0))
    require(record["pair"] == pair and record["client_uid"] != record["swarm_uid"])
    uid = record["client_uid" if side == "client" else "swarm_uid"]
    require(uid == os.geteuid() and uid != 0)
    key = Ed25519PrivateKey.from_private_bytes(read_file(root/(side+".key"), uid, private=True))
    require(key.public_key().public_bytes_raw().hex() == record[side+"_public"])
    for name in ("inbox", "outbox", "state"):
        info = (root/name).lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == record["swarm_uid"])
    return root, record, key


def request(pair, job, timeout=45):
    """One typed request. Only a signed, fresh, correlated response is returned."""
    require(job in JOBS and 0 < timeout <= TTL)
    root, record, key = open_pair(pair, "client")
    rid = secrets.token_hex(16)
    data = dict(pair=pair, id=rid, job=job, issued=int(time.time()))
    name = rid + ".json"
    publish(root/"inbox", name, signed(key, b"request", data))
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            raw = read_file(root/"outbox"/name, record["swarm_uid"])
        except FileNotFoundError:
            time.sleep(0.2)
            continue
        reply = verified(record["reflex_public"], b"response", raw)
        require(set(reply) == {"request", "status", "result", "at"} and reply["request"] == data
                and type(reply["at"]) is int and data["issued"] <= reply["at"] <= time.time()+5
                and reply["status"] in ("ok", "denied", "unavailable", "timeout", "busy")
                and isinstance(reply["result"], dict))
        return reply
    raise TimeoutError("No verified reply within the deadline")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    init = subs.add_parser("provision")
    init.add_argument("pair")
    init.add_argument("client_account")
    init.add_argument("swarm_account")
    ask = subs.add_parser("request")
    ask.add_argument("pair")
    ask.add_argument("job", choices=JOBS)
    args = parser.parse_args()
    try:
        if args.action == "provision":
            value = provision(args.pair, args.client_account, args.swarm_account)
        else:
            value = request(args.pair, args.job)
        print(encode(value).decode())
        if value.get("status", "ok") != "ok":
            raise SystemExit(2)
    except (InvalidSignature, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Reflex {args.action} failed ({type(error).__name__}).\n")
