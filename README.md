# agy-mesh

**Cross-machine Antigravity session-to-session messaging powered by ACP (`agy acp`) and MCP.**

Zero external dependencies (pure Python 3 standard library). Works symmetrically across **Windows, macOS, and Linux** over your LAN or Tailscale — so an Antigravity session on your desktop can directly spin up, message, follow up on, and read Antigravity sessions on your Mac (and vice versa) via native MCP tools without opening a browser tab.

## Why `agy-mesh`?

- **MCP on the calling side:** Every Antigravity App and CLI session automatically gets 7 native cross-machine tools (`mesh_list_peers`, `mesh_list_sessions`, `mesh_start_session`, `mesh_send_message`, `mesh_read_session`, `mesh_cancel_session`, `mesh_exec`).
- **ACP (`agy acp`) on the target machine:** Each peer daemon wraps Google Antigravity's native [Agent Client Protocol](https://agentclientprotocol.com) JSON-RPC server (`agy acp`) for stateful multi-turn sessions (`session/new`, `session/prompt`, `session/list`, `session/resume`, `session/cancel`) with structured streaming updates.
- **Desktop App visibility:** Also reads Antigravity Desktop App conversation transcripts (`~/.gemini/antigravity/brain/*`) so you can inspect active GUI sessions from any other machine.
- **Streamable HTTP MCP included:** Each daemon also serves `POST /mcp` directly in addition to the local stdio launcher `run_mcp.py`.

```text
┌─────────────────────────────┐         LAN / Tailscale (Bearer Auth)         ┌─────────────────────────────┐
│ Machine A (e.g. Windows)    │                                               │ Machine B (e.g. macOS)      │
│  Antigravity App / CLI      │                                               │  agy-mesh daemon (:7433)    │
│    └─ MCP stdio (run_mcp.py)├────────────── HTTP + JSON ───────────────────►│    ├─ ACP Manager (agy acp) │
│  agy-mesh daemon (:7433)    │◄───────────── HTTP + JSON ────────────────────┤    ├─ App Transcript Reader │
└─────────────────────────────┘                                               │    └─ Direct /exec (opt-in) │
                                                                              └─────────────────────────────┘
```

## Quickstart

### Prerequisites
- Python 3.9+ (no `pip install` needed — zero third-party packages)
- [Antigravity CLI (`agy`)](https://antigravity.google/docs/getting-started) installed and signed in on each machine where you want to host ACP sessions

### 1. Initialize & Start on Machine A (e.g. Windows)
```bash
git clone https://github.com/dmyoung1994/agy-mesh.git
cd agy-mesh

python -m agy_mesh init --name windows --peer mac=http://192.168.1.20:7433
python -m agy_mesh install-mcp
python -m agy_mesh daemon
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
python3 -m agy_mesh install-mcp
nohup python3 -m agy_mesh daemon > ~/.agy-mesh/daemon.log 2>&1 </dev/null &
```

> **Note:** `install-mcp` registers `agy-mesh` in both `~/.gemini/config/mcp_config.json` (Antigravity Desktop App) and `agy mcp add` (Antigravity CLI). Start a new conversation (or refresh **MCP Servers** in Antigravity) to see the tools immediately.

### 3. Optional editable CLI install
```bash
pip install -e .
agy-mesh peers
```

## MCP Tools Exposed

| Tool | Description |
|---|---|
| `mesh_list_peers` | Checks live health, OS, latency, and active ACP session counts across all configured peers |
| `mesh_list_sessions` | Lists ACP sessions and Antigravity Desktop App conversations on a peer (`source="all"\|"acp"\|"app"`) |
| `mesh_start_session` | Starts a new persistent ACP session on a peer and sends an initial prompt (`wait=true` or async `wait=false`) |
| `mesh_send_message` | Sends a follow-up message to an existing ACP session on any peer, preserving full multi-turn context |
| `mesh_read_session` | Reads live streaming progress, tool events, and message history of an ACP or Desktop App session |
| `mesh_cancel_session` | Cancels an in-flight turn on a peer ACP session |
| `mesh_exec` | Runs a quick non-interactive shell command on a peer (disable with `init --no-exec` or `"allow_exec": false`) |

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

# Run a fast shell command on a peer
python -m agy_mesh exec mac "uname -a"
```

## Security Notes

- Designed strictly for **trusted private networks** (home LAN, WireGuard, or Tailscale). Do **not** expose port `7433` to the public internet.
- Every route (except `/ping`) requires a 256-bit shared Bearer token verified with constant-time `hmac.compare_digest`.
- `~/.agy-mesh/config.json` is written with `0600` permissions on POSIX systems and is never committed to git.
- Pass `--no-exec` during `init` (or set `"allow_exec": false`) if you want to restrict a peer to ACP sessions only without direct shell `/exec`.

## Tests

```bash
python tests/test_mesh.py
```

## License

MIT — see [LICENSE](LICENSE).
