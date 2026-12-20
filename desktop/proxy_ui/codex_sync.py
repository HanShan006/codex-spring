#!/usr/bin/env python3
"""Transactional Codex config synchronization."""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any, Dict, Optional, Tuple

try:
    import tomllib  # Python 3.11+
except Exception:  # pragma: no cover - fallback for older interpreters
    tomllib = None


DEFAULT_CODEX_DIR = os.path.join(os.path.expanduser("~"), ".codex")


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def _assign_line(key: str, value: Any, comment: str = "") -> str:
    return "%s = %s%s" % (key, _toml_value(value), (" " + comment) if comment else "")


def _set_assignment(block: str, key: str, value: Any) -> str:
    pattern = re.compile(r'(?m)^(\s*%s\s*=\s*)(.*?)(\s*(?:#.*)?)$' % re.escape(key))
    replacement = lambda m: m.group(1) + _toml_value(value) + m.group(3)
    if pattern.search(block):
        return pattern.sub(replacement, block, count=1)
    return block.rstrip() + "\n" + _assign_line(key, value) + "\n"


def replace_top_assignments(text: str, values: Dict[str, Any]) -> str:
    """Set top-level keys only (before the first [table] header).

    A missing top-level key must be appended to the top-level block, not to
    the end of the file: after Restore Codex strips `model` / `model_provider`
    from the top, appending at EOF lands inside the last [section] (e.g.
    [memories] got `model = "agnes-3.0-flash"` as a sub-key), so Codex saw no
    top-level model and kept showing the ChatGPT model after apply.
    """
    header = re.search(r'(?m)^\s*\[', text)
    head = text[:header.start()] if header else text
    tail = text[header.start():] if header else ""
    for key, value in values.items():
        head = _set_assignment(head, key, value)
    head = head.rstrip() + "\n"
    if tail:
        head += "\n" + tail
    return head


def provider_header(provider_name: str) -> str:
    name = provider_name or "agnes"
    if re.fullmatch(r"[A-Za-z0-9_-]+", name):
        return "[model_providers.%s]" % name
    escaped = name.replace('"', '\\"')
    return '[model_providers."%s"]' % escaped


def find_provider_block(text: str, provider_name: str):
    wanted = provider_name or "agnes"
    pattern = re.compile(
        r'(?ms)^\[model_providers\.(?:"([^"]+)"|([A-Za-z0-9_.-]+))\]\s*$\n?(.*?)(?=^\[|\Z)'
    )
    for match in pattern.finditer(text):
        name = match.group(1) or match.group(2)
        if name == wanted:
            return match
    return None


def upsert_provider_section(text: str, provider_name: str, fields: Dict[str, Any]) -> str:
    header = provider_header(provider_name)
    match = find_provider_block(text, provider_name)
    if match is None:
        block = ""
        for key, value in fields.items():
            block += _assign_line(key, value) + "\n"
        addition = "\n" + header + "\n" + block
        if text and not text.endswith("\n"):
            text += "\n"
        return text + addition

    block = match.group(3) or ""
    for key, value in fields.items():
        block = _set_assignment(block, key, value)
    replacement = header + "\n" + block.rstrip() + "\n\n"
    return text[:match.start()] + replacement + text[match.end():]


def build_config_text(original: str, profile: Dict[str, Any], port: int,
                      models_path: Optional[str] = None) -> str:
    # No provider section may retain a real key after migration.  The console
    # is the only holder of upstream credentials.
    text = re.sub(
        r'(?m)^(\s*experimental_bearer_token\s*=\s*)"[^"]*"',
        lambda m: m.group(1) + '"PROXY_MANAGED"',
        original,
    )
    top_values: Dict[str, Any] = {
        "model": profile.get("model_codex") or profile.get("model_upstream"),
        "model_provider": profile.get("provider_name") or "agnes",
    }
    if models_path:
        # Re-point Codex at the model catalog every time we apply: Restore
        # Codex removes model_catalog_json, and without it a later apply leaves
        # Codex on the built-in official catalog (no agnes models listed).
        top_values["model_catalog_json"] = os.path.abspath(models_path)
    text = replace_top_assignments(text, top_values)
    provider_fields = {
        "name": profile.get("display_name") or profile.get("name") or "Codex Spring",
        "base_url": "http://127.0.0.1:%d/v1" % int(port),
        "wire_api": profile.get("wire_api") or "responses",
        "experimental_bearer_token": "PROXY_MANAGED",
        "requires_openai_auth": True,
        "request_max_retries": 4,
        "stream_max_retries": 5,
        "stream_idle_timeout_ms": 300000,
    }
    return upsert_provider_section(text, profile.get("provider_name") or "agnes", provider_fields)


