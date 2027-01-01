# agy-mesh

**Cross-machine Antigravity session-to-session messaging powered by ACP (`agy acp`) and zero-token Code Mode.**

Zero external dependencies (pure Python 3 standard library). Works symmetrically across **Windows, macOS, and Linux** over your LAN or Tailscale — so an Antigravity session on one machine can directly start, message, follow up on, read, and fan out across Antigravity sessions on your other machines without opening a browser tab or paying always-on MCP schema token overhead.

## Why `agy-mesh`?

- **Zero-Token Code Mode (Default):** Install the lightweight Antigravity `SKILL.md` (`install-skill`) and use `from agy_mesh import Mesh` or the `agy-mesh` CLI directly. Unrelated chats pay **0 tool-schema tokens**, and multi-machine fan-out (`m.fanout(...)`) runs in a single turn.
- **Native ACP (`agy acp`) on every peer:** Each peer daemon wraps Google Antigravity's native [Agent Client Protocol](https://agentclientprotocol.com) JSON-RPC server (`agy acp`) for persistent, stateful multi-turn sessions (`session/new`, `session/prompt`, `session/list`, `session/resume`, `session/cancel`) with structured streaming updates.
- **Automatic LAN IP Sync (`v0.3.0`):** Daemons exchange HMAC-SHA256 signed UDP LAN beacons (`:7433`, every 10 s) plus HTTP `POST /announce` on IP changes — automatically updating `~/.agy-mesh/config.json` across sleep/wake and DHCP IP rotation without static IPs or `.local` mDNS.
- **Desktop App visibility:** Also reads Antigravity Desktop App conversation transcripts (`~/.gemini/antigravity/brain/*`) so you can inspect active GUI sessions from any other machine.
- **Optional MCP compatibility:** If you use an environment without shell access, an optional stdio & Streamable HTTP MCP adapter is still included.

```text
┌─────────────────────────────┐         LAN / Tailscale (Bearer Auth)         ┌─────────────────────────────┐
│ Machine A (e.g. Windows)    │                                               │ Machine B (e.g. macOS)      │
│  Antigravity App / CLI      │                                               │  agy-mesh daemon (:7433)    │
│    └─ Code Mode (Skill/SDK) ├────────────── HTTP + JSON ───────────────────►│    ├─ ACP Manager (agy acp) │
│  agy-mesh daemon (:7433)    │◄───────────── HTTP + JSON ────────────────────┤    ├─ App Transcript Reader │
└─────────────────────────────┘                                               │    └─ Direct /exec (opt-in) │
                                                                              └─────────────────────────────┘
```

## Quickstart

### Prerequisites
- Python 3.9+ (no `pip install` required — zero third-party packages)
- [Antigravity CLI (`agy`)](https://antigravity.google/docs/getting-started) installed and signed in on each machine where you want to host ACP sessions

### 1. Initialize & Start on Machine A (e.g. Windows)
```bash
git clone https://github.com/dmyoung1994/agy-mesh.git
cd agy-mesh

python -m agy_mesh init --name windows --peer mac=http://192.168.1.20:7433
python -m agy_mesh install-skill
python -m agy_mesh install-autostart   # Starts now & auto-starts at login (Windows/macOS/Linux)
```

Copy the auto-generated shared `token` from `~/.agy-mesh/config.json`.

### 2. Initialize & Start on Machine B (e.g. macOS)
Either clone this repo or pull the bundle straight over LAN from Machine A:
```bash
mkdir -p ~/agy-mesh
curl -fsSL -H "Authorization: Bearer <SHARED_TOKEN>" \
  http://192.168.1.10:7433/bundle.tar.gz | tar -xz -C ~/agy-mesh
cd ~/agy-mesh

python3 -m agy_mesh init --name mac --token <SHARED_TOKEN> --peer windows=http://192.168.1.10:7433
python3 -m agy_mesh install-skill
python3 -m agy_mesh install-autostart   # Installs LaunchAgent / Startup / systemd & starts now
```

## Code Mode Python SDK

```python
from agy_mesh import Mesh

m = Mesh()

# Check online peers and latency
print(m.peers())

# List ACP sessions and Desktop App conversations on Mac
print(m.sessions("mac", source="all"))

# Start a persistent multi-turn ACP session on Mac
r1 = m.start("mac", "Check disk space and git status in ~/project", cwd="~/project")
r2 = m.send("mac", r1["sessionId"], "Summarize any uncommitted files")

# Async long-running turn + poll
job = m.start("mac", "Run full test suite", wait=False)
status = m.read("mac", job["sessionId"])

# Parallel fan-out across machines in one turn
results = m.fanout(["windows", "mac"], "Report hostname, OS version, and uptime")
```

## CLI Usage

```bash
# Check peer connectivity and latency
python -m agy_mesh peers

# List sessions on the Mac
python -m agy_mesh sessions mac

# Start a stateful multi-turn ACP session on the Mac
python -m agy_mesh start mac "Check system specs and remember codeword EAGLE-99"

# Send a follow-up to the same session
python -m agy_mesh send mac <session_id> "What codeword did I ask you to remember?"

# Read an ACP session or Desktop App conversation transcript
python -m agy_mesh read mac <session_id>

# Run a fast shell command on a peer
python -m agy_mesh exec mac "uname -a"
```

## Optional MCP Mode

Code Mode (`install-skill`) is recommended to avoid injecting tool schemas into every conversation. If you prefer always-on MCP tools (`mesh_list_peers`, `mesh_list_sessions`, `mesh_start_session`, `mesh_send_message`, `mesh_read_session`, `mesh_cancel_session`, `mesh_exec`) or the daemon's Streamable HTTP endpoint (`POST /mcp`):

```bash
python -m agy_mesh install-mcp     # Register in ~/.gemini/config/mcp_config.json & agy CLI
python -m agy_mesh uninstall-mcp   # Switch back to zero-token Code Mode
```

## Security Notes

- Designed strictly for **trusted private networks** (home LAN, WireGuard, or Tailscale). Do **not** expose port `7433` to the public internet.
- Every route (except `/ping`) requires a 256-bit shared Bearer token verified with constant-time `hmac.compare_digest`.
- `~/.agy-mesh/config.json` is written with `0600` permissions on POSIX systems and is never committed to git.
- Pass `--no-exec` during `init` (or set `"allow_exec": false`) to restrict a peer to ACP sessions only without direct shell `/exec`.

## Tests

```bash
python tests/test_mesh.py
```

## License

MIT — see [LICENSE](LICENSE).
