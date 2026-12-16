#!/usr/bin/env python3
"""制作の隔離とモデルライセンスを検査する(標準ライブラリのみ)。"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from uuid import UUID

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE_OR_PRECOND = 2
EXIT_ISOLATION_VIOLATION = 3
EXIT_LICENSE_VIOLATION = 4

MODEL_LICENSE_LOCK = Path(__file__).resolve().parents[1] / "assets/model-licenses.lock.json"
_ALLOWED_LICENSES = frozenset({"ACML-1.0", "CC0-1.0"})


def check_container_runtime_isolation(proc_root="/proc", uid=None) -> list[str]:
    """検査できない項目も違反とする。理由が空のときだけ合格。"""
    root = Path(proc_root)
    reasons = []

    def read(name):
        try:
            return (root / name).read_text(encoding="ascii").splitlines()
        except (OSError, UnicodeError) as e:
            reasons.append(f"{name}: 検査できない ({e})")
            return None

    dev = read("net/dev")
    if dev is not None:
        names = {line.partition(":")[0].strip() for line in dev[2:] if ":" in line}
        if "lo" not in names or any(":" not in line for line in dev[2:]):
            reasons.append("net/dev: lo を含む NIC 一覧を確認できない")
        if names - {"lo"}:
            reasons.append(f"net/dev: 非ループバック NIC: {', '.join(sorted(names - {'lo'}))}")

    for name in ("net/route", "net/ipv6_route"):
        routes = read(name)
        if routes is None:
            continue
        ipv6 = name == "net/ipv6_route"
        if not ipv6:
            if not routes or routes[0].split()[:1] != ["Iface"]:
                reasons.append(f"{name}: 経路表の見出しが不正")
                continue
            routes = routes[1:]
        for route in routes:
            fields = route.split()
            if len(fields) != (10 if ipv6 else 11):
                reasons.append(f"{name}: 不正な経路行: {route}")
            elif (iface := fields[-1 if ipv6 else 0]) != "lo":
                reasons.append(f"{name}: 非ループバック経路: {iface}")

    status = read("self/status")
    if status is not None:
        caps = [line.partition(":")[2].strip() for line in status if line.startswith("CapEff:")]
        if len(caps) != 1 or not re.fullmatch(r"[0-9a-fA-F]+", caps[0]):
            reasons.append("self/status: CapEff を確認できない")
        elif int(caps[0], 16):
            reasons.append(f"self/status: CapEff={caps[0]} (0 が必要)")

    if uid is None:
        if not hasattr(os, "getuid"):
            reasons.append("uid: root でないことを確認できない")
        elif 0 in (os.getuid(), os.geteuid()):
            reasons.append("uid: root 実行は禁止")
    elif uid == 0:
        reasons.append("uid: root 実行は禁止")
    return reasons


def enforce_isolation(proc_root="/proc", uid=None) -> None:
    reasons = check_container_runtime_isolation(proc_root, uid)
    if reasons:
        print("隔離違反:\n  " + "\n  ".join(reasons), file=sys.stderr)
        raise SystemExit(EXIT_ISOLATION_VIOLATION)


def check_docker_inspect_hardening(tts_inspect: dict, worker_inspect: dict) -> list[str]:
    """Inspect オブジェクト 2 件を検査し、起動判断に使う違反理由を返す。"""
    reasons = []
    targets = {
        f"container:{value.removeprefix('/')}"
        for key in ("Id", "Name")
        if isinstance(tts_inspect, dict)
        and isinstance(value := tts_inspect.get(key), str) and value.removeprefix('/')
    }
    for role, info, modes in (("tts", tts_inspect, {"none"}), ("worker", worker_inspect, targets)):
        if not isinstance(info, dict) or not all(isinstance(info.get(k), dict) for k in ("HostConfig", "Config")):
            reasons.append(f"{role}: inspect の HostConfig / Config が不正")
            continue
        host, config = info["HostConfig"], info["Config"]
        mode = host.get("NetworkMode")
        if not isinstance(mode, str) or mode not in modes:
            reasons.append(f"{role}: NetworkMode={mode!r}; {', '.join(sorted(modes)) or 'tts ID/名'} が必要")
        drop = host.get("CapDrop")
        if not isinstance(drop, list) or "ALL" not in drop:
            reasons.append(f"{role}: CapDrop に ALL が必要")
        if host.get("CapAdd") not in (None, []):
            reasons.append(f"{role}: CapAdd は禁止")
        if host.get("Privileged") is not False:
            reasons.append(f"{role}: Privileged は false が必要")
        if host.get("PortBindings") not in (None, {}):
            reasons.append(f"{role}: PortBindings は禁止")
        if host.get("PublishAllPorts", False) is not False:
            reasons.append(f"{role}: PublishAllPorts は禁止")
        settings = info.get("NetworkSettings")
        if isinstance(settings, dict) and (ports := settings.get("Ports")) is not None:
            if not isinstance(ports, dict) or any(p is not None for p in ports.values()):
                reasons.append(f"{role}: NetworkSettings.Ports に公開ポートがある")
        for ns_key in ("PidMode", "IpcMode", "UsernsMode"):
            if host.get(ns_key) == "host":
                reasons.append(f"{role}: {ns_key}=host は禁止")
        if host.get("Devices") not in (None, []):
            reasons.append(f"{role}: HostConfig.Devices の直接公開は禁止")
        if role == "worker" and host.get("DeviceRequests") not in (None, []):
            reasons.append(f"{role}: worker への DeviceRequests は禁止")
        sec_opt = host.get("SecurityOpt")
        if isinstance(sec_opt, list) and any(
            isinstance(o, str) and ("unconfined" in o.lower() or "label=disable" in o.lower() or "label:disable" in o.lower())
            for o in sec_opt
        ):
            reasons.append(f"{role}: SecurityOpt の unconfined / label=disable 指定は禁止")

        def _check_mount_source(src: str, rw: bool) -> None:
            low = src.lower().rstrip("/")
            if (
                "docker.sock" in low
                or low in ("/var/run", "/run", "/var/lib/docker")
                or low.startswith(("/var/run/", "/run/", "/var/lib/docker/"))
            ):
                reasons.append(f"{role}: 危険なソケット/ランタイムマウント ({src}) は禁止")
            elif rw and src.rstrip("/") == "":
                reasons.append(f"{role}: ルート / の書込み可能マウントは禁止")

        binds = host.get("Binds")
        if isinstance(binds, list):
            for entry in binds:
                if not isinstance(entry, str):
                    continue
                parts = entry.split(":")
                src = parts[0]
                opts = parts[2] if len(parts) >= 3 else ""
                rw = "ro" not in opts.split(",")
                _check_mount_source(src, rw)

        mounts = info.get("Mounts")
        if isinstance(mounts, list):
            if role == "tts" and len(mounts) > 1:
                reasons.append(f"{role}: Mounts は承認済みモデル 1 件のみ許可（現在 {len(mounts)} 件）")
            for m in mounts:
                if not isinstance(m, dict):
                    continue
                src = str(m.get("Source") or "")
                rw = bool(m.get("RW", True))
                _check_mount_source(src, rw)
                if role == "tts" and rw:
                    reasons.append(f"{role}: Mounts は読み取り専用 (RW=false) が必要 ({src})")

        user = config.get("User")
        account = user.partition(":")[0].strip().lower() if isinstance(user, str) else ""
        if not account or account == "root" or re.fullmatch(r"[+-]?0+", account):
            reasons.append(f"{role}: User に非 root を指定する")
    return reasons


def _valid_uuid(value) -> bool:
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def _valid_sha256(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{64}", value))


def load_model_license_lock(lock_path: Path) -> tuple[list[str], list[str], dict]:
    """空の approved_models も有効なロック。制作時は必ず登録済みモデルとの照合が必要。"""
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    allowed = lock["allowed_licenses"]
    denied = lock["denied_license_patterns"]
    models = lock["approved_models"]
    if not (isinstance(allowed, list) and allowed and
            all(isinstance(x, str) and x in _ALLOWED_LICENSES for x in allowed) and
            isinstance(denied, list) and all(isinstance(x, str) and x for x in denied) and
            isinstance(models, list)):
        raise ValueError("ライセンスリストまたは approved_models が不正")
    approved = {}
    for entry in models:
        if not (isinstance(entry, dict) and _valid_uuid(entry.get("uuid")) and
                _valid_sha256(entry.get("sha256")) and entry.get("license") in allowed and
                not any(p.casefold() in entry["license"].casefold() for p in denied)):
            raise ValueError("approved_models に不正な uuid / sha256 / license")
        if entry["uuid"] in approved:
            raise ValueError("approved_models に重複した uuid")
        approved[entry["uuid"]] = entry
    return allowed, denied, approved


def check_model_license(model_info: dict, lock_path: Path) -> list[str]:
    """審査済みロックを、呼び出し側が採取した UUID / 実ファイル SHA-256 / license と照合する。"""
    try:
        allowed, denied, approved = load_model_license_lock(lock_path)
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as e:
        return [f"モデルロックを検査できない: {e}"]

    if not isinstance(model_info, dict):
        return ["モデル情報は JSON オブジェクトが必要"]
    uuid, sha, license_id = (model_info.get(key) for key in ("uuid", "sha256", "license"))
    if license_id not in allowed or any(p.casefold() in license_id.casefold() for p in denied):
        return [f"license が未許可: {license_id!r}"]
    if not _valid_uuid(uuid) or uuid not in approved:
        return [f"未登録または不正なモデル uuid: {uuid!r}"]
    locked = approved[uuid]
    reasons = []
    if not _valid_sha256(sha) or sha != locked["sha256"]:
        reasons.append(f"モデル {uuid}: sha256 がロックと一致しない")
    if license_id != locked["license"]:
        reasons.append(f"モデル {uuid}: license がロックと一致しない")
    return reasons


def _read_inspect(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list) and len(data) == 1:
        return data[0]
    return data


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--proc-root", default="/proc", help="コンテナ内の procfs")
    parser.add_argument("--tts-inspect", type=Path, help="tts の docker inspect JSON")
    parser.add_argument("--worker-inspect", type=Path, help="worker の docker inspect JSON")
    parser.add_argument("--check-license", action="store_true", help="モデルライセンスロックを検査する")
    parser.add_argument("--lock", type=Path, default=MODEL_LICENSE_LOCK, help="モデルライセンスロック JSON")
    parser.add_argument("--meta", help="モデルメタ情報 JSON 文字列")
    args = parser.parse_args(argv)
    if args.check_license:
        if args.tts_inspect or args.worker_inspect:
            parser.error("--check-license は --tts-inspect / --worker-inspect と併用できない")
        try:
            meta = json.loads(args.meta or "null")
        except (ValueError, RecursionError) as e:
            print(f"モデルライセンス違反: --meta が不正: {e}", file=sys.stderr)
            return EXIT_LICENSE_VIOLATION
        reasons = check_model_license(meta, args.lock)
        if reasons:
            print("モデルライセンス違反:\n  " + "\n  ".join(reasons), file=sys.stderr)
            return EXIT_LICENSE_VIOLATION
        return EXIT_OK
    if args.tts_inspect or args.worker_inspect:
        if not (args.tts_inspect and args.worker_inspect):
            parser.error("--tts-inspect と --worker-inspect は両方必要")
        try:
            reasons = check_docker_inspect_hardening(_read_inspect(args.tts_inspect), _read_inspect(args.worker_inspect))
        except (OSError, ValueError, RecursionError) as e:
            reasons = [f"docker inspect が読めない: {e}"]
    else:
        reasons = check_container_runtime_isolation(args.proc_root)
    if reasons:
        print("隔離違反:\n  " + "\n  ".join(reasons), file=sys.stderr)
        return EXIT_ISOLATION_VIOLATION
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