def validate_config_text(text: str) -> bool:
    if tomllib is not None:
        parsed = tomllib.loads(text)
        return isinstance(parsed, dict)
    return bool(re.search(r'(?m)^\s*model\s*=', text)) and bool(re.search(r'(?m)^\s*model_provider\s*=', text))


# 还原 Codex 时要清掉的认证配置项。这些是「通过 API 登录」/ 同步代理时留下的痕迹：
# - forced_login_method / preferred_auth_method：强制/偏好 API 登录方式，会让
#   Codex 永远按 API 模式重建登录态，登出后又被拉回来；
# - experimental_bearer_token / env_key：provider 段里的明文 key 或 key 引用。
RESTORE_TOP_AUTH_KEYS = ("forced_login_method", "preferred_auth_method")
RESTORE_PROVIDER_TOKEN_KEYS = ("experimental_bearer_token", "env_key")
# 同步代理时写进 config.toml 的路由覆盖项。还原 Codex 时若是代理托管的配置
# （存在指向本地中转的 [model_providers.*] 段），这些也要一并去掉，否则重新
# 登录后 Codex 仍显示 agnes 模型、请求仍发往未启动的本地中转，而不是官方模型。
RESTORE_MANAGED_TOP_KEYS = ("model", "model_provider", "model_catalog_json")
LOCAL_BASE_URL_RE = re.compile(
    r'^https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?(?:/|$)')

# Codex CLI 0.177+ keeps ChatGPT OAuth credentials in the OS keyring (on macOS
# the Keychain), NOT in auth.json.  Deleting the file alone is not enough, and
# writing "{}" is actually harmful: an empty JSON object is parsed as the
# default ChatGPT auth mode, so `codex login status` keeps reporting
# "Logged in using ChatGPT".  The only reliable logout is `codex logout`.
CODEX_BIN_CANDIDATES = (
    "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
)


def find_codex_bin() -> str:
    """Locate the codex CLI executable, preferring an explicit CODEX_BIN."""
    env_bin = os.environ.get("CODEX_BIN") or ""
    if env_bin and os.path.isfile(env_bin) and os.access(env_bin, os.X_OK):
        return env_bin
    found = shutil.which("codex")
    if found:
        return found
    candidates = list(CODEX_BIN_CANDIDATES)
    candidates.append(os.path.join(
        os.path.expanduser("~"), "Applications/ChatGPT.app/Contents/Resources/"
        "codex-cli/CodexCLI.app/Contents/MacOS/codex"))
    for candidate in candidates:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return ""


def strip_auth_settings(text: str) -> Tuple[str, Dict[str, int]]:
    """Remove login-method overrides and provider API key lines from config.toml."""
    removed = {"top_keys": 0, "provider_tokens": 0}
    out = []
    for line in text.splitlines(keepends=True):
        match = re.match(r'^\s*([A-Za-z0-9_-]+)\s*=', line)
        key = match.group(1) if match else None
        if key in RESTORE_TOP_AUTH_KEYS:
            removed["top_keys"] += 1
            continue
        if key in RESTORE_PROVIDER_TOKEN_KEYS:
            removed["provider_tokens"] += 1
            continue
        out.append(line)
    cleaned = "".join(out)
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned)
    return cleaned, removed


def _is_local_base_url(block: str) -> bool:
    match = re.search(r'(?m)^\s*base_url\s*=\s*"([^"]+)"', block)
    if not match:
        return False
    return bool(LOCAL_BASE_URL_RE.match(match.group(1).strip()))


