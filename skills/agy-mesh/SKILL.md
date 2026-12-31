---
name: agy-mesh
description: >-
  Cross-machine Antigravity session-to-session messaging in zero-MCP Code Mode
  (Python SDK + CLI) over LAN/Tailscale via ACP (`agy acp`). Use when asked to
  talk to, run tasks on, inspect sessions on, or fan out work across another
  machine (e.g. MacBook, Windows desktop, Linux box) in the user's mesh.
---

# agy-mesh (Code Mode)

Use `agy-mesh` via Python (`from agy_mesh import Mesh`) or CLI (`agy-mesh` /
`python -m agy_mesh`) instead of loading always-on MCP schemas. Configuration
lives in `~/.agy-mesh/config.json`.

## Python Code Mode (Preferred for Multi-Step / Parallel Work)

Run a single Python snippet to check peers, dispatch ACP sessions, send
follow-ups, or fan out in parallel across machines in one turn:

```python
from agy_mesh import Mesh

m = Mesh()

# 1. Check online peers & latency
print(m.peers())

# 2. List ACP + Desktop App sessions on a peer
print(m.sessions("mac", source="all"))

# 3. Start a persistent multi-turn ACP session on a peer
r1 = m.start("mac", "Inspect ~/project and summarize git status", cwd="~/project")
sid = r1["sessionId"]
print(r1.get("reply"))

# 4. Send a follow-up in the same stateful session
r2 = m.send("mac", sid, "Run the unit tests and report failures")
print(r2.get("reply"))

# 5. Async long-running turn + poll
r_async = m.start("mac", "Run full benchmark suite", wait=False)
status = m.read("mac", r_async["sessionId"])

# 6. Parallel fan-out across machines
both = m.fanout(["windows", "mac"], "Report hostname, CPU load, and free disk GB")
```

## Quick CLI One-Liners

```bash
agy-mesh peers
agy-mesh sessions mac
agy-mesh start mac "Summarize ~/ghostbay-mac" --cwd ~/ghostbay-mac
agy-mesh send mac <session-id> "Follow-up question"
agy-mesh read mac <session-id>
agy-mesh exec mac "uname -a"
```

If `agy-mesh` is not on `PATH`, run `python -m agy_mesh` (or `python3 -m agy_mesh`)
from the `agy-mesh` directory.
