"""CLI entrypoint for agy-mesh (init, daemon, mcp, install-mcp, peers, sessions, start, send, read, exec)."""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import subprocess
import sys
from pathlib import Path

from .config import default_agy_bin, default_machine_name, detect_lan_ip, load_config, sanitize_peer_url, save_config
from .daemon import run_daemon
from .mcp_server import run_mcp_stdio
from .mcp_tools import execute_tool


def _install_mcp(repo_root: Path) -> None:
    py_exe = sys.executable
    mcp_entry = str(repo_root / "run_mcp.py")

    # 1. Global Antigravity Desktop App config: ~/.gemini/config/mcp_config.json
    app_cfg_path = Path.home() / ".gemini" / "config" / "mcp_config.json"
    app_cfg_path.parent.mkdir(parents=True, exist_ok=True)
    if app_cfg_path.exists():
        raw_cfg = app_cfg_path.read_text(encoding="utf-8").strip()
        data = json.loads(raw_cfg) if raw_cfg else {}
    else:
        data = {}
    servers = data.setdefault("mcpServers", {})
    servers["agy-mesh"] = {
        "command": py_exe,
        "args": [mcp_entry],
    }
    app_cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"Registered agy-mesh in Antigravity App MCP config: {app_cfg_path}")

    # 2. Antigravity CLI (`agy mcp add`)
    agy_bin = default_agy_bin()
    try:
        proc = subprocess.run(
            [agy_bin, "mcp", "add", "agy-mesh", py_exe, mcp_entry],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode == 0:
            print(f"Registered agy-mesh in Antigravity CLI via `{agy_bin} mcp add`")
        else:
            print(f"Note: `{agy_bin} mcp add` returned {proc.returncode}: {proc.stderr.strip()}")
    except Exception as exc:
        print(f"Note: Could not register via agy CLI ({exc}); App config is written.")


def _uninstall_mcp() -> None:
    # 1. Remove from ~/.gemini/config/mcp_config.json
    app_cfg_path = Path.home() / ".gemini" / "config" / "mcp_config.json"
    if app_cfg_path.exists():
        raw_cfg = app_cfg_path.read_text(encoding="utf-8").strip()
        data = json.loads(raw_cfg) if raw_cfg else {}
        servers = data.get("mcpServers", {})
        if "agy-mesh" in servers:
            del servers["agy-mesh"]
            app_cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            print(f"Removed agy-mesh from Antigravity App MCP config: {app_cfg_path}")
        else:
            print(f"agy-mesh was not present in {app_cfg_path}")

    # 2. Remove from Antigravity CLI (`agy mcp remove`)
    agy_bin = default_agy_bin()
    try:
        proc = subprocess.run(
            [agy_bin, "mcp", "remove", "agy-mesh"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode == 0:
            print(f"Removed agy-mesh from Antigravity CLI via `{agy_bin} mcp remove`")
    except Exception:
        pass


def _install_skill(repo_root: Path) -> None:
    src = repo_root / "skills" / "agy-mesh" / "SKILL.md"
    if not src.exists():
        raise FileNotFoundError(f"Skill template not found at {src}")
    dst_dir = Path.home() / ".gemini" / "antigravity" / "skills" / "agy-mesh"
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / "SKILL.md"
    dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    print(f"Installed zero-token Code Mode skill to {dst}")


def _install_autostart(repo_root: Path, start_now: bool = True) -> None:
    py_exe = str(Path(sys.executable).resolve())
    cfg_dir = Path.home() / ".agy-mesh"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    log_path = cfg_dir / "daemon.log"

    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        startup_dir = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
        startup_dir.mkdir(parents=True, exist_ok=True)
        vbs_path = startup_dir / "agy-mesh-daemon.vbs"

        cmd_path = cfg_dir / "start_daemon.cmd"
        cmd_content = (
            "@echo off\r\n"
            f'set "PYTHONPATH={repo_root}"\r\n'
            f'cd /d "{repo_root}"\r\n'
            f'"{py_exe}" -u -m agy_mesh daemon >> "{log_path}" 2>&1\r\n'
        )
        cmd_path.write_text(cmd_content, encoding="utf-8")

        vbs_content = (
            'Set WshShell = CreateObject("WScript.Shell")\r\n'
            f'WshShell.Run """{cmd_path}""", 0, False\r\n'
            "Set WshShell = Nothing\r\n"
        )
        vbs_path.write_text(vbs_content, encoding="utf-8")
        print(f"Installed Windows login autostart: {vbs_path}")
        print(f"Launcher script: {cmd_path} (logs -> {log_path})")
        if start_now:
            subprocess.Popen(
                ["wscript.exe", str(vbs_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
            print("Started agy-mesh daemon in background.")
        return

    if sys.platform == "darwin":
        agents_dir = Path.home() / "Library" / "LaunchAgents"
        agents_dir.mkdir(parents=True, exist_ok=True)
        plist_path = agents_dir / "com.agy-mesh.daemon.plist"
        plist_data = {
            "Label": "com.agy-mesh.daemon",
            "ProgramArguments": [py_exe, "-u", "-m", "agy_mesh", "daemon"],
            "WorkingDirectory": str(repo_root),
            "EnvironmentVariables": {
                "PYTHONPATH": str(repo_root),
                "PATH": f"{Path.home() / '.local' / 'bin'}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            },
            "RunAtLoad": True,
            "KeepAlive": True,
            "StandardOutPath": str(log_path),
            "StandardErrorPath": str(log_path),
        }
        with plist_path.open("wb") as fh:
            plistlib.dump(plist_data, fh)
        print(f"Installed macOS LaunchAgent: {plist_path}")
        if start_now:
            uid = os.getuid()
            subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(plist_path)], capture_output=True)
            proc = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(plist_path)], capture_output=True, text=True)
            if proc.returncode == 0:
                print("Loaded and started com.agy-mesh.daemon via launchctl.")
            else:
                print(f"Note: launchctl bootstrap returned {proc.returncode}: {proc.stderr.strip()}")
        return

    # Linux systemd --user
    unit_dir = Path.home() / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    unit_path = unit_dir / "agy-mesh.service"
    unit_content = (
        "[Unit]\n"
        "Description=agy-mesh cross-machine Antigravity peer daemon\n"
        "After=network-online.target\n\n"
        "[Service]\n"
        f"WorkingDirectory={repo_root}\n"
        f"Environment=PYTHONPATH={repo_root}\n"
        f"ExecStart={py_exe} -u -m agy_mesh daemon\n"
        "Restart=always\n"
        "RestartSec=3\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )
    unit_path.write_text(unit_content, encoding="utf-8")
    print(f"Installed Linux systemd user unit: {unit_path}")
    if start_now:
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
        proc = subprocess.run(["systemctl", "--user", "enable", "--now", "agy-mesh.service"], capture_output=True, text=True)
        if proc.returncode == 0:
            print("Enabled and started agy-mesh.service.")
        else:
            print(f"Note: systemctl returned {proc.returncode}: {proc.stderr.strip()}")


def _uninstall_autostart() -> None:
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        vbs_path = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "agy-mesh-daemon.vbs"
        cmd_path = Path.home() / ".agy-mesh" / "start_daemon.cmd"
        for p in (vbs_path, cmd_path):
            if p.exists():
                p.unlink()
                print(f"Removed {p}")
        return
    if sys.platform == "darwin":
        plist_path = Path.home() / "Library" / "LaunchAgents" / "com.agy-mesh.daemon.plist"
        if plist_path.exists():
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(plist_path)], capture_output=True)
            plist_path.unlink()
            print(f"Unloaded and removed {plist_path}")
        return
    unit_path = Path.home() / ".config" / "systemd" / "user" / "agy-mesh.service"
    if unit_path.exists():
        subprocess.run(["systemctl", "--user", "disable", "--now", "agy-mesh.service"], capture_output=True)
        unit_path.unlink()
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
        print(f"Disabled and removed {unit_path}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agy-mesh",
        description="Cross-machine Antigravity session-to-session bridge (ACP + MCP)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Create/update ~/.agy-mesh/config.json")
    p_init.add_argument("--name", default=default_machine_name())
    p_init.add_argument("--port", type=int, default=7433)
    p_init.add_argument("--token", default=None, help="Shared bearer token (auto-generated if omitted)")
    p_init.add_argument("--peer", action="append", default=[], help="Peer entry NAME=http://IP:PORT")
    p_init.add_argument("--no-exec", action="store_true", help="Disable /exec direct shell tool")

    sub.add_parser("daemon", help="Run the LAN ACP + MCP peer daemon")
    p_auto = sub.add_parser("install-autostart", help="Start agy-mesh daemon automatically at login (Windows/macOS/Linux)")
    p_auto.add_argument("--no-start", action="store_true", help="Install autostart entry without launching immediately")
    sub.add_parser("uninstall-autostart", help="Remove login autostart entry for agy-mesh daemon")
    sub.add_parser("mcp", help="Run the stdio MCP server")
    sub.add_parser("install-skill", help="Install zero-token Code Mode SKILL.md into ~/.gemini/antigravity/skills")
    sub.add_parser("install-mcp", help="Register agy-mesh MCP server in Antigravity App & CLI")
    sub.add_parser("uninstall-mcp", help="Remove agy-mesh MCP server (use Code Mode Skill + CLI instead)")
    sub.add_parser("peers", help="Check health of all configured peers")

    p_ls = sub.add_parser("sessions", help="List sessions on a peer")
    p_ls.add_argument("peer", nargs="?", default="local")
    p_ls.add_argument("--source", choices=["all", "acp", "app"], default="all")

    p_start = sub.add_parser("start", help="Start a new ACP session on a peer")
    p_start.add_argument("peer")
    p_start.add_argument("prompt")
    p_start.add_argument("--cwd", default=None)
    p_start.add_argument("--model", default=None)
    p_start.add_argument("--async", dest="is_async", action="store_true")
    p_start.add_argument("--timeout", type=float, default=180.0)

    p_send = sub.add_parser("send", help="Send a follow-up message to an ACP session")
    p_send.add_argument("peer")
    p_send.add_argument("session_id")
    p_send.add_argument("message")
    p_send.add_argument("--async", dest="is_async", action="store_true")
    p_send.add_argument("--timeout", type=float, default=180.0)

    p_read = sub.add_parser("read", help="Read an ACP or App session on a peer")
    p_read.add_argument("peer")
    p_read.add_argument("session_id")
    p_read.add_argument("--source", choices=["auto", "acp", "app"], default="auto")
    p_read.add_argument("--tail", type=int, default=10)

    p_exec = sub.add_parser("exec", help="Run a quick shell command on a peer")
    p_exec.add_argument("peer")
    p_exec.add_argument("command")
    p_exec.add_argument("--cwd", default=None)
    p_exec.add_argument("--timeout", type=float, default=30.0)

    args = parser.parse_args(argv)

    if args.cmd == "init":
        cfg = load_config()
        cfg["name"] = args.name
        cfg["port"] = args.port
        if args.token:
            cfg["token"] = args.token
        cfg["allow_exec"] = not args.no_exec
        cfg.setdefault("peers", {})[args.name] = f"http://{detect_lan_ip()}:{args.port}"
        for item in args.peer:
            if "=" not in item:
                raise SystemExit(f"Invalid --peer '{item}', expected NAME=http://IP:PORT")
            k, v = item.split("=", 1)
            cfg["peers"][k.strip()] = sanitize_peer_url(v)
        path = save_config(cfg)
        print(f"Saved config to {path}")
        print(json.dumps({**cfg, "token": cfg["token"][:8] + "…"}, indent=2))
        return 0

    if args.cmd == "daemon":
        run_daemon()
        return 0

    if args.cmd == "install-autostart":
        _install_autostart(Path(__file__).resolve().parent.parent, start_now=not args.no_start)
        return 0

    if args.cmd == "uninstall-autostart":
        _uninstall_autostart()
        return 0

    if args.cmd == "mcp":
        run_mcp_stdio()
        return 0

    if args.cmd == "install-skill":
        _install_skill(Path(__file__).resolve().parent.parent)
        return 0

    if args.cmd == "install-mcp":
        _install_mcp(Path(__file__).resolve().parent.parent)
        return 0

    if args.cmd == "uninstall-mcp":
        _uninstall_mcp()
        return 0

    if args.cmd == "peers":
        print(json.dumps(execute_tool("mesh_list_peers", {}), indent=2))
        return 0

    if args.cmd == "sessions":
        print(json.dumps(execute_tool("mesh_list_sessions", {"peer": args.peer, "source": args.source}), indent=2))
        return 0

    if args.cmd == "start":
        out = execute_tool(
            "mesh_start_session",
            {
                "peer": args.peer,
                "prompt": args.prompt,
                "cwd": args.cwd,
                "model": args.model,
                "wait": not args.is_async,
                "timeout_s": args.timeout,
            },
        )
        print(json.dumps(out, indent=2))
        return 0

    if args.cmd == "send":
        out = execute_tool(
            "mesh_send_message",
            {
                "peer": args.peer,
                "session_id": args.session_id,
                "message": args.message,
                "wait": not args.is_async,
                "timeout_s": args.timeout,
            },
        )
        print(json.dumps(out, indent=2))
        return 0

    if args.cmd == "read":
        out = execute_tool(
            "mesh_read_session",
            {
                "peer": args.peer,
                "session_id": args.session_id,
                "source": args.source,
                "tail": args.tail,
            },
        )
        print(json.dumps(out, indent=2))
        return 0

    if args.cmd == "exec":
        out = execute_tool(
            "mesh_exec",
            {
                "peer": args.peer,
                "command": args.command,
                "cwd": args.cwd,
                "timeout_s": args.timeout,
            },
        )
        print(json.dumps(out, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
