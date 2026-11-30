"""Register the official desktop Sidecar. Run as the Antigravity desktop user."""

import argparse
import getpass
import json
import os
import re
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit


PACKAGE = Path(__file__).resolve().parents[1]
ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{1,50}")
KEY_PATTERN = re.compile(r"[A-Za-z0-9_-]{32,128}")


def dump(path: Path, data: dict) -> None:
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as sink:
        json.dump(data, sink, ensure_ascii=False, indent=2)
    temporary.replace(path)


def install(root: Path, runtime: Path, ident: str, url: str, key: str) -> None:
    parsed = urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port or parsed.path:
        raise ValueError("Use an HTTP URL bound to 127.0.0.1.")
    if not KEY_PATTERN.fullmatch(key):
        raise ValueError("Invalid worker key.")
    if not (PACKAGE / "worker.py").is_file() or not (PACKAGE / "artifacts.py").is_file():
        raise ValueError("The installed plugin bundle is incomplete.")
    python = Path(sys.executable)
    if os.name == "nt":
        python = python.with_name("pythonw.exe")
    if not python.is_file():
        raise ValueError("The selected Python interpreter has no background executable.")
    if not (root / "config.json").is_file():
        raise ValueError("Open and sign in to Antigravity once before adding this Sidecar.")

    project_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"astrbot.antigravity/sidecar/{ident}"))
    config_path = root / "config.json"
    old = config_path.read_bytes()
    config = json.loads(old)
    manifest = root / "sidecars" / ident / "sidecar.json"
    project = root / "projects" / f"{project_id}.json"
    if manifest.exists() or project.exists() or ident in config.get("sidecars", {}):
        raise RuntimeError("This Sidecar ID is already registered.")
    state, workspace = runtime / "state", runtime / "workspace"
    for path in (state, workspace, manifest.parent, project.parent):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    worker_config = state / "config.json"
    if worker_config.exists():
        raise RuntimeError("The runtime folder already contains worker configuration.")
    grants = [f"read_file({workspace.as_posix()})", f"write_file({workspace.as_posix()})"]
    dump(worker_config, {"bridge_url": url, "worker_key": key, "workspace": str(workspace), "state": str(state)})
    dump(project, {
        "id": project_id,
        "name": "AstrBot batch reports",
        "projectResources": {"resources": [{"folderUri": workspace.as_uri()}]},
        "permissionGrants": {"permissionGrants": {
            "allow": grants,
            "deny": ["command(*)", "execute_url(*)", "download_url(*)"],
        }, "v2Migrated": True},
        "sidecar": {"sidecarId": ident},
    })
    dump(manifest, {
        "display_name": "AstrBot 批量问答工作器",
        "command": str(python),
        "args": ["-m", "astrbot_plugin_antigravity_batch.worker", "--config", str(worker_config)],
        "env": {"PYTHONPATH": str(PACKAGE.parent), "PYTHONUNBUFFERED": "1"},
        "restart_policy": "on-failure",
        "agent_permissions": {"workspace_uris": [workspace.as_uri()], "access_grants": grants},
    })
    versions = [value.get("schemaVersion") for value in config.get("sidecars", {}).values()]
    schema = next((value for value in versions if isinstance(value, int)), 1)
    config.setdefault("sidecars", {})[ident] = {
        "enabled": True, "projectId": project_id, "schemaVersion": schema,
        "resolvedPermissions": {"accessGrants": grants},
    }
    if config_path.read_bytes() != old:
        raise RuntimeError("Antigravity changed its configuration during installation.")
    dump(config_path, config)
    print(f"Enabled {ident}; worker credentials were kept local.")


def remove(root: Path, ident: str) -> None:
    path = root / "config.json"
    old = path.read_bytes()
    config = json.loads(old)
    entry = config.get("sidecars", {}).get(ident)
    if not entry:
        return
    expected = str(uuid.uuid5(uuid.NAMESPACE_URL, f"astrbot.antigravity/sidecar/{ident}"))
    if entry["projectId"] != expected:
        raise RuntimeError("The requested Sidecar does not belong to this installer.")
    if path.read_bytes() != old:
        raise RuntimeError("Antigravity changed its configuration. Try again.")
    del config["sidecars"][ident]
    dump(path, config)
    project = root / "projects" / f"{expected}.json"
    manifest = root / "sidecars" / ident / "sidecar.json"
    for item in (project, manifest):
        item.unlink(missing_ok=True)
    print(f"Removed {ident}; runtime data remains in the chosen directory.")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["install", "remove"])
    parser.add_argument("--id", default="astrbot-antigravity-batch")
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--bridge", default="http://127.0.0.1:18768")
    parser.add_argument("--worker-key-file", type=Path)
    args = parser.parse_args()
    if not ID_PATTERN.fullmatch(args.id):
        parser.error("Invalid Sidecar ID.")
    root = Path.home() / ".gemini" / "config"
    if args.action == "remove":
        remove(root, args.id)
        return
    if args.runtime is None:
        parser.error("--runtime is required for installation.")
    value = (
        args.worker_key_file.read_text(encoding="utf-8").strip() if args.worker_key_file
        else getpass.getpass("Worker key: ")
    )
    install(root, args.runtime.resolve(), args.id, args.bridge, value)


if __name__ == "__main__":
    main()
