#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deterministic release packager, strict validator, and GitHub Release publisher for agy-flow-pilot.

Zero third-party dependencies. Run via:
    python -S -B scripts/release_package.py [--allow-dirty] [--skip-fetch] [--publish]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from typing import Iterable, List, Optional, Sequence, Tuple

DEFAULT_GH_REPO = "AZAR1428/agy-flow-pilot"
FIXED_ZIP_TIME: Tuple[int, int, int, int, int, int] = (2026, 1, 1, 0, 0, 0)
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
RE_WIN_HOME = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:(?:\\{1,2}|/)Users(?:\\{1,2}|/)([A-Za-z0-9._-]+)")
RE_UNIX_HOME = re.compile(r"(?<![A-Za-z0-9_.-])/(?:Users|home)/([A-Za-z0-9._-]+)")

PLACEHOLDER_USERNAMES = frozenset(
    {
        "user",
        "username",
        "yourname",
        "your_name",
        "name",
        "public",
        "default",
        "shared",
        "example",
        "runner",
        "ubuntu",
        "admin",
        "administrator",
    }
)

BINARY_SUFFIXES = frozenset(
    {
        ".exe",
        ".dll",
        ".pyd",
        ".so",
        ".dylib",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".ico",
        ".zip",
        ".gz",
        ".7z",
        ".woff",
        ".woff2",
        ".ttf",
        ".eot",
        ".pdf",
        ".sqlite",
        ".db",
    }
)

REQUIRED_ZIP_ENTRIES = frozenset(
    {
        "plugin.json",
        "install.ps1",
        "VERSION",
        "mcp_config.json",
        "sidecars/pilot/sidecar.json",
        "scripts/fast_io_mcp.py",
        "sidecars/pilot/host/FlowPilotHost.exe",
        "rules/AGENTS.md",
        "skills/fast-io/SKILL.md",
    }
)

FORBIDDEN_EXACT_ENTRIES = frozenset(
    {
        "scripts/pre_publish_audit.py",
        "scripts/build_host.ps1",
        "scripts/release_package.py",
        ".install-manifest.json",
        ".audit-denylist.local",
        ".env",
        ".gitignore",
    }
)

FORBIDDEN_SUFFIXES = (".cs", ".csproj", ".pdb", ".pyc", ".pyo", ".tmp", ".bak", ".log")
FORBIDDEN_DIR_COMPONENTS = frozenset({"tests", "__pycache__", ".git", "bin", "obj", "dist", "nodes", "hook_state"})


def fail(msg: str) -> None:
    print(f"[release-package] ERROR: {msg}", file=sys.stderr)
    raise SystemExit(1)


def log(msg: str) -> None:
    print(f"[release-package] {msg}")