def strip_managed_settings(text: str) -> Tuple[str, Dict[str, Any]]:
    """Remove proxy-managed routing so a re-login uses the official OpenAI provider.

    Only acts when config.toml actually points at a local proxy
    ([model_providers.*] with a 127.0.0.1 / localhost base_url), so a pure
    official config keeps its own model/provider choices:
      - drop every [model_providers.*] section whose base_url is loopback;
      - drop top-level model / model_provider / model_catalog_json, which the
        console overwrote during sync (leaving them would keep Codex on the
        agnes model and route requests to a stopped local proxy).
    """
    removed: Dict[str, Any] = {"local_providers": 0, "model_keys": 0}
    pattern = re.compile(
        r'(?ms)^\[model_providers\.(?:"[^"]+"|[A-Za-z0-9_.-]+)\]\s*$\n?.*?(?=^\[|\Z)'
    )
    pieces = []
    pos = 0
    for match in pattern.finditer(text):
        block = match.group(0)
        if _is_local_base_url(block):
            pieces.append(text[pos:match.start()])
            pos = match.end()
            removed["local_providers"] += 1
    if removed["local_providers"] == 0:
        return text, removed
    pieces.append(text[pos:])
    text = "".join(pieces)

    header = re.search(r'(?m)^\[', text)
    head = text[:header.start()] if header else text
    tail = text[header.start():] if header else ""
    kept = []
    for line in head.splitlines(keepends=True):
        key_match = re.match(r'^\s*([A-Za-z0-9_-]+)\s*=', line)
        if key_match and key_match.group(1) in RESTORE_MANAGED_TOP_KEYS:
            removed["model_keys"] += 1
            continue
        kept.append(line)
    text = "".join(kept) + tail
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text, removed


def ensure_openai_auth_required(text: str) -> Tuple[str, bool]:
    """Make the active provider require OpenAI auth again.

    After dropping experimental_bearer_token/env_key, a custom provider such as
    [model_providers.agnes] with no requires_openai_auth key reports
    requiresOpenaiAuth=false to app-server, so Codex Desktop skips the login
    screen and opens straight into the app ("looks logged in").  Setting
    requires_openai_auth = true on that provider restores the normal
    "not logged in -> show login flow" behavior without adding any credential.
    """
    top = re.split(r'(?m)^\s*\[', text, maxsplit=1)[0]
    match = re.search(r'(?m)^\s*model_provider\s*=\s*"([^"]+)"', top)
    if not match:
        return text, False
    provider = match.group(1)
    block_match = find_provider_block(text, provider)
    if block_match is None:
        return text, False
    header = provider_header(provider)
    block = block_match.group(3) or ""
    block = _set_assignment(block, "requires_openai_auth", True)
    replacement = header + "\n" + block.rstrip() + "\n\n"
    updated = text[:block_match.start()] + replacement + text[block_match.end():]
    return updated, True


def _profile_provider_style(profile: Dict[str, Any]) -> str:
    preset = str(profile.get("vendor_preset") or "").strip().lower()
    url = str(profile.get("provider_url") or "").lower()
    if preset.startswith("deepseek") or "deepseek.com" in url:
        return "deepseek"
    return "agnes"


def _profile_input_modalities(profile: Dict[str, Any], style: str):
    explicit = profile.get("input_modalities")
    if isinstance(explicit, list) and explicit:
        return [str(x) for x in explicit]
    if style == "deepseek":
        model = str(profile.get("model_codex") or profile.get("model_upstream") or "").lower()
        # DeepSeek 文档：deepseek-flash 支持图片输入，deepseek-v4-pro 纯文本
        return ["text", "image"] if "flash" in model else ["text"]
    return ["text", "image"]


def _reasoning_levels(profile: Dict[str, Any], style: str = "agnes"):
    default_levels = ["low", "high", "max"] if style == "deepseek" else ["low", "medium", "high", "xhigh"]
    levels = profile.get("reasoning_levels") or default_levels
    descriptions = {
        "low": "Fast responses",
        "medium": "Balanced speed and reasoning",
        "high": "Deeper reasoning",
        "xhigh": "Deepest reasoning",
        "max": "Maximum reasoning depth",
    }
    return [{"effort": str(level), "description": descriptions.get(str(level), "Configured by Codex Spring")}
            for level in levels]


