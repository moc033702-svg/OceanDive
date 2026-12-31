"""Deterministic safety gate for GUI and shell actions.

Every rule here is a static pattern, so a decision costs microseconds and cannot be talked out of by a
prompt. The gate only ever *adds* friction: `safe` never blocks, `notice` just annotates, `confirm` asks the
user, `block` refuses outright.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..types import ActionCommand
from .bash_tool import check_bash_safety

SAFE = "safe"
NOTICE = "notice"
CONFIRM = "confirm"
BLOCK = "block"

# "high_risk" (default) only asks before actions that cannot be undone; "strict" also asks before
# merely closing something, which is what made the gate feel like nagging.
POLICY_HIGH_RISK = "high_risk"
POLICY_STRICT = "strict"


def _is_strict(policy: str | None) -> bool:
    return str(policy or "").strip().lower() == POLICY_STRICT


@dataclass(frozen=True)
class RiskAssessment:
    level: str
    category: str
    reason: str

    @property
    def needs_confirmation(self) -> bool:
        return self.level == CONFIRM

    @property
    def blocked(self) -> bool:
        return self.level == BLOCK

    def to_dict(self) -> dict[str, str]:
        return {"level": self.level, "category": self.category, "reason": self.reason}


@dataclass(frozen=True)
class ElementInfo:
    name: str = ""
    control_type: str = ""
    class_name: str = ""
    is_password: bool = False
    leaf_name: str = ""  # the deepest element's own name; ancestors are only context
    # Too large to be a control, with the click point on dead space inside it. A WinUI popup
    # root is named after arbitrary content, so its name must not be read as a close button.
    is_container: bool = False


_BENIGN_VERBS = frozenset({
    "say", "reply", "answer", "popup", "speak", "caption", "label", "pen", "marker", "stroke",
    "polyline", "path", "draw_path", "circle", "ellipse", "clear", "move", "scroll", "wait",
    "noop", "done", "escalate", "plan", "mouse_up",
})
_POINTER_VERBS = frozenset({"click", "double_click", "right_click", "mouse_down", "drag"})

_DESTRUCTIVE_NAME_RE = re.compile(
    r"(?:删除|永久删除|移除|卸载|格式化|清空|销毁|注销|停用|恢复出厂|出厂设置|购买|支付|付款|下单|提交订单|结算|"
    r"转账|汇款|群发|关闭账户|销户|退订|"
    r"\b(?:delete|remove|uninstall|format|erase|wipe|purge|deactivate|factory\s*reset|purchase|buy\s*now|"
    r"pay\s*now|checkout|place\s*order|transfer|close\s*account)\b)",
    re.IGNORECASE,
)
_SOFT_NAME_RE = re.compile(
    r"(?:发送|发布|提交|确认|退出登录|登出|重置|"
    r"\b(?:send|publish|submit|confirm|sign\s*out|log\s*out|reset)\b)",
    re.IGNORECASE,
)
# Closing a window or quitting an app can discard unsaved work, and the gate cannot tell whether
# anything is unsaved — so every close affordance asks first.
_CLOSE_NAME_RE = re.compile(
    r"(?:关闭|退出|"
    r"\b(?:close|quit|exit)\b)",
    re.IGNORECASE,
)

_CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9\-]{10,})"
)

_KEY_ALIASES = {
    "control": "ctrl", "cmd": "win", "command": "win", "super": "win", "meta": "win",
    "esc": "escape", "del": "delete", "return": "enter", "ins": "insert",
}
_ALWAYS_CONFIRM_COMBOS = frozenset({
    frozenset({"shift", "delete"}),
})
_STRICT_CONFIRM_COMBOS = frozenset({
    frozenset({"alt", "f4"}),
    frozenset({"win", "l"}),
})
_NOTICE_COMBOS = frozenset({
    frozenset({"ctrl", "alt", "delete"}),
    frozenset({"ctrl", "shift", "delete"}),
    frozenset({"ctrl", "shift", "escape"}),
    frozenset({"win", "r"}),
    frozenset({"win", "x"}),
    frozenset({"ctrl", "w"}),
    frozenset({"ctrl", "f4"}),
    frozenset({"ctrl", "q"}),
    frozenset({"alt", "f4"}),
    frozenset({"alt", "f4", "ctrl"}),
    frozenset({"win", "l"}),
})
_NOTICE_KEYS = frozenset({"delete", "f4"})

_RISKY_APP_RE = re.compile(
    r"(?:^|[\s\\/])(?:cmd|command\s*prompt|powershell|pwsh|regedit|regedt32|diskpart|taskkill|msconfig|gpedit|"
    r"secpol|compmgmt|services\.msc|wsl|bash|terminal|wt|windows\s*terminal|shell)(?:$|\.exe|[\s\\/])",
    re.IGNORECASE,
)

_SCHEME_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.\-]*):")
_ALLOWED_SCHEMES = frozenset({"http", "https"})
_URL_PAYMENT_RE = re.compile(
    r"(?:支付|付款|结算|充值|提现|转账|购买|下单|\b(?:pay|payment|checkout|transfer|purchase|order|billing|wallet)\b)",
    re.IGNORECASE,
)

_READ_ONLY_BASH = frozenset({
    "dir", "ls", "type", "cat", "echo", "where", "which", "whoami", "hostname", "ver", "date", "time",
    "pwd", "tree", "findstr", "grep", "head", "tail", "wc", "more", "tasklist", "ipconfig", "systeminfo",
    "netstat", "arp", "route", "vol", "driverquery",
})
_BASH_SPLIT_RE = re.compile(r"&&|\|\||[;|]")
_BASH_REDIRECT_RE = re.compile(r">>?")

_CONFIRM_WORDS = (
    "确认", "确定", "执行", "继续", "是的", "好的", "可以", "同意", "没问题", "确认执行",
    "yes", "confirm", "okay", "proceed", "go ahead", "do it", "sure",
)
_CANCEL_WORDS = (
    "取消", "不要", "停下", "停止", "不用", "算了", "放弃", "别执行", "不要执行",
    "no", "cancel", "stop", "abort", "don't", "dont", "never mind", "nevermind",
)
_SINGLE_CONFIRM = frozenset({"是", "好", "行", "y", "ok"})
_SINGLE_CANCEL = frozenset({"否", "不", "别", "n"})


def _keys(args: dict) -> frozenset[str]:
    raw = args.get("keys") or []
    if isinstance(raw, str):
        raw = raw.split("+")
    return frozenset(_KEY_ALIASES.get(str(k).strip().lower(), str(k).strip().lower()) for k in raw if str(k).strip())


def _mentions(text: str, word: str) -> bool:
    if word.isascii():
        if len(word) <= 2:
            return text == word
        return re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", text) is not None
    if len(word) == 1:
        return text == word
    return word in text


def _normalize_reply(text: str) -> str:
    cleaned = re.sub(r"[\s,.;:!?，。；：！？、\"'“”‘’()（）\[\]【】~…·\-]+", " ", str(text or "").lower())
    return cleaned.strip()


def classify_reply(text: str) -> str | None:
    """Return `"confirm"`, `"cancel"`, or `None` when the utterance is not a verdict.

    Cancel is checked first so "不要确认" and "取消执行" always deny.
    """
    t = _normalize_reply(text)
    if not t:
        return None
    if t in _SINGLE_CANCEL:
        return "cancel"
    if t in _SINGLE_CONFIRM:
        return "confirm"
    for word in _CANCEL_WORDS:
        if _mentions(t, word):
            return "cancel"
    for word in _CONFIRM_WORDS:
        if _mentions(t, word):
            return "confirm"
    return None


_SEVERITY = {SAFE: 0, NOTICE: 1, CONFIRM: 2, BLOCK: 3}


def stricter_of(first: RiskAssessment, second: RiskAssessment) -> RiskAssessment:
    """The assessment that adds more friction; ties keep `first`, the primary target."""
    return second if _SEVERITY.get(second.level, 1) > _SEVERITY.get(first.level, 1) else first


def _assess_pointer(element: ElementInfo | None, *, strict: bool) -> RiskAssessment:
    if element is None:
        return RiskAssessment(SAFE, "pointer", "no element metadata")
    haystack = f"{element.name} {element.control_type}".strip()
    if _DESTRUCTIVE_NAME_RE.search(haystack):
        return RiskAssessment(CONFIRM, "destructive", f"target looks destructive: {element.name[:60]!r}")
    # Only the deepest element's own name counts: an ancestor named 关闭 is usually a caption bar that
    # merely *contains* the close button, and gating that would stall unrelated clicks.
    leaf = element.leaf_name or element.name.split(" / ")[0]
    if not element.is_container and _CLOSE_NAME_RE.search(f"{leaf} {element.control_type}".strip()):
        reason = f"closing this can discard unsaved work: {leaf[:60]!r}"
        return RiskAssessment(CONFIRM, "close", reason) if strict else RiskAssessment(NOTICE, "close", reason)
    if _SOFT_NAME_RE.search(haystack):
        return RiskAssessment(NOTICE, "outbound", f"target sends or submits: {element.name[:60]!r}")
    return RiskAssessment(SAFE, "pointer", "element looks reversible")


def assess_command(
    cmd: ActionCommand,
    *,
    element: ElementInfo | None = None,
    policy: str = POLICY_HIGH_RISK,
) -> RiskAssessment:
    """Classify one parsed action line before it reaches the OS."""
    verb = cmd.verb.lower()
    args = cmd.args or {}
    strict = _is_strict(policy)

    if verb in _BENIGN_VERBS:
        return RiskAssessment(SAFE, "benign", f"{verb} has no side effect")

    if verb in _POINTER_VERBS:
        return _assess_pointer(element, strict=strict)

    if verb == "type":
        text = str(args.get("text", ""))
        if element is not None and element.is_password:
            return RiskAssessment(BLOCK, "credential", "refusing to type into a password field")
        if _SECRET_RE.search(text):
            return RiskAssessment(CONFIRM, "credential", "typed text looks like an API key or token")
        if _CARD_RE.search(text):
            return RiskAssessment(CONFIRM, "payment", "typed text looks like a card or account number")
        if len(text) > 500:
            return RiskAssessment(NOTICE, "bulk_input", f"typing {len(text)} characters")
        return RiskAssessment(SAFE, "input", "plain text input")

    if verb in ("press", "hotkey"):
        keys = _keys(args)
        if keys in _ALWAYS_CONFIRM_COMBOS:
            return RiskAssessment(CONFIRM, "destructive", f"key combo {sorted(keys)} can lose work or lock the session")
        if strict and keys in _STRICT_CONFIRM_COMBOS:
            return RiskAssessment(CONFIRM, "destructive", f"key combo {sorted(keys)} can lose work or lock the session")
        if keys in _NOTICE_COMBOS or keys <= _NOTICE_KEYS:
            return RiskAssessment(NOTICE, "window_control", f"key combo {sorted(keys)}")
        return RiskAssessment(SAFE, "keys", "reversible key combo")

    if verb == "open_app":
        app = str(args.get("text", "")).strip()
        if _RISKY_APP_RE.search(app):
            return RiskAssessment(CONFIRM, "shell", f"opening {app[:40]!r} allows arbitrary commands")
        return RiskAssessment(SAFE, "app", "app launch")

    if verb == "open_url":
        url = str(args.get("text", "")).strip()
        scheme = _SCHEME_RE.match(url)
        if scheme and scheme.group(1).lower() not in _ALLOWED_SCHEMES:
            return RiskAssessment(BLOCK, "scheme", f"refusing non-http(s) URL scheme {scheme.group(1)!r}")
        if _URL_PAYMENT_RE.search(url):
            return RiskAssessment(CONFIRM, "payment", f"URL looks like a payment or transfer page: {url[:60]!r}")
        return RiskAssessment(SAFE, "url", "web navigation")

    return RiskAssessment(NOTICE, "unknown_verb", f"unclassified verb {verb!r}")


def assess_bash(command: str, *, platform: str | None = None) -> RiskAssessment:
    """Classify a slow-planner shell command: hard blocklist, then read-only allowlist, else confirm."""
    text = str(command or "").strip()
    if not text:
        return RiskAssessment(BLOCK, "empty", "empty command")
    reason = check_bash_safety(text, platform=platform)
    if reason is not None:
        return RiskAssessment(BLOCK, "blocklist", reason)
    if _BASH_REDIRECT_RE.search(text):
        return RiskAssessment(CONFIRM, "write", "command redirects output into a file")
    for segment in _BASH_SPLIT_RE.split(text):
        tokens = segment.strip().split()
        if not tokens:
            continue
        head = tokens[0].strip("\"'").lower().rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
        if head.endswith(".exe"):
            head = head[:-4]
        if head not in _READ_ONLY_BASH:
            return RiskAssessment(CONFIRM, "write", f"command {head[:30]!r} is not on the read-only allowlist")
    return RiskAssessment(SAFE, "read_only", "read-only command")