def run_cmd(
    cmd: Sequence[str],
    *,
    cwd: Optional[pathlib.Path] = None,
    capture: bool = True,
    timeout: int = 180,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    try:
        proc = subprocess.run(
            list(cmd),
            cwd=str(cwd) if cwd else None,
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.PIPE if capture else None,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except OSError as exc:
        fail(f"Failed to execute {cmd[0]!r}: {exc}")
    if check and proc.returncode != 0:
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        detail = "\n".join(part for part in (out, err) if part)
        fail(f"Command failed (exit {proc.returncode}): {' '.join(cmd)}\n{detail}")
    return proc


def find_executable(name: str, explicit: str, fallbacks: Sequence[str]) -> str:
    if explicit:
        if os.path.isfile(explicit):
            return explicit
        fail(f"Explicit {name} executable not found: {explicit}")
    found = shutil.which(name)
    if found and os.path.isfile(found):
        return found
    for cand in fallbacks:
        if cand and os.path.isfile(cand):
            return cand
    fail(f"Required executable not found: {name}")
    return ""


def find_optional_executable(name: str, explicit: str, fallbacks: Sequence[str]) -> str:
    if explicit:
        if os.path.isfile(explicit):
            return explicit
        fail(f"Explicit {name} executable not found: {explicit}")
    found = shutil.which(name)
    if found and os.path.isfile(found):
        return found
    for cand in fallbacks:
        if cand and os.path.isfile(cand):
            return cand
    return ""


def resolve_tools(args: argparse.Namespace) -> dict[str, str]:
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local_app = os.environ.get("LOCALAPPDATA", "")
    user_home = os.environ.get("USERPROFILE", "")
    sys_root = os.environ.get("SystemRoot", r"C:\Windows")

    tools = {
        "python": sys.executable,
        "git": find_executable(
            "git",
            args.git,
            [
                os.path.join(pf, "Git", "cmd", "git.exe"),
                os.path.join(pf86, "Git", "cmd", "git.exe"),
                os.path.join(local_app, "Programs", "Git", "cmd", "git.exe"),
            ],
        ),
        "node": find_executable(
            "node",
            args.node,
            [
                os.path.join(pf, "nodejs", "node.exe"),
                os.path.join(pf86, "nodejs", "node.exe"),
                os.path.join(local_app, "Programs", "nodejs", "node.exe"),
            ],
        ),
        "agy": find_optional_executable(
            "agy",
            args.agy,
            [
                os.path.join(local_app, "agy", "bin", "agy.exe"),
                os.path.join(user_home, ".local", "bin", "agy.exe"),
            ],
        ),
        "powershell": find_executable(
            "powershell.exe",
            "",
            [
                os.path.join(sys_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"),
            ],
        ),
    }
    if args.publish:
        tools["gh"] = find_executable(
            "gh",
            args.gh,
            [
                os.path.join(pf, "GitHub CLI", "gh.exe"),
                os.path.join(local_app, "Programs", "GitHub CLI", "gh.exe"),
                os.path.join(local_app, "Programs", "gh", "bin", "gh.exe"),
            ],
        )
    return tools


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def gate1_repo_and_version(
    repo_root: pathlib.Path,
    tools: dict[str, str],
    target_version: str,
    *,
    allow_dirty: bool,
    skip_fetch: bool,
    publish: bool,
    resume: bool,
) -> None:
    log("Gate 1: Checking git sync, branch/worktree cleanliness, and version consistency...")
    git = tools["git"]
    if not SEMVER_RE.fullmatch(target_version):
        fail(f"Version must be X.Y.Z, got {target_version!r}")

    if not skip_fetch:
        run_cmd([git, "-C", str(repo_root), "fetch", "--tags", "origin"])
    else:
        log("  Skipping git fetch --tags origin (--skip-fetch).")

    branch = run_cmd([git, "-C", str(repo_root), "rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()
    status_out = run_cmd([git, "-C", str(repo_root), "status", "--porcelain"]).stdout.strip()

    if branch != "main":
        if allow_dirty:
            log(f"  WARN: On branch {branch!r} (expected 'main'); allowed via --allow-dirty.")
        else:
            fail(f"Release must run from 'main' branch, currently on {branch!r}")

    if status_out:
        if allow_dirty:
            log("  WARN: Working tree has uncommitted changes; allowed via --allow-dirty.")
        else:
            fail(f"Working tree is dirty. Commit or stash changes first:\n{status_out}")

    ver_file = (repo_root / "VERSION").read_text("utf-8-sig").strip()
    manifest = json.loads((repo_root / "plugin.json").read_text("utf-8-sig"))
    manifest_ver = str(manifest.get("version") or "").strip()
    if ver_file != target_version or manifest_ver != target_version:
        fail(
            f"Version mismatch: target={target_version!r}, VERSION={ver_file!r}, plugin.json={manifest_ver!r}"
        )

    if publish:
        head_sha = run_cmd([git, "-C", str(repo_root), "rev-parse", "HEAD"]).stdout.strip()
        ancestor_chk = run_cmd(
            [git, "-C", str(repo_root), "merge-base", "--is-ancestor", "origin/main", "HEAD"],
            check=False,
        )
        if ancestor_chk.returncode != 0:
            fail("Local HEAD is behind or diverged from origin/main; sync main before publishing.")

        tag = f"v{target_version}"
        local_tag = run_cmd(
            [git, "-C", str(repo_root), "rev-parse", "-q", "--verify", f"refs/tags/{tag}"],
            check=False,
        )
        remote_tag = run_cmd(
            [git, "-C", str(repo_root), "ls-remote", "--tags", "origin", f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"],
            check=True,
        )
        remote_lines = [ln.strip() for ln in remote_tag.stdout.splitlines() if ln.strip()]
        if resume:
            if local_tag.returncode != 0 or not remote_lines:
                fail(f"--resume requires tag {tag} to already exist locally and on origin.")
            local_commit = run_cmd(
                [git, "-C", str(repo_root), "rev-parse", f"refs/tags/{tag}^{{commit}}"]
            ).stdout.strip()
            peeled_remote = [ln.split()[0] for ln in remote_lines if ln.endswith("^{}")]
            remote_commit = peeled_remote[0] if peeled_remote else remote_lines[0].split()[0]
            if local_commit != head_sha or remote_commit != head_sha:
                fail(
                    f"--resume tag {tag} does not point to HEAD ({head_sha[:12]}): "
                    f"local={local_commit[:12]}, remote={remote_commit[:12]}"
                )
            log(f"  OK (--resume): existing tag {tag} matches HEAD ({head_sha[:12]})")
        else:
            if local_tag.returncode == 0:
                fail(f"Tag {tag} already exists locally (use --resume if retrying Release creation).")
            if remote_lines:
                fail(f"Tag {tag} already exists on origin (use --resume if retrying Release creation).")
    log(f"  OK: version={target_version}, branch={branch}")


def gate2_tests_syntax_audit_email(repo_root: pathlib.Path, tools: dict[str, str]) -> None:
    log("Gate 2: Running replay tests, JS syntax checks, pre_publish_audit, and commit email check...")
    py = tools["python"]
    node = tools["node"]
    git = tools["git"]

    replay_proc = run_cmd([py, "-S", "-B", str(repo_root / "tests" / "replay_fixture.py")], cwd=repo_root)
    last_line = [ln.strip() for ln in replay_proc.stdout.splitlines() if ln.strip()][-1]
    log(f"  replay_fixture: {last_line}")

    web_dir = repo_root / "sidecars" / "pilot" / "web"
    js_files = sorted(p for p in web_dir.glob("*.js") if p.is_file())
    if not js_files:
        fail(f"No .js files found under {web_dir}")
    for js_file in js_files:
        run_cmd([node, "--check", str(js_file)], cwd=repo_root)
    log(f"  node --check: {len(js_files)} JS file(s) OK")

    audit_proc = run_cmd(
        [py, "-S", "-B", str(repo_root / "scripts" / "pre_publish_audit.py"), "--tracked-only"],
        cwd=repo_root,
    )
    audit_lines = [ln.strip() for ln in audit_proc.stdout.splitlines() if ln.strip()]
    log(f"  pre_publish_audit: {audit_lines[-1] if audit_lines else 'PASS'}")

    email_out = run_cmd(
        [git, "-C", str(repo_root), "log", "-1", "--format=%ae\n%ce"]
    ).stdout.splitlines()
    if len(email_out) < 2:
        fail("Unable to read author/committer email from latest git commit.")
    for label, addr in (("author", email_out[0].strip()), ("committer", email_out[1].strip())):
        if not addr.lower().endswith("@users.noreply.github.com"):
            fail(f"Latest commit {label} email is not a GitHub noreply address: {addr}")
    log("  git log -1 noreply email: OK")


def gate3_stage_runtime(repo_root: pathlib.Path, tools: dict[str, str], stage_dir: pathlib.Path) -> None:
    log("Gate 3: Staging clean runtime files via install.ps1 -StageOnly...")
    proc = run_cmd(
        [
            tools["powershell"],
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(repo_root / "install.ps1"),
            "-StageOnly",
            str(stage_dir),
        ],
        cwd=repo_root,
    )
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    log(f"  {lines[-1] if lines else 'Staged OK'}")


def gate4_build_deterministic_zip(stage_dir: pathlib.Path, zip_path: pathlib.Path) -> int:
    log(f"Gate 4: Creating deterministic ZIP archive -> {zip_path.name}...")
    entries: List[Tuple[str, pathlib.Path]] = []
    for dirpath, dirnames, filenames in os.walk(stage_dir):
        dirnames.sort()
        filenames.sort()
        cur = pathlib.Path(dirpath)
        for fn in filenames:
            full = cur / fn
            if full.is_symlink():
                fail(f"Symlink not allowed in staged tree: {full}")
            arcname = full.relative_to(stage_dir).as_posix()
            entries.append((arcname, full))
    entries.sort(key=lambda item: item[0])
    if not entries:
        fail("Staged directory is empty; refusing to create empty archive.")

    zip_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = zip_path.with_name(f".{zip_path.name}.{os.getpid()}.tmp")
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            for arcname, full in entries:
                if "\\" in arcname or arcname.startswith("/") or ".." in arcname.split("/"):
                    fail(f"Unsafe archive entry path: {arcname!r}")
                zi = zipfile.ZipInfo(filename=arcname, date_time=FIXED_ZIP_TIME)
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi.create_system = 3
                zi.external_attr = 0o644 << 16
                zf.writestr(zi, full.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        os.replace(str(tmp_zip), str(zip_path))
    finally:
        if tmp_zip.exists():
            tmp_zip.unlink(missing_ok=True)

    log(f"  ZIP built: {len(entries)} file(s), {zip_path.stat().st_size} bytes")
    return len(entries)


def _check_no_local_paths_in_text(arcname: str, data: bytes) -> None:
    suffix = pathlib.Path(arcname).suffix.lower()
    if suffix in BINARY_SUFFIXES:
        return
    if b"\x00" in data[:4096]:
        return
    text = data.decode("utf-8", errors="replace")
    for m in RE_WIN_HOME.finditer(text):
        if m.group(1).lower() not in PLACEHOLDER_USERNAMES:
            fail(f"Local Windows user path leaked in ZIP entry {arcname!r}")
    for m in RE_UNIX_HOME.finditer(text):
        if m.group(1).lower() not in PLACEHOLDER_USERNAMES:
            fail(f"Local Unix user path leaked in ZIP entry {arcname!r}")


ALLOWED_PLUGIN_MANIFEST_KEYS = frozenset(
    {
        "$schema",
        "name",
        "displayName",
        "version",
        "description",
        "logo",
        "suggestedPrompts",
        "author",
        "homepage",
        "repository",
        "license",
        "keywords",
    }
)
NO_BOM_TEXT_SUFFIXES = frozenset({".json", ".md", ".py", ".js", ".mjs", ".css", ".html", ".svg", ".txt"})


def _strict_validate_plugin_zip_schema(
    zf: zipfile.ZipFile,
    names_set: set[str],
    pkg_manifest: dict,
    mcp_cfg: dict,
    sidecar_cfg: dict,
) -> None:
    for name in sorted(names_set):
        if pathlib.Path(name).suffix.lower() in NO_BOM_TEXT_SUFFIXES:
            if zf.read(name).startswith(b"\xef\xbb\xbf"):
                fail(f"UTF-8 BOM is forbidden in packaged text file: {name!r}")

    unknown_keys = sorted(set(pkg_manifest.keys()) - ALLOWED_PLUGIN_MANIFEST_KEYS)
    if unknown_keys:
        fail(f"Unsupported key(s) in plugin.json: {unknown_keys}")
    for req_k in ("$schema", "name", "displayName", "version", "description", "logo"):
        val = pkg_manifest.get(req_k)
        if not isinstance(val, str) or not val.strip():
            fail(f"plugin.json {req_k!r} must be a non-empty string")
    if pkg_manifest["name"] != "agy-flow-pilot":
        fail(f"Unexpected plugin.json name: {pkg_manifest['name']!r}")
    logo_rel = pkg_manifest["logo"].strip()
    if logo_rel not in names_set:
        fail(f"plugin.json logo {logo_rel!r} missing from ZIP archive")
    prompts = pkg_manifest.get("suggestedPrompts")
    if prompts is not None:
        if not isinstance(prompts, list) or not prompts or not all(isinstance(x, str) and x.strip() for x in prompts):
            fail("plugin.json 'suggestedPrompts' must be a non-empty list of non-empty strings")

    fast_io_srv = (mcp_cfg.get("mcpServers") or {}).get("fast_io")
    if not isinstance(fast_io_srv, dict):
        fail("mcp_config.json missing mcpServers.fast_io object")
    mcp_args = fast_io_srv.get("args")
    if not isinstance(mcp_args, list) or "${PLUGIN_ROOT}/scripts/fast_io_mcp.py" not in mcp_args:
        fail(f"mcp_config.json fast_io.args must reference ${{PLUGIN_ROOT}}/scripts/fast_io_mcp.py, got {mcp_args!r}")

    sc_args = sidecar_cfg.get("args")
    if not isinstance(sc_args, list) or "server.py" not in sc_args or "sidecars/pilot/server.py" not in names_set:
        fail("sidecars/pilot/sidecar.json must invoke server.py and package sidecars/pilot/server.py")

    skill_txt = zf.read("skills/fast-io/SKILL.md").decode("utf-8")
    if not skill_txt.startswith("---\n") and not skill_txt.startswith("---\r\n"):
        fail("skills/fast-io/SKILL.md missing YAML frontmatter header")
    fm_lines = skill_txt.splitlines()
    end_idx = next((idx for idx in range(1, len(fm_lines)) if fm_lines[idx].strip() == "---"), -1)
    if end_idx < 2:
        fail("skills/fast-io/SKILL.md missing closing YAML frontmatter delimiter")
    fm_block = "\n".join(fm_lines[1:end_idx])
    if not re.search(r"(?m)^name:\s*fast-io\s*$", fm_block) or not re.search(r"(?m)^description:\s*\S+", fm_block):
        fail("skills/fast-io/SKILL.md frontmatter must declare 'name: fast-io' and non-empty 'description'")

    rules_txt = zf.read("rules/AGENTS.md").decode("utf-8").strip()
    if not rules_txt:
        fail("rules/AGENTS.md cannot be empty")


def gate5_validate_zip(zip_path: pathlib.Path, tools: dict[str, str], target_version: str) -> None:
    log("Gate 5: Running hard package content assertions and strict plugin schema validation...")
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        names = [zi.filename for zi in infos]
        names_set = set(names)

        if len(names) != len(names_set):
            fail("Duplicate entry names found in ZIP archive.")

        for name in names:
            if "\\" in name or name.startswith("/") or name.endswith("/"):
                fail(f"Invalid ZIP entry format (must be POSIX file path): {name!r}")
            parts = name.split("/")
            if any(p in FORBIDDEN_DIR_COMPONENTS or p.endswith(".WebView2") for p in parts[:-1]):
                fail(f"Forbidden directory leaked into ZIP: {name!r}")
            low = name.lower()
            if low in FORBIDDEN_EXACT_ENTRIES:
                fail(f"Forbidden dev/audit file leaked into ZIP: {name!r}")
            if low.startswith("docs/") and low.endswith(".md"):
                fail(f"Forbidden engineering markdown leaked into ZIP: {name!r}")
            if any(low.endswith(sfx) for sfx in FORBIDDEN_SUFFIXES):
                fail(f"Forbidden source/cache suffix leaked into ZIP: {name!r}")
            _check_no_local_paths_in_text(name, zf.read(name))

        missing = sorted(REQUIRED_ZIP_ENTRIES - names_set)
        if missing:
            fail(f"Missing required root/runtime entries in ZIP: {missing}")

        pkg_version = zf.read("VERSION").decode("utf-8-sig").strip()
        pkg_manifest = json.loads(zf.read("plugin.json").decode("utf-8-sig"))
        if pkg_version != target_version or str(pkg_manifest.get("version") or "").strip() != target_version:
            fail(
                f"ZIP version mismatch: target={target_version!r}, VERSION={pkg_version!r}, "
                f"plugin.json={pkg_manifest.get('version')!r}"
            )

        mcp_cfg = json.loads(zf.read("mcp_config.json").decode("utf-8-sig"))
        mcp_cmd = str((mcp_cfg.get("mcpServers") or {}).get("fast_io", {}).get("command") or "")
        if mcp_cmd != "python":
            fail(f"ZIP mcp_config.json command must be placeholder 'python', got {mcp_cmd!r}")

        sidecar_cfg = json.loads(zf.read("sidecars/pilot/sidecar.json").decode("utf-8-sig"))
        sidecar_cmd = str(sidecar_cfg.get("command") or "")
        if sidecar_cmd != "python":
            fail(f"ZIP sidecars/pilot/sidecar.json command must be placeholder 'python', got {sidecar_cmd!r}")

        _strict_validate_plugin_zip_schema(zf, names_set, pkg_manifest, mcp_cfg, sidecar_cfg)

    if tools.get("agy"):
        val_proc = run_cmd([tools["agy"], "plugin", "validate", "--strict", "--json", str(zip_path)])
        try:
            report = json.loads(val_proc.stdout)
        except json.JSONDecodeError as exc:
            fail(f"agy plugin validate did not return valid JSON: {exc}\n{val_proc.stdout}")
        findings = report.get("findings")
        if findings != []:
            fail(f"agy plugin validate --strict reported findings: {json.dumps(findings, ensure_ascii=False)}")
        if report.get("name") != "agy-flow-pilot":
            fail(f"Unexpected plugin name in validate report: {report.get('name')!r}")
        log(f"  OK: {len(names)} ZIP entries verified; agy plugin validate --strict findings=[]")
    else:
        log(f"  OK: {len(names)} ZIP entries verified; agy CLI not installed, passed built-in strict schema checks")


def gate6_write_checksums(zip_path: pathlib.Path, out_dir: pathlib.Path) -> Tuple[str, pathlib.Path]:
    log("Gate 6: Writing SHA256SUMS.txt...")
    zip_sha = sha256_file(zip_path)
    sums_path = out_dir / "SHA256SUMS.txt"
    tmp_sums = out_dir / f".SHA256SUMS.{os.getpid()}.tmp"
    tmp_sums.write_text(f"{zip_sha}  {zip_path.name}\n", encoding="utf-8", newline="\n")
    os.replace(str(tmp_sums), str(sums_path))
    log(f"  SHA-256: {zip_sha}  {zip_path.name}")
    return zip_sha, sums_path


def publish_release(
    repo_root: pathlib.Path,
    tools: dict[str, str],
    target_version: str,
    zip_path: pathlib.Path,
    sums_path: pathlib.Path,
    zip_sha: str,
    notes: str,
    notes_file: str,
    *,
    gh_repo: str,
    resume: bool,
) -> None:
    git = tools["git"]
    gh = tools["gh"]
    tag = f"v{target_version}"
    sums_sha = sha256_file(sums_path)

    if not resume:
        log(f"Publish: Creating annotated tag {tag} and pushing main + {tag} to origin...")
        run_cmd([git, "-C", str(repo_root), "tag", "-a", tag, "-m", f"Release {tag}"])
        run_cmd([git, "-C", str(repo_root), "push", "origin", "main", tag])
    else:
        log(f"Publish (--resume): Reusing already-pushed tag {tag}; skipping tag/push...")

    gh_cmd = [
        gh,
        "release",
        "create",
        tag,
        str(zip_path),
        str(sums_path),
        "-R",
        gh_repo,
        "--verify-tag",
        "--title",
        f"Flow Pilot {tag}",
    ]
    if notes_file:
        gh_cmd.extend(["--notes-file", notes_file])
    elif notes:
        gh_cmd.extend(["--notes", notes])
    else:
        gh_cmd.append("--generate-notes")
    log(f"Publish: Creating GitHub Release {tag} in {gh_repo} with 2 assets...")
    run_cmd(gh_cmd, cwd=repo_root)

    log(f"Publish: Verifying uploaded GitHub Release assets for {tag} in {gh_repo}...")
    view_proc = run_cmd([gh, "release", "view", tag, "-R", gh_repo, "--json", "assets"], cwd=repo_root)
    view_data = json.loads(view_proc.stdout)
    assets = view_data.get("assets") or []
    if len(assets) != 2:
        fail(f"Expected 2 uploaded release assets, got {len(assets)}: {assets}")

    expected_hashes = {
        zip_path.name: zip_sha,
        sums_path.name: sums_sha,
    }
    seen_names = {str(a.get("name") or "") for a in assets}
    if seen_names != set(expected_hashes.keys()):
        fail(f"Uploaded asset names {sorted(seen_names)} != expected {sorted(expected_hashes.keys())}")

    need_download_check = False
    for asset in assets:
        name = str(asset.get("name") or "")
        size = int(asset.get("size") or 0)
        if size <= 0:
            fail(f"Uploaded asset {name!r} has non-positive size {size}")
        digest = str(asset.get("digest") or "").strip().lower()
        if digest.startswith("sha256:"):
            remote_hex = digest.split(":", 1)[1].strip()
            if remote_hex != expected_hashes[name]:
                fail(f"Remote SHA-256 mismatch for {name}: remote={remote_hex}, local={expected_hashes[name]}")
        else:
            need_download_check = True

    if need_download_check:
        with tempfile.TemporaryDirectory(prefix="agy_fp_verify_") as dl_td:
            run_cmd([gh, "release", "download", tag, "-R", gh_repo, "--dir", dl_td], cwd=repo_root)
            for name, exp_hex in expected_hashes.items():
                dl_file = pathlib.Path(dl_td) / name
                if not dl_file.is_file():
                    fail(f"Downloaded release asset missing: {name}")
                got_hex = sha256_file(dl_file)
                if got_hex != exp_hex:
                    fail(f"Downloaded SHA-256 mismatch for {name}: remote={got_hex}, local={exp_hex}")

    log(f"Publish OK: {tag} in {gh_repo} verified with 2 matching assets.")


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build, strictly validate, and optionally publish deterministic agy-flow-pilot release packages."
    )
    parser.add_argument("--version", default="", help="Target semver X.Y.Z (default: read from VERSION).")
    parser.add_argument("--output-dir", default="dist", help="Output directory for .zip and SHA256SUMS.txt (default: dist).")
    parser.add_argument("--repo", default=DEFAULT_GH_REPO, help=f"GitHub owner/repo for gh CLI (default: {DEFAULT_GH_REPO}).")
    parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help="Allow dirty working tree / non-main branch during dry-run build (disallowed with --publish).",
    )
    parser.add_argument(
        "--skip-fetch",
        action="store_true",
        help="Skip 'git fetch --tags origin' for offline dry-run builds.",
    )
    parser.add_argument(
        "--publish",
        action="store_true",
        help="Tag v<ver>, push main and tag, create GitHub Release with 2 assets, and verify hashes.",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="With --publish, resume Release creation & asset verification when tag v<ver> is already pushed at HEAD.",
    )
    parser.add_argument("--notes", default="", help="Optional inline release notes for --publish.")
    parser.add_argument("--notes-file", default="", help="Optional release notes file for --publish.")
    parser.add_argument("--git", default="", help="Optional explicit git executable path.")
    parser.add_argument("--node", default="", help="Optional explicit node executable path.")
    parser.add_argument("--agy", default="", help="Optional explicit agy executable path.")
    parser.add_argument("--gh", default="", help="Optional explicit gh executable path.")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    if args.publish and args.allow_dirty:
        fail("--allow-dirty cannot be combined with --publish.")
    if args.publish and args.skip_fetch:
        fail("--skip-fetch cannot be combined with --publish.")
    if args.resume and not args.publish:
        fail("--resume requires --publish.")

    repo_root = pathlib.Path(__file__).resolve().parent.parent
    target_version = args.version.strip() if args.version else (repo_root / "VERSION").read_text("utf-8-sig").strip()
    out_dir = pathlib.Path(args.output_dir)
    if not out_dir.is_absolute():
        out_dir = (repo_root / out_dir).resolve()

    tools = resolve_tools(args)
    gate1_repo_and_version(
        repo_root,
        tools,
        target_version,
        allow_dirty=args.allow_dirty,
        skip_fetch=args.skip_fetch,
        publish=args.publish,
        resume=args.resume,
    )
    gate2_tests_syntax_audit_email(repo_root, tools)

    zip_path = out_dir / f"agy-flow-pilot-v{target_version}.zip"
    with tempfile.TemporaryDirectory(prefix="agy_fp_stage_") as td:
        stage_dir = pathlib.Path(td)
        gate3_stage_runtime(repo_root, tools, stage_dir)
        gate4_build_deterministic_zip(stage_dir, zip_path)

    gate5_validate_zip(zip_path, tools, target_version)
    zip_sha, sums_path = gate6_write_checksums(zip_path, out_dir)

    if args.publish:
        publish_release(
            repo_root,
            tools,
            target_version,
            zip_path,
            sums_path,
            zip_sha,
            args.notes,
            args.notes_file,
            gh_repo=args.repo,
            resume=args.resume,
        )
    else:
        log(f"DRY-RUN COMPLETE: {zip_path} ({zip_sha})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