def update_models_document(document: Dict[str, Any], profile: Dict[str, Any]) -> Dict[str, Any]:
    document = copy.deepcopy(document)
    models = document.get("models")
    if not isinstance(models, list):
        models = []
    style = _profile_provider_style(profile)
    slug = profile.get("model_codex") or profile.get("model_upstream")
    index = next((i for i, m in enumerate(models) if isinstance(m, dict) and m.get("slug") == slug), -1)
    template = next((m for m in models if isinstance(m, dict)), None)
    if index >= 0:
        entry = models[index]
    elif template is not None:
        # 新条目必须继承一份「合法条目」的完整 schema 模板：Codex 解析
        # models.json 时要求 priority / experimental_supported_tools /
        # base_instructions 等字段齐全，缺任何一个都会让整个目录解析失败、
        # Codex 直接无法启动。
        entry = copy.deepcopy(template)
        priorities = [m.get("priority") for m in models
                      if isinstance(m, dict) and isinstance(m.get("priority"), int)]
        entry["priority"] = (max(priorities) if priorities else 0) + 1
    else:
        entry = {}
    context = int(profile.get("context_window") or (1048576 if style == "deepseek" else 512000))
    modalities = _profile_input_modalities(profile, style)
    compact_cap = 920000 if style == "deepseek" else 460000
    entry.update({
        "slug": slug,
        "display_name": profile.get("display_name") or profile.get("name") or slug,
        "description": "%s - configured by Codex Spring Console." % (profile.get("display_name") or slug),
        "visibility": "list",
        "supported_in_api": True,
        "context_window": context,
        "max_output_tokens": int(profile.get("max_output_tokens") or 65536),
        "default_reasoning_level": "high" if style == "deepseek" else "medium",
        "supported_reasoning_levels": _reasoning_levels(profile, style),
        "supports_parallel_tool_calls": True,
        "input_modalities": modalities,
        "output_modalities": ["text"],
        "auto_compact_token_limit": int(
            profile.get("auto_compact_token_limit") or min(compact_cap, context * 9 // 10)),
        "effective_context_window_percent": int(
            profile.get("effective_context_window_percent") or (95 if style == "deepseek" else 90)),
    })
    if style == "deepseek":
        # Codex 侧能力声明（对齐 DeepSeek 官方 Codex 接入配置）；
        # 用显式赋值而不是 setdefault：继承来的模板可能带着 Agnes 的
        # shell_type=unified_exec / supports_reasoning_summaries=false 等值。
        entry["prefer_websockets"] = False
        entry["apply_patch_tool_type"] = "freeform"
        entry["shell_type"] = "shell_command"
        entry["web_search_tool_type"] = "text"
        entry["supports_reasoning_summaries"] = True
        entry["reasoning_summary_format"] = "experimental"
        entry["default_reasoning_summary"] = "none"
        entry["truncation_policy"] = {"mode": "tokens", "limit": 10000}
        entry["support_verbosity"] = True
        entry["default_verbosity"] = "low"
        entry["minimal_client_version"] = "0.164.0"
        entry["multi_agent_version"] = "v2"
        entry["supports_search_tool"] = bool(profile.get("supports_search_tool", slug == "deepseek-flash"))
        entry["supports_image_detail_original"] = "image" in modalities
    # 兜底：旧版本生成过缺少必填字段的条目，修的时候一并补齐，
    # 否则 models.json 整体无法解析，Codex 会启动失败。
    if not isinstance(entry.get("priority"), int):
        priorities = [m.get("priority") for m in models
                      if isinstance(m, dict) and isinstance(m.get("priority"), int)]
        entry["priority"] = (max(priorities) if priorities else 0) + 1
    entry.setdefault("experimental_supported_tools", [])
    if not entry.get("base_instructions") and template is not None and template is not entry:
        if template.get("base_instructions"):
            entry["base_instructions"] = template["base_instructions"]
    if index >= 0:
        models[index] = entry
    else:
        models.append(entry)
    document["models"] = models
    return document


def _atomic_write(path: str, content: str, mode: int = 0o600) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".codex-sync-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass


def backup_file(path: str, backup_dir: str) -> str:
    os.makedirs(backup_dir, exist_ok=True)
    if not os.path.exists(path):
        return ""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    name = os.path.basename(path) + ".bak-" + stamp
    dest = os.path.join(backup_dir, name)
    with open(path, "r", encoding="utf-8") as src:
        content = src.read()
    _atomic_write(dest, content, 0o600)
    return dest


class CodexSync:
    def __init__(self, event_bus, backup_dir: Optional[str] = None):
        self.event_bus = event_bus
        self.backup_dir = backup_dir or os.path.join(
            os.path.expanduser("~"), ".codex", "agnes-proxy", "proxy_ui", "backups")

    @staticmethod
    def _paths(config_path: Optional[str], models_path: Optional[str]) -> Tuple[str, str]:
        config_path = config_path or os.path.join(DEFAULT_CODEX_DIR, "config.toml")
        if models_path:
            return config_path, models_path
        models_path = os.path.join(DEFAULT_CODEX_DIR, "models.json")
        try:
            with open(config_path, "r", encoding="utf-8") as fh:
                m = re.search(r'(?m)^\s*model_catalog_json\s*=\s*"([^"]+)"', fh.read())
            if m:
                candidate = os.path.expanduser(m.group(1))
                if os.path.exists(candidate):
                    models_path = candidate
        except Exception:
            pass
        return config_path, models_path

    def apply_profile(self, profile: Dict[str, Any], port: int, controller, store,
                      config_path: Optional[str] = None,
                      models_path: Optional[str] = None) -> Dict[str, Any]:
        config_path, models_path = self._paths(config_path, models_path)
        old_id = store.get_active_id()
        try:
            with open(config_path, "r", encoding="utf-8") as fh:
                old_config = fh.read()
            with open(models_path, "r", encoding="utf-8") as fh:
                old_models = fh.read()
        except Exception as exc:
            return {"ok": False, "error": "cannot read Codex config: %s" % exc}

        backup_file(config_path, self.backup_dir)
        backup_file(models_path, self.backup_dir)

        try:
            new_config = build_config_text(old_config, profile, port, models_path)
            if not validate_config_text(new_config):
                raise ValueError("generated config.toml failed validation")
            old_models_doc = json.loads(old_models)
            new_models_doc = update_models_document(old_models_doc, profile)
            new_models = json.dumps(new_models_doc, ensure_ascii=False, indent=2) + "\n"
            json.loads(new_models)

            _atomic_write(config_path, new_config)
            _atomic_write(models_path, new_models, mode=0o644)
            store.activate_profile(profile["id"])

            result = controller.restart(profile["id"])
            if not result.get("started"):
                raise RuntimeError(result.get("error") or "proxy restart failed")

            self.event_bus.emit({
                "type": "config.applied",
                "level": "info",
                "status": "success",
                "message": "Codex config applied",
                "data": {
                    "profile_id": profile["id"],
                    "provider": profile.get("provider_name"),
                    "model": profile.get("model_codex"),
                    "port": port,
                },
            })
            return {"ok": True, "data": {"profile_id": profile["id"], "state": result.get("state")}}
        except Exception as exc:
            rollback_errors = []
            try:
                _atomic_write(config_path, old_config)
                _atomic_write(models_path, old_models, mode=0o644)
            except Exception as rb_exc:
                rollback_errors.append(str(rb_exc))
            try:
                store.activate_profile(old_id)
                controller.restart(old_id)
            except Exception as rb_exc:
                rollback_errors.append(str(rb_exc))
            self.event_bus.emit({
                "type": "config.rolled_back",
                "level": "error",
                "status": "upstream_error",
                "message": "Codex config apply failed; rolled back",
                "data": {"profile_id": profile.get("id"), "error": str(exc),
                         "rollback_errors": rollback_errors},
            })
            return {"ok": False, "error": str(exc), "rollback_errors": rollback_errors}

    @staticmethod
    def _run_codex_logout(codex_home: str, codex_bin: Optional[str]) -> Dict[str, Any]:
        """Run `codex logout` to purge OAuth credentials stored in the OS keyring.

        codex_bin semantics:
          - None: auto-detect, but only when operating on the real ~/.codex
            (tests and custom homes must never wipe the user's real keychain).
          - "": explicitly skip (useful in tests).
          - any path: execute that binary.
        """
        if codex_bin == "":
            return {"ok": False, "skipped": True, "reason": "disabled"}
        binary = codex_bin or ""
        if not binary:
            if os.path.realpath(codex_home) != os.path.realpath(DEFAULT_CODEX_DIR):
                return {"ok": False, "skipped": True, "reason": "non-default codex home"}
            binary = find_codex_bin()
        if not binary or not os.path.isfile(binary):
            return {"ok": False, "skipped": True, "reason": "codex cli not found"}
        env = dict(os.environ)
        env["CODEX_HOME"] = codex_home
        try:
            proc = subprocess.run([binary, "logout"], env=env, capture_output=True,
                                  text=True, timeout=20)
        except Exception as exc:
            return {"ok": False, "skipped": False, "reason": str(exc), "bin": binary}
        output = ((proc.stdout or "").strip() or (proc.stderr or "").strip())
        return {
            "ok": proc.returncode == 0,
            "skipped": False,
            "returncode": proc.returncode,
            "message": output[:200],
            "bin": binary,
        }

    def restore_codex(self, config_path: Optional[str] = None,
                      models_path: Optional[str] = None,
                      auth_path: Optional[str] = None,
                      codex_bin: Optional[str] = None) -> Dict[str, Any]:
        """Clear login state, API-key settings and proxy routing so Codex returns
        to its clean, logged-out official state.

        - config.toml: drop forced_login_method / preferred_auth_method and every
          experimental_bearer_token / env_key assignment; if the config points at
          a local proxy provider, also drop those [model_providers.*] sections and
          the top-level model / model_provider / model_catalog_json overrides so
          the next login uses the official ChatGPT models instead of agnes.
          Then set requires_openai_auth = true on the active provider (if one
          remains) so Codex asks for login again instead of skipping the screen.
        - run `codex logout`: purge ChatGPT OAuth credentials from the OS keyring
          (Codex CLI 0.177+ stores them there, not in auth.json).
        - auth.json: delete the file.  Writing "{}" is NOT logged-out: Codex
          parses an empty object as the default ChatGPT auth mode and keeps
          reporting "Logged in using ChatGPT".
        Both files are backed up first; on failure the originals are restored.
        """
        config_path, _ = self._paths(config_path, models_path)
        codex_home = os.path.dirname(os.path.abspath(config_path))
        auth_path = auth_path or os.path.join(codex_home, "auth.json")

        config_existed = os.path.exists(config_path)
        auth_existed = os.path.exists(auth_path)
        old_config = ""
        old_auth = ""
        try:
            if config_existed:
                with open(config_path, "r", encoding="utf-8") as fh:
                    old_config = fh.read()
            if auth_existed:
                with open(auth_path, "r", encoding="utf-8") as fh:
                    old_auth = fh.read()
        except Exception as exc:
            return {"ok": False, "error": "cannot read Codex config: %s" % exc}

        backups: Dict[str, str] = {}
        if config_existed:
            backups["config"] = backup_file(config_path, self.backup_dir)
        if auth_existed:
            backups["auth"] = backup_file(auth_path, self.backup_dir)

        try:
            new_config, removed = strip_auth_settings(old_config)
            new_config, managed = strip_managed_settings(new_config)
            removed.update(managed)
            new_config, auth_required = ensure_openai_auth_required(new_config)
            removed["requires_openai_auth_set"] = 1 if auth_required else 0
            if new_config.strip() and not validate_config_text(new_config):
                raise ValueError("generated config.toml failed validation")
            _atomic_write(config_path, new_config)
        except Exception as exc:
            try:
                if config_existed:
                    _atomic_write(config_path, old_config)
                if auth_existed:
                    _atomic_write(auth_path, old_auth, mode=0o600)
            except Exception:
                pass
            return {"ok": False, "error": str(exc)}

        logout = self._run_codex_logout(codex_home, codex_bin)
        try:
            # `codex logout` normally removes auth.json itself; ensure it is gone
            # even when the CLI is missing or the logout call failed.
            if os.path.exists(auth_path):
                os.remove(auth_path)
        except Exception as exc:
            try:
                if config_existed:
                    _atomic_write(config_path, old_config)
                if auth_existed:
                    _atomic_write(auth_path, old_auth, mode=0o600)
            except Exception:
                pass
            return {"ok": False, "error": "cannot remove auth.json: %s" % exc}

        data = {
            "config_path": config_path,
            "auth_path": auth_path,
            "removed": removed,
            "requires_openai_auth": auth_required,
            "auth_reset": True,
            "auth_removed": not os.path.exists(auth_path),
            "logout": logout,
            "backups": backups,
        }
        self.event_bus.emit({
            "type": "config.restored",
            "level": "info",
            "status": "success",
            "message": "Codex login state and API key settings cleared",
            "data": data,
        })
        return {"ok": True, "data": data}

    @staticmethod
    def config_snippet(profile: Dict[str, Any], port: int) -> str:
        text = '# ~/.codex/config.toml\nmodel = "%s"\nmodel_provider = "%s"\n\n' % (
            profile.get("model_codex") or profile.get("model_upstream"),
            profile.get("provider_name") or "agnes",
        )
        text += provider_header(profile.get("provider_name") or "agnes") + "\n"
        fields = {
            "name": profile.get("display_name") or profile.get("name") or "Codex Spring",
            "base_url": "http://127.0.0.1:%d/v1" % int(port),
            "wire_api": profile.get("wire_api") or "responses",
            "experimental_bearer_token": "PROXY_MANAGED",
            "request_max_retries": 4,
            "stream_max_retries": 5,
            "stream_idle_timeout_ms": 300000,
        }
        for key, value in fields.items():
            text += _assign_line(key, value) + "\n"
        return text
