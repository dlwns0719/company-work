#!/usr/bin/env python3
"""다른 계정·다른 CLI 의 세션을 지금 Claude 데스크톱 앱 계정의 세션 목록에 맞춘다.

/session-sync 스킬이 쓰는 고정 도구다. 에이전트가 그때그때 코드를 짜지 않고 이 스크립트만 실행한다.

무엇을 하나
- Claude 다른 계정: 앱은 사이드바 목록(local_*.json)만 계정별 폴더에 따로 둔다. 대화 기록은 모든 계정이
  Claude 설정 폴더 하나를 같이 쓴다. 그래서 다른 계정 폴더의 목록 파일을 지금 계정 폴더에 맞추면 된다.
- Copilot: 대화 기록(events.jsonl)을 Claude Code 대화 기록 형식으로 바꿔 쓰고 목록 파일을 만든다.
  내 메시지와 답변은 전문을 옮기고, 도구 호출은 "[도구] 이름: 요약" 한 줄로 줄인다. 도구 결과는 옮기지 않는다.
- Codex: 대화 파일 수만 센다. 변환은 아직 없다.

사용:
    python -I scripts/session-sync/session_sync.py scan    [--json] [선택 인자]
    python -I scripts/session-sync/session_sync.py apply   [--live] [선택 인자]
    python -I scripts/session-sync/session_sync.py verify  [--json]
    python -I scripts/session-sync/session_sync.py restore --backup <zip>
    python -I scripts/session-sync/session_sync.py exclude --only <id 앞부분> [--undo]
    python -I scripts/session-sync/session_sync.py export  --id copilot:<id 앞부분> --out <폴더>

규칙
- scan 은 아무것도 쓰지 않는다.
- apply 는 앱이 꺼져 있을 때 전부 반영한다. --live 는 앱이 켜진 채로 새 세션 파일만 놓고 나머지는 보류로 보고한다.
  앱은 시작할 때 목록 폴더를 읽는다. --live 로 놓은 세션도 앱을 다시 켠 뒤에 보인다.
- 반영 전에 백업 zip 을 만든다. restore 가 그 zip 으로 되돌린다.
- 같은 대화 판정: Claude 는 sessionId 또는 cliSessionId, 다른 CLI 는 원본 id 로 만든 고정 UUID.
- 마지막 활동 시각이 더 최신인 쪽이 이긴다. 지금 계정 쪽이 더 최신이면 건드리지 않는다.
- 지금 계정에서 지운 세션(deleted_* 표시, 또는 넣었던 것이 사라진 경우)은 다시 넣지 않는다.
- 자동 실행 기록은 뺀다(--include-automation 으로 포함).
- 사용자가 exclude 로 뺀 다른 CLI 세션은 넣지 않는다(exclude --undo 로 되돌린다).
- verify 는 파일만 본다. 앱 목록에 보이는지는 앱을 다시 켠 뒤 따로 확인한다.
- 상태·백업·실행 기록은 <Claude 설정 폴더>/session-sync/ 에 둔다.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import shutil
import sqlite3
import string
import subprocess
import sys
import time
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

NS = uuid.UUID("6f1c2a5e-8d3b-4f7a-9c21-5e0b7d4a3f10")
STATE_DIRNAME = "session-sync"
BACKUP_KEEP = 10
# 갱신할 때 지금 계정 쪽 값을 남기는 필드. 보관 여부·마지막으로 본 시각처럼 이 계정에서 정한 것이다.
PRESERVE_DEST_KEYS = ("isArchived", "lastFocusedAt", "chromeTabGroupId", "recordKind")
AUTOMATION_CLIENTS = {"github/cli", "sdk"}
MARKER_MAX = 200
MARKERS_PER_TURN = 40
SYNTH_MODEL = "<synthetic>"
TITLE_MAX = 60
LABELS = {"copilot": "Copilot", "codex": "Codex"}

NOTE_FIRST = (
    "<system-reminder>\n"
    "이 대화의 앞부분은 {label} 세션({sid})에서 가져온 기록이다. session-sync 가 형식만 바꿔 옮겼다.\n"
    "- \"[도구] ...\" 줄은 그때 쓴 도구 호출을 한 줄로 줄인 기록이다. 호출 형식이 아니므로 따라 쓰지 않는다. "
    "도구는 이 환경의 방식대로 호출한다.\n"
    "- 도구 결과는 옮기지 않았다. 그때 만든 파일이나 바뀐 상태는 지금 직접 확인한 뒤에 전제로 삼는다.\n"
    "- 답변은 {label} 쪽 모델이 쓴 것이다.\n"
    "</system-reminder>"
)
NOTE_MORE = (
    "<system-reminder>\n"
    "아래는 같은 {label} 세션({sid})에서 그 뒤에 이어진 대화를 session-sync 가 덧붙인 것이다. "
    "\"[도구] ...\" 줄은 기록일 뿐 호출 형식이 아니고, 도구 결과는 옮기지 않았다.\n"
    "</system-reminder>"
)


# ---------------------------------------------------------------------------
# 공통 도구
# ---------------------------------------------------------------------------

def now_ms() -> int:
    return int(time.time() * 1000)


def iso_to_ms(s: str | None) -> int:
    if not s:
        return 0
    try:
        return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return 0


def ms_to_iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (ms % 1000)


def ms_to_day(ms: int) -> str:
    if not ms:
        return "-"
    return datetime.fromtimestamp(ms / 1000).strftime("%m-%d %H:%M")


def read_json(path: Path):
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def dump_compact(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-session-sync")
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def one_line(text: str, limit: int) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    return t if len(t) <= limit else t[: limit - 1] + "…"


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        k = ctypes.windll.kernel32
        k.OpenProcess.restype = ctypes.c_void_p
        h = k.OpenProcess(0x1000, False, int(pid))
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
        k.CloseHandle(ctypes.c_void_p(h))
        return bool(ok) and code.value == 259
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def desktop_app_pids() -> list[int] | None:
    """데스크톱 앱 프로세스 id 목록. 알 수 없으면 None.

    Windows 에서는 앱과 CLI 의 실행 파일 이름이 같다(claude.exe). 설치 경로로 가린다.
    """
    try:
        if os.name == "nt":
            cmd = (
                "Get-Process claude -ErrorAction SilentlyContinue | "
                "Where-Object { $_.Path -like '*\\WindowsApps\\Claude_*' -or $_.Path -like '*\\AnthropicClaude\\*' } | "
                "ForEach-Object { $_.Id }"
            )
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                               capture_output=True, text=True, timeout=60)
            return [int(x) for x in r.stdout.split() if x.isdigit()]
        pattern = "Claude.app/Contents/MacOS/Claude" if sys.platform == "darwin" else "claude-desktop"
        r = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True, timeout=30)
        return [int(x) for x in r.stdout.split() if x.isdigit()]
    except Exception:
        return None


def mapped_drives() -> dict[str, str]:
    """네트워크 드라이브 연결. {'\\\\서버\\공유'(소문자): 'Z:'}"""
    out: dict[str, str] = {}
    if os.name != "nt":
        return out
    try:
        mpr = ctypes.WinDLL("mpr")
        for c in string.ascii_uppercase:
            buf = ctypes.create_unicode_buffer(1024)
            n = ctypes.c_ulong(1024)
            if mpr.WNetGetConnectionW(f"{c}:", buf, ctypes.byref(n)) == 0 and buf.value:
                out[buf.value.rstrip("\\").lower()] = f"{c}:"
    except Exception:
        pass
    return out


def strip_ext_prefix(p: str) -> str:
    if p.startswith("\\\\?\\UNC\\"):
        return "\\\\" + p[8:]
    if p.startswith("\\\\?\\"):
        return p[4:]
    return p


def choose_cwd(raw: str, drives: dict[str, str]) -> tuple[str, str | None]:
    """원본 작업 폴더를 이 PC 에서 열 수 있는 폴더로 바꾼다. (폴더, 바꾼 이유 또는 None)"""
    p = strip_ext_prefix(raw or "")
    low = p.lower()
    for unc, drv in drives.items():
        if low == unc or low.startswith(unc + "\\"):
            p = drv + p[len(unc):]
            if len(p) == 2:
                p += "\\"
            break
    if p and os.path.isdir(p):
        return p, None
    return str(Path.home()), "원래 폴더 없음(%s), 홈 폴더로 대체" % (one_line(p, 70) or "빈 값")


def project_slug(cwd: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


# ---------------------------------------------------------------------------
# 위치 찾기
# ---------------------------------------------------------------------------

def claude_config_dir(arg: str | None) -> Path:
    return Path(arg or os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude"))


def find_sessions_roots() -> list[Path]:
    c: list[Path] = []
    if os.name == "nt":
        la, ra = os.environ.get("LOCALAPPDATA"), os.environ.get("APPDATA")
        if la:
            c += list(Path(la).glob("Claude-Data/claude_*/claude-code-sessions"))
            c += list(Path(la).glob("Packages/Claude_*/LocalCache/Roaming/Claude/claude-code-sessions"))
        if ra:
            c.append(Path(ra) / "Claude" / "claude-code-sessions")
    elif sys.platform == "darwin":
        c.append(Path.home() / "Library" / "Application Support" / "Claude" / "claude-code-sessions")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        c.append(Path(base) / "Claude" / "claude-code-sessions")
    return [p for p in c if p.is_dir()]


class Account:
    """계정/조직 한 쌍의 사이드바 폴더."""

    def __init__(self, path: Path):
        self.path = path
        self.account = path.parent.name
        self.org = path.name
        self.label = "%s/%s" % (self.account[:8], self.org[:8])
        self._records: dict[str, dict] | None = None
        self.unreadable: list[str] = []

    def record_paths(self) -> list[Path]:
        return sorted(self.path.glob("local_*.json"))

    def records(self) -> dict[str, dict]:
        if self._records is None:
            self._records = {}
            for p in self.record_paths():
                try:
                    d = read_json(p)
                    self._records[d.get("sessionId") or p.stem] = d
                except Exception:
                    self.unreadable.append(p.name)
        return self._records

    def deleted(self) -> set[str]:
        return {p.name[len("deleted_"):] for p in self.path.glob("deleted_*")}

    def archived(self) -> list[str]:
        idx = self.path / "archived-sessions.idx"
        if not idx.exists():
            return []
        try:
            return list(read_json(idx).get("archived") or [])
        except Exception:
            return []

    def mtime(self) -> float:
        m = 0.0
        for p in self.path.iterdir():
            if p.is_file():
                m = max(m, p.stat().st_mtime)
        return m


def list_accounts(root: Path) -> list[Account]:
    out = []
    for acc in sorted(root.iterdir()):
        if not acc.is_dir():
            continue
        for org in sorted(acc.iterdir()):
            if org.is_dir():
                out.append(Account(org))
    return out


def match_account(accounts: list[Account], spec: str) -> list[Account]:
    a, _, o = spec.partition("/")
    return [x for x in accounts if x.account.startswith(a) and (not o or x.org.startswith(o))]


def live_claude_sessions(cfg: Path) -> tuple[set[str], set[str], str | None]:
    """지금 떠 있는 Claude Code 프로세스의 (대화 id, 앱 세션 id, CLI 버전)."""
    cli: set[str] = set()
    host: set[str] = set()
    version = None
    for p in (cfg / "sessions").glob("*.json"):
        try:
            d = read_json(p)
        except Exception:
            continue
        if not pid_alive(d.get("pid") or 0):
            continue
        if d.get("sessionId"):
            cli.add(d["sessionId"])
        if d.get("hostSessionId"):
            host.add(d["hostSessionId"])
        version = d.get("version") or version
    return cli, host, version


def pick_dest(accounts: list[Account], spec: str | None, live_host: set[str]) -> tuple[Account, str]:
    if spec:
        m = match_account(accounts, spec)
        if len(m) != 1:
            raise SystemExit("--dest '%s' 에 맞는 계정 폴더가 %d개다. 계정/조직 앞부분을 더 길게 준다." % (spec, len(m)))
        return m[0], "--dest 로 지정"
    if not accounts:
        raise SystemExit("계정 폴더가 없다.")
    # Claude 세션 안에서 돌면 지금 계정·조직 id 가 환경 변수로 온다. 가장 확실한 근거다.
    acc, org = os.environ.get("CLAUDE_CODE_ACCOUNT_UUID"), os.environ.get("CLAUDE_CODE_ORGANIZATION_UUID")
    if acc and org:
        for a in accounts:
            if a.account == acc and a.org == org:
                return a, "이 세션의 계정·조직 id 와 같은 폴더"
    # 옮겨 온 세션은 두 폴더에 다 있으므로, 실행 중인 세션이 가장 많이 들어 있는 폴더를 고른다.
    counts = sorted(((sum(1 for h in live_host if (a.path / (h + ".json")).exists()), a) for a in accounts),
                    key=lambda x: x[0], reverse=True)
    if counts[0][0] > 0 and (len(counts) == 1 or counts[0][0] > counts[1][0]):
        return counts[0][1], "실행 중인 세션 %d개가 이 폴더에 있다" % counts[0][0]
    return max(accounts, key=lambda a: a.mtime()), "가장 최근에 바뀐 폴더"


def transcript_index(cfg: Path) -> dict[str, Path]:
    return {p.stem: p for p in (cfg / "projects").glob("*/*.jsonl")}


# ---------------------------------------------------------------------------
# 상태 파일
# ---------------------------------------------------------------------------

class State:
    def __init__(self, cfg: Path):
        self.dir = cfg / STATE_DIRNAME
        self.path = self.dir / "state.json"
        self.data = {"version": 1, "imports": {}, "claudeAdded": []}
        if self.path.exists():
            try:
                self.data.update(read_json(self.path))
            except Exception:
                pass

    @property
    def imports(self) -> dict:
        return self.data.setdefault("imports", {})

    @property
    def claude_added(self) -> list:
        return self.data.setdefault("claudeAdded", [])

    @property
    def excluded(self) -> dict:
        """사용자가 넣지 않기로 한 다른 CLI 세션. 키는 '<원본 종류>:<원본 id>'."""
        return self.data.setdefault("excluded", {})

    def save(self) -> None:
        write_bytes_atomic(self.path, json.dumps(self.data, ensure_ascii=False, indent=1).encode("utf-8"))

    def log(self, line: str) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.dir / "runs.log", "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), line))


# ---------------------------------------------------------------------------
# 다른 CLI 의 세션 읽기
# ---------------------------------------------------------------------------

class ExtSession:
    def __init__(self, tool: str, source_id: str):
        self.tool = tool
        self.source_id = source_id
        self.name = ""
        self.raw_cwd = ""
        self.client = ""
        self.created = ""
        self.updated = ""
        self.events: Path | None = None
        self.db_turns: list | None = None
        self.size = 0
        self.mtime = 0
        self.in_use = False
        self.label = LABELS.get(tool) or tool.capitalize()
        self._msgs: list[dict] | None = None

    @property
    def key(self) -> str:
        return "%s:%s" % (self.tool, self.source_id)

    @property
    def cli_id(self) -> str:
        return str(uuid.uuid5(NS, self.key))

    def messages(self) -> list[dict]:
        if self._msgs is None:
            if self.events is not None:
                self._msgs = copilot_messages_from_events(self.events, self.source_id)
            else:
                self._msgs = copilot_messages_from_turns(self.db_turns or [])
        return self._msgs

    def human_turns(self) -> int:
        return sum(1 for m in self.messages() if m["role"] == "user" and not m.get("relayed"))

    def title(self) -> str:
        base = self.name if self.name and self.name.lower() != "new session" else ""
        if not base:
            for m in self.messages():
                if m["role"] == "user" and not m.get("relayed"):
                    base = m["text"]
                    break
        return "[%s] %s" % (self.label, one_line(base or self.source_id[:8], TITLE_MAX))


def parse_flat_yaml(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        m = re.match(r"^([A-Za-z_]+):\s*(.*)$", line)
        if not m:
            continue
        v = m.group(2).strip()
        if len(v) >= 2 and v[0] == v[-1] == '"':
            try:
                v = json.loads(v)
            except ValueError:
                v = v[1:-1]
        elif len(v) >= 2 and v[0] == v[-1] == "'":
            v = v[1:-1].replace("''", "'")
        out[m.group(1)] = v
    return out


def brief_args(a) -> str:
    if isinstance(a, dict):
        for k in ("description", "path", "command", "pattern", "query", "message", "skill", "name", "url"):
            if isinstance(a.get(k), str) and a[k].strip():
                return a[k]
        return dump_compact(a) if a else ""
    if isinstance(a, str):
        return a
    return "" if a is None else dump_compact(a)


def tool_marker(req: dict) -> str:
    name = req.get("name") or req.get("toolName") or "tool"
    summ = req.get("intentionSummary") or brief_args(req.get("arguments"))
    return one_line("[도구] %s: %s" % (name, summ) if summ else "[도구] %s" % name, MARKER_MAX)


def render_parts(parts: list[tuple[str, str]]) -> str:
    """답변 조각과 도구 한 줄 요약을 순서대로 하나의 글로 잇는다. 도구 줄이 너무 많으면 가운데를 줄인다."""
    tool_idx = [i for i, (k, _) in enumerate(parts) if k == "tool"]
    if len(tool_idx) > MARKERS_PER_TURN:
        head, tail = MARKERS_PER_TURN * 5 // 8, MARKERS_PER_TURN * 3 // 8
        drop = set(tool_idx[head:len(tool_idx) - tail])
        kept: list[tuple[str, str]] = []
        noted = False
        for i, part in enumerate(parts):
            if i in drop:
                if not noted:
                    kept.append(("tool", "[도구] … 도구 호출 %d개 생략" % len(drop)))
                    noted = True
                continue
            kept.append(part)
        parts = kept
    blocks: list[str] = []
    run: list[str] = []
    for kind, text in parts:
        if kind == "tool":
            run.append(text)
            continue
        if run:
            blocks.append("\n".join(run))
            run = []
        blocks.append(text)
    if run:
        blocks.append("\n".join(run))
    return "\n\n".join(b for b in blocks if b)


def copilot_messages_from_events(path: Path, own_id: str = "") -> list[dict]:
    """events.jsonl 을 [{role, text, ts, key}] 로 바꾼다. 한 번의 내 메시지에 대한 답은 하나로 묶는다.

    - source 가 자기 세션 id 인 메시지는 메인 에이전트가 하위 에이전트에게 보낸 지시문이다. 뺀다.
    - source 가 다른 세션 id 인 메시지는 다른 세션이 보내 온 것이다. 표시를 붙여 남긴다.
    - parentToolCallId 가 있는 답변은 하위 에이전트의 것이다. 뺀다.
    """
    msgs: list[dict] = []
    parts: list[tuple[str, str]] = []
    first: dict | None = None

    def flush():
        nonlocal parts, first
        if first is not None and parts:
            text = render_parts(parts)
            if text:
                msgs.append({"role": "assistant", "text": text, "ts": first["ts"], "key": "a:" + first["id"]})
        parts, first = [], None

    with open(path, encoding="utf-8", errors="replace") as f:
        for raw in f:
            try:
                o = json.loads(raw)
            except ValueError:
                continue
            t = o.get("type")
            d = o.get("data") or {}
            if t == "user.message":
                flush()
                text = d.get("content")
                if not isinstance(text, str) or not text.strip():
                    continue
                src = d.get("source") or ""
                if own_id and src == "agent-" + own_id:
                    continue
                relayed = isinstance(src, str) and src.startswith("agent")
                if relayed:
                    text = "[다른 세션에서 온 메시지: %s]\n%s" % (src, text)
                msgs.append({"role": "user", "text": text, "ts": o.get("timestamp"), "key": "u:" + str(o.get("id")),
                             "relayed": relayed})
            elif t == "assistant.message":
                if d.get("parentToolCallId"):
                    continue
                if first is None:
                    first = {"id": str(o.get("id")), "ts": o.get("timestamp")}
                if isinstance(d.get("content"), str) and d["content"].strip():
                    parts.append(("text", d["content"].strip()))
                for req in d.get("toolRequests") or []:
                    if isinstance(req, dict):
                        parts.append(("tool", tool_marker(req)))
            elif t == "human_response.recorded":
                flush()
                content = (d.get("response") or {}).get("content")
                text = content if isinstance(content, str) else dump_compact(content)
                msgs.append({"role": "user", "text": "[질문에 대한 답]\n" + text, "ts": o.get("timestamp"),
                             "key": "h:" + str(o.get("id"))})
    flush()
    return msgs


def copilot_messages_from_turns(turns: list) -> list[dict]:
    msgs: list[dict] = []
    for idx, user, assistant, ts in turns:
        if user and user.strip():
            msgs.append({"role": "user", "text": user, "ts": ts, "key": "tu:%s" % idx})
        if assistant and assistant.strip():
            msgs.append({"role": "assistant", "text": assistant, "ts": ts, "key": "ta:%s" % idx})
    return msgs


def copilot_sessions(home: Path) -> list[ExtSession]:
    out: dict[str, ExtSession] = {}
    for wy in sorted((home / "session-state").glob("*/workspace.yaml")):
        d = wy.parent
        try:
            kv = parse_flat_yaml(wy.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        ev = d / "events.jsonl"
        if not ev.exists():
            continue
        s = ExtSession("copilot", kv.get("id") or d.name)
        s.name, s.raw_cwd, s.client = kv.get("name", ""), kv.get("cwd", ""), kv.get("client_name", "")
        s.created, s.updated = kv.get("created_at", ""), kv.get("updated_at", "")
        st = ev.stat()
        s.events, s.size, s.mtime = ev, st.st_size, int(st.st_mtime)
        for lock in d.glob("inuse.*.lock"):
            pid = lock.name.split(".")[1]
            if pid.isdigit() and pid_alive(int(pid)):
                s.in_use = True
        out[s.source_id] = s
    # 이벤트 파일 없이 요약 DB 에만 남은 세션
    db = home / "session-store.db"
    if db.exists():
        try:
            con = sqlite3.connect("file:" + db.as_posix() + "?mode=ro", uri=True, timeout=5)
            rows = con.execute("select id, cwd, summary, created_at, updated_at from sessions").fetchall()
            for sid, cwd, summary, created, updated in rows:
                if sid in out:
                    continue
                turns = con.execute("select turn_index, user_message, assistant_response, timestamp from turns "
                                    "where session_id=? order by turn_index", (sid,)).fetchall()
                if not turns:
                    continue
                s = ExtSession("copilot", sid)
                s.name, s.raw_cwd, s.client = summary or "", cwd or "", "db"
                s.created, s.updated = created or "", updated or ""
                s.db_turns = turns
                s.size, s.mtime = len(turns), iso_to_ms(updated) // 1000
                out[sid] = s
            con.close()
        except sqlite3.Error:
            pass
    return list(out.values())


def inbox_sessions(folder: Path, notes: list[str]) -> list[ExtSession]:
    """중립 형식(JSON) 세션을 읽는다. 엔진이 직접 읽지 못하는 CLI 나 다른 PC 의 세션은 이 형식으로 받는다.

    {"format": "session-sync/1", "tool": "codex", "id": "...", "title": "...", "cwd": "...",
     "createdAt": "ISO", "updatedAt": "ISO",
     "messages": [{"role": "user"|"assistant", "text": "...", "ts": "ISO", "key": "원본의 고정 id"}]}
    key 가 없으면 순번을 쓴다. 순번은 메시지가 뒤에만 늘 때에만 안정적이다.
    """
    out: list[ExtSession] = []
    if not folder.is_dir():
        return out
    for p in sorted(folder.glob("*.json")):
        try:
            d = read_json(p)
            tool, sid, raw = str(d["tool"]).lower(), str(d["id"]), d["messages"]
            if not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", tool) or tool == "claude" or not sid:
                raise ValueError("tool 또는 id 값이 맞지 않다")
            msgs = []
            for i, m in enumerate(raw):
                if m.get("role") not in ("user", "assistant") or not isinstance(m.get("text"), str):
                    raise ValueError("messages[%d] 의 role/text 가 맞지 않다" % i)
                if m["text"].strip():
                    msgs.append({"role": m["role"], "text": m["text"], "ts": m.get("ts") or d.get("updatedAt"),
                                 "key": "k:%s" % m["key"] if m.get("key") else "n:%d" % i})
        except Exception as e:
            notes.append("중립 형식 파일을 읽지 못했다: %s (%s)" % (p.name, e))
            continue
        s = ExtSession(tool, sid)
        if d.get("label"):
            s.label = one_line(str(d["label"]), 20)
        s.name, s.raw_cwd, s.client = str(d.get("title") or ""), str(d.get("cwd") or ""), "inbox"
        s.created, s.updated = str(d.get("createdAt") or ""), str(d.get("updatedAt") or "")
        st = p.stat()
        s.size, s.mtime = st.st_size, int(st.st_mtime)
        s._msgs = msgs
        out.append(s)
    return out


def is_automation(s: ExtSession) -> bool:
    """사람이 대화한 세션이 아닌 것. 스케줄러·시험 실행(한 번 묻고 끝), 사람 입력 없이 다른 세션의 지시만 받은 하위 세션."""
    if s.human_turns() == 0:
        return True
    return s.client in AUTOMATION_CLIENTS and s.human_turns() <= 1


def codex_rollouts(home: Path) -> int:
    n = 0
    for sub in ("sessions", "archived_sessions"):
        d = home / sub
        if d.is_dir():
            n += sum(1 for _ in d.rglob("rollout-*.jsonl"))
    return n


# ---------------------------------------------------------------------------
# Claude Code 대화 기록·목록 파일 만들기
# ---------------------------------------------------------------------------

def uid(key: str, part: str) -> str:
    return str(uuid.uuid5(NS, key + "|" + part))


def make_line(role: str, text: str, ts: str, u: str, common: dict, meta: bool = False) -> dict:
    if role == "user":
        line = {"parentUuid": None, "isSidechain": False, "type": "user",
                "message": {"role": "user", "content": text}, "uuid": u, "timestamp": ts}
        if meta:
            line["isMeta"] = True
    else:
        line = {"parentUuid": None, "isSidechain": False, "type": "assistant",
                "message": {"id": "msg_sync" + uuid.UUID(u).hex[:24], "type": "message", "role": "assistant",
                            "model": SYNTH_MODEL, "content": [{"type": "text", "text": text}],
                            "stop_reason": "end_turn", "stop_sequence": None,
                            "usage": {"input_tokens": 0, "output_tokens": 0,
                                      "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}},
                "uuid": u, "timestamp": ts}
    line.update(common)
    return line


def build_lines(s: ExtSession, cli_id: str, cwd: str, version: str) -> list[dict]:
    msgs = s.messages()
    common = {"userType": "external", "entrypoint": "cli", "cwd": cwd, "sessionId": cli_id,
              "version": version, "gitBranch": ""}
    label = s.label
    first_ts = (msgs[0]["ts"] if msgs else None) or ms_to_iso(now_ms())
    lines = [make_line("user", NOTE_FIRST.format(label=label, sid=s.source_id), first_ts, uid(s.key, "note:0"),
                       common, meta=True)]
    for m in msgs:
        lines.append(make_line(m["role"], m["text"], m["ts"] or first_ts, uid(s.key, m["key"]), common))
    chain(lines, None)
    return lines


def chain(lines: list[dict], parent: str | None) -> None:
    for line in lines:
        line["parentUuid"] = parent
        parent = line["uuid"]


def lines_to_bytes(lines: list[dict]) -> bytes:
    return ("\n".join(dump_compact(x) for x in lines) + "\n").encode("utf-8")


def read_transcript_uuids(path: Path) -> tuple[set[str], str | None]:
    """(파일에 있는 메시지 uuid 집합, 마지막 본문 메시지 uuid)"""
    present: set[str] = set()
    leaf = None
    with open(path, encoding="utf-8", errors="replace") as f:
        for raw in f:
            try:
                o = json.loads(raw)
            except ValueError:
                continue
            u = o.get("uuid")
            if not u:
                continue
            present.add(u)
            if o.get("type") in ("user", "assistant", "system", "attachment") and not o.get("isSidechain"):
                leaf = u
    return present, leaf


def build_record(s: ExtSession, cli_id: str, cwd: str, lines: list[dict], model: str) -> dict:
    stamps = [iso_to_ms(x["timestamp"]) for x in lines if x.get("timestamp")]
    created = iso_to_ms(s.created) or (min(stamps) if stamps else now_ms())
    last = max(stamps) if stamps else created
    assistants = [x for x in lines if x["type"] == "assistant"]
    rec = {
        "sessionId": "local_" + cli_id, "cliSessionId": cli_id,
        "cwd": cwd, "originCwd": cwd,
        "folderPlace": {"cwd": cwd, "realPath": os.path.realpath(cwd)},
        "createdAt": created, "lastActivityAt": last, "lastTurnEdgeAt": last,
        "model": model, "isArchived": False,
        "title": s.title(), "titleSource": "user",
        "permissionMode": "default",
        "remoteMcpServersConfig": [],
        "completedTurns": len(assistants),
        "interruptedAwaitingPerson": None, "lastSpawnRootDetected": False,
        "steeredByRemoteClient": False, "alwaysAllowedReasons": [], "sessionPermissionUpdates": [],
        "adoptedFromOtherSurface": True, "fromCliTranscript": True,
    }
    if assistants:
        rec["lastAssistantUuid"] = assistants[-1]["uuid"]
        rec["lastAssistantCliSessionId"] = cli_id
    return rec


def default_model(dest: Account) -> str:
    recs = [r for r in dest.records().values() if r.get("model")]
    if not recs:
        return "claude-sonnet-5-5"
    return max(recs, key=lambda r: r.get("lastActivityAt") or 0)["model"]


# ---------------------------------------------------------------------------
# 계획
# ---------------------------------------------------------------------------

class Ctx:
    def __init__(self, args):
        self.args = args
        self.cfg = claude_config_dir(args.claude_dir)
        roots = [Path(args.sessions_root)] if args.sessions_root else find_sessions_roots()
        if not roots:
            raise SystemExit("앱의 세션 목록 폴더(claude-code-sessions)를 찾지 못했다. --sessions-root 로 지정한다.")
        self.root = max(roots, key=lambda r: max((a.mtime() for a in list_accounts(r)), default=0))
        self.accounts = list_accounts(self.root)
        self.live_cli, self.live_host, version = live_claude_sessions(self.cfg)
        self.version = version or "2.1.0"
        self.dest, self.dest_why = pick_dest(self.accounts, args.dest, self.live_host)
        self.sources = [a for a in self.accounts if a.path != self.dest.path and a.record_paths()]
        if args.from_:
            wanted = [x for spec in args.from_ for x in match_account(self.accounts, spec)]
            self.sources = [a for a in self.sources if a in wanted]
        self.tindex = transcript_index(self.cfg)
        self.state = State(self.cfg)
        self.drives = mapped_drives()
        self.app = [] if args.no_app_check else desktop_app_pids()
        self.want = set(args.sources.split(","))


def plan_claude(ctx: Ctx) -> list[dict]:
    dest = ctx.dest
    drecs = dest.records()
    by_cli = {r.get("cliSessionId"): sid for sid, r in drecs.items() if r.get("cliSessionId")}
    ddel = dest.deleted()
    best: dict[str, tuple[Account, dict]] = {}
    for src in ctx.sources:
        for sid, rec in src.records().items():
            cur = best.get(sid)
            if cur is None or (rec.get("lastActivityAt") or 0) > (cur[1].get("lastActivityAt") or 0):
                best[sid] = (src, rec)
    items = []
    for sid, (src, rec) in sorted(best.items(), key=lambda kv: kv[1][1].get("lastActivityAt") or 0):
        cli = rec.get("cliSessionId") or ""
        sa = rec.get("lastActivityAt") or 0
        it = {"kind": "claude", "source": "claude:" + src.label, "id": sid, "title": rec.get("title") or "(제목 없음)",
              "srcActivity": sa, "archived": bool(rec.get("isArchived")) or sid in src.archived(),
              "src_path": str(src.path / (sid + ".json")), "dst_path": str(dest.path / (sid + ".json")),
              "action": "", "reason": ""}
        if cli in ddel or sid[len("local_"):] in ddel:
            it.update(action="skip", reason="지금 계정에서 지운 세션")
        elif sid in drecs:
            da = drecs[sid].get("lastActivityAt") or 0
            it["dstActivity"] = da
            if sa > da:
                if sid in ctx.live_host:
                    it.update(action="defer", reason="지금 계정에서 실행 중인 세션")
                else:
                    it.update(action="update", reason="원본이 더 최신")
            elif sa == da:
                it.update(action="same")
            else:
                it.update(action="dest-newer", reason="지금 계정이 더 최신")
        elif cli and cli in by_cli:
            it.update(action="same", reason="같은 대화가 다른 id(%s)로 이미 있다" % by_cli[cli][:14])
        elif sid in ctx.state.claude_added and not ctx.args.reimport:
            it.update(action="skip", reason="넣었던 뒤 지금 계정에서 사라진 세션(--reimport 로 다시 넣는다)")
        elif cli not in ctx.tindex:
            it.update(action="skip", reason="대화 기록 파일이 없다")
        else:
            it.update(action="add")
        items.append(it)
    return items


def plan_external(ctx: Ctx, sessions: list[ExtSession]) -> tuple[list[dict], dict]:
    dest = ctx.dest
    drecs = dest.records()
    ddel = dest.deleted()
    model = default_model(dest)
    items = []
    stats: dict[str, dict] = {}
    only = [x.lower() for x in (ctx.args.only or [])]
    for s in sorted(sessions, key=lambda x: x.updated or x.created):
        st = stats.setdefault(s.tool, {"label": s.label, "total": 0, "automation": 0, "empty": 0})
        st["total"] += 1
        if only and not any(s.source_id.lower().startswith(o) for o in only):
            continue
        cli_id = s.cli_id
        sid = "local_" + cli_id
        prev = ctx.state.imports.get(s.key)
        it = {"kind": "external", "source": s.tool, "id": s.key, "sessionId": sid, "action": "", "reason": "",
              "srcActivity": iso_to_ms(s.updated), "_s": s}
        tpath = ctx.tindex.get(cli_id)
        # 원본이 그대로면 읽지 않고 넘어간다
        if (prev and tpath and sid in drecs and prev.get("sourceSize") == s.size
                and prev.get("sourceMtime") == s.mtime and prev.get("tool_version") == 1):
            it.update(action="same", title=prev.get("title") or sid)
            items.append(it)
            continue
        msgs = s.messages()
        if not any(m["role"] == "user" for m in msgs):
            st["empty"] += 1
            continue
        if is_automation(s) and not ctx.args.include_automation:
            st["automation"] += 1
            continue
        it["title"] = s.title()
        it["users"] = s.human_turns()
        it["relayed"] = sum(1 for m in msgs if m.get("relayed"))
        it["answers"] = sum(1 for m in msgs if m["role"] == "assistant")
        if cli_id in ddel:
            it.update(action="skip", reason="지금 계정에서 지운 세션")
        elif s.key in ctx.state.excluded:
            it.update(action="skip", reason="사용자가 뺀 세션(exclude --only %s --undo 로 되돌린다)" % s.source_id[:8])
        elif prev and sid not in drecs and not ctx.args.reimport:
            it.update(action="skip", reason="넣었던 뒤 지금 계정에서 사라진 세션(--reimport 로 다시 넣는다)")
        elif s.in_use and not ctx.args.include_in_use:
            it.update(action="skip", reason="원본 세션이 지금 사용 중(끝난 뒤 다시 돌린다)")
        else:
            if prev and prev.get("cwd") and tpath:
                cwd, note = prev["cwd"], None
            else:
                cwd, note = choose_cwd(s.raw_cwd, ctx.drives)
            lines = build_lines(s, cli_id, cwd, ctx.version)
            data = lines_to_bytes(lines)
            if tpath is None:
                tpath = ctx.cfg / "projects" / project_slug(cwd) / (cli_id + ".jsonl")
            it.update(cwd=cwd, cwd_note=note, transcript=str(tpath), dst_path=str(dest.path / (sid + ".json")),
                      _lines=lines, _data=data, _model=model)
            if not tpath.exists():
                it.update(action="add")
            else:
                old = tpath.read_bytes()
                pristine = bool(prev) and sha256_bytes(old) == prev.get("sha256")
                present, leaf = read_transcript_uuids(tpath)
                fresh = [x for x in lines if x["uuid"] not in present and not x.get("isMeta")]
                if pristine and sha256_bytes(data) != prev.get("sha256"):
                    it.update(action="update", mode="rewrite", reason="원본에 대화가 늘었다")
                elif not pristine and fresh:
                    it.update(action="update", mode="append", _fresh=fresh, _leaf=leaf,
                              reason="원본에 대화 %d개가 늘었다(Claude 에서 이어 쓴 기록 뒤에 붙인다)" % len(fresh))
                elif sid not in drecs:
                    it.update(action="add", mode="record-only", reason="대화 기록은 있고 목록 파일만 없다")
                else:
                    it.update(action="same")
                if it["action"] == "update" and (cli_id in ctx.live_cli or sid in ctx.live_host):
                    it.update(action="defer", reason="Claude 에서 실행 중인 세션")
        items.append(it)
    return items, stats


def make_plan(ctx: Ctx) -> dict:
    plan = {"items": [], "notes": [], "stats": {}, "codexRollouts": None}
    if "claude" in ctx.want:
        plan["items"] += plan_claude(ctx)
    plan["items"] += (ext := plan_external(ctx, external_sessions(ctx, plan["notes"])))[0]
    plan["stats"] = ext[1]
    if "codex" in ctx.want:
        home = Path(ctx.args.codex_home or os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
        n = codex_rollouts(home) if home.is_dir() else 0
        plan["codexRollouts"] = n
        if n:
            plan["notes"].append("Codex 대화 파일 %d개가 있지만 엔진에 변환기가 없다. 가이드의 '새 CLI' 절차로 "
                                 "중립 형식을 만들어 inbox 에 넣는다." % n)
    return plan


def external_sessions(ctx: Ctx, notes: list[str]) -> list[ExtSession]:
    """다른 CLI 의 세션을 모은다. 새 원본을 엔진에 넣으려면 여기에 한 갈래를 더한다."""
    sessions: list[ExtSession] = []
    if "copilot" in ctx.want:
        home = Path(ctx.args.copilot_home or (Path.home() / ".copilot"))
        if home.is_dir():
            sessions += copilot_sessions(home)
    if "inbox" in ctx.want:
        sessions += inbox_sessions(Path(ctx.args.inbox) if ctx.args.inbox else ctx.state.dir / "inbox", notes)
    return sessions


def public_item(it: dict) -> dict:
    return {k: v for k, v in it.items() if not k.startswith("_")}


ACTION_LABEL = {"add": "추가", "update": "갱신", "same": "같음", "dest-newer": "여기가 최신", "skip": "제외",
                "defer": "보류"}


def print_plan(ctx: Ctx, plan: dict) -> None:
    dest = ctx.dest
    print("세션 목록 폴더: %s" % ctx.root)
    print("대상 계정(지금 계정): %s  세션 %d개, 삭제 표시 %d개  [판정: %s]"
          % (dest.label, len(dest.records()), len(dest.deleted()), ctx.dest_why))
    app = ctx.app
    print("데스크톱 앱: %s" % ("알 수 없음" if app is None else ("켜짐(프로세스 %d개)" % len(app) if app else "꺼짐")))
    if "claude" in ctx.want:
        if not ctx.sources:
            print("\n[Claude 다른 계정] 세션이 있는 다른 계정 폴더가 없다.")
        for src in ctx.sources:
            print("\n[Claude 다른 계정] %s  세션 %d개" % (src.label, len(src.records())))
        _print_group([i for i in plan["items"] if i["kind"] == "claude"])
    for tool, st in plan["stats"].items():
        print("\n[%s] 기록 %d개 (자동 실행·하위 세션 %d개, 대화 없음 %d개 제외)"
              % (st["label"], st["total"], st["automation"], st["empty"]))
        _print_group([i for i in plan["items"] if i["kind"] == "external" and i["source"] == tool])
    if plan["codexRollouts"] is not None and "codex" not in plan["stats"]:
        n = plan["codexRollouts"]
        print("\n[Codex] 이 PC 의 대화 파일 %d개%s" % (n, " (엔진에 변환기 없음)" if n else ""))
    for n in plan["notes"]:
        print("참고: " + n)


def _print_group(items: list[dict]) -> None:
    counts: dict[str, int] = {}
    for i in items:
        counts[i["action"]] = counts.get(i["action"], 0) + 1
    print("  " + " · ".join("%s %d" % (ACTION_LABEL[a], counts.get(a, 0)) for a in ACTION_LABEL))
    for i in items:
        if i["action"] == "same":
            continue
        extra = ""
        if i.get("users") is not None:
            extra = "  내 메시지 %d·답변 %d" % (i["users"], i["answers"])
            if i.get("relayed"):
                extra += "·다른 세션에서 온 메시지 %d" % i["relayed"]
        if i.get("cwd"):
            extra += "  폴더=%s" % i["cwd"]
        if i.get("cwd_note"):
            extra += " (%s)" % i["cwd_note"]
        reason = "  -- %s" % i["reason"] if i.get("reason") else ""
        print("  - %-6s %s  %s%s%s" % (ACTION_LABEL[i["action"]], ms_to_day(i.get("srcActivity") or 0),
                                      one_line(i.get("title") or i["id"], 50), extra, reason))


# ---------------------------------------------------------------------------
# 반영·백업·되돌리기·검증
# ---------------------------------------------------------------------------

def make_backup(ctx: Ctx, overwrite: list[Path], created: list[Path]) -> Path:
    bdir = ctx.state.dir / "backups"
    bdir.mkdir(parents=True, exist_ok=True)
    zpath = bdir / (datetime.now().strftime("%Y%m%d-%H%M%S") + ".zip")
    manifest = {"dest": str(ctx.dest.path), "created": [str(p) for p in created], "overwritten": []}
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(ctx.dest.path.iterdir()):
            if p.is_file():
                z.write(p, "sidebar/" + p.name)
        for i, p in enumerate(overwrite):
            if p.exists():
                arc = "overwritten/%03d_%s" % (i, p.name)
                z.write(p, arc)
                manifest["overwritten"].append({"path": str(p), "arc": arc})
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))
    for old in sorted(bdir.glob("*.zip"))[:-BACKUP_KEEP]:
        old.unlink()
    return zpath


def cmd_apply(ctx: Ctx) -> int:
    live = ctx.args.live
    if ctx.app is None and not (live or ctx.args.assume_app_closed):
        print("앱이 켜져 있는지 알 수 없다. 꺼져 있으면 --assume-app-closed, 켜져 있으면 --live 를 준다.")
        return 2
    if ctx.app and not live:
        print("데스크톱 앱이 켜져 있다(프로세스 %d개). 앱을 끄고 다시 돌리거나 --live 로 새 세션 추가만 한다." % len(ctx.app))
        return 2
    plan = make_plan(ctx)
    todo, deferred = [], [i for i in plan["items"] if i["action"] == "defer"]
    for it in plan["items"]:
        if it["action"] not in ("add", "update"):
            continue
        if live and (it["action"] == "update" and it["kind"] == "claude"):
            it["reason"] = "앱이 켜져 있어 목록 파일 갱신은 미룬다"
            deferred.append(it)
        elif live and it["kind"] == "claude" and it.get("archived"):
            it["reason"] = "앱이 켜져 있어 보관 세션 추가는 미룬다"
            deferred.append(it)
        else:
            todo.append(it)
    if not todo:
        print("반영할 것이 없다. 보류 %d개." % len(deferred))
        _print_deferred(deferred)
        return 0

    state_path = ctx.state.path
    idx_path = ctx.dest.path / "archived-sessions.idx"
    overwrite, created = [state_path, idx_path], []
    for it in todo:
        dst = Path(it["dst_path"])
        (overwrite if dst.exists() else created).append(dst)
        if it["kind"] == "external" and it.get("mode") != "record-only":
            t = Path(it["transcript"])
            (overwrite if t.exists() else created).append(t)
    backup = make_backup(ctx, overwrite, created)
    print("백업: %s" % backup)

    done = {"add": 0, "update": 0}
    drecs = ctx.dest.records()
    archived = ctx.dest.archived()
    idx_dirty = False
    for it in todo:
        dst = Path(it["dst_path"])
        if it["kind"] == "claude":
            if it["action"] == "add":
                shutil.copyfile(it["src_path"], dst)
                if it["id"] not in ctx.state.claude_added:
                    ctx.state.claude_added.append(it["id"])
                if it.get("archived") and it["id"] not in archived:
                    archived.append(it["id"])
                    idx_dirty = True
            else:
                merged = dict(read_json(Path(it["src_path"])))
                cur = drecs.get(it["id"], {})
                for k in PRESERVE_DEST_KEYS:
                    if k in cur:
                        merged[k] = cur[k]
                write_bytes_atomic(dst, dump_compact(merged).encode("utf-8"))
        else:
            s: ExtSession = it["_s"]
            cli_id = s.cli_id
            tpath = Path(it["transcript"])
            mode = it.get("mode")
            if mode == "append":
                fresh = [dict(x) for x in it["_fresh"]]
                label = s.label
                note = make_line("user", NOTE_MORE.format(label=label, sid=s.source_id), fresh[0]["timestamp"],
                                 uid(s.key, "note:" + fresh[0]["uuid"]),
                                 {k: fresh[0][k] for k in ("userType", "entrypoint", "cwd", "sessionId", "version",
                                                           "gitBranch")}, meta=True)
                batch = [note] + fresh
                chain(batch, it["_leaf"])
                with open(tpath, "ab") as f:
                    f.write(lines_to_bytes(batch))
            elif mode != "record-only":
                write_bytes_atomic(tpath, it["_data"])
            if not dst.exists():
                write_bytes_atomic(dst, dump_compact(build_record(s, cli_id, it["cwd"], it["_lines"],
                                                                   it["_model"])).encode("utf-8"))
            elif not live:
                rec = read_json(dst)
                newer = build_record(s, cli_id, it["cwd"], it["_lines"], it["_model"])
                rec["lastActivityAt"] = max(rec.get("lastActivityAt") or 0, newer["lastActivityAt"])
                write_bytes_atomic(dst, dump_compact(rec).encode("utf-8"))
            ctx.state.imports[s.key] = {
                "tool_version": 1, "sessionId": "local_" + cli_id, "cliSessionId": cli_id, "title": it["title"],
                "cwd": it["cwd"], "transcript": str(tpath), "sha256": sha256_bytes(tpath.read_bytes()),
                "sourceSize": s.size, "sourceMtime": s.mtime, "syncedAt": ms_to_iso(now_ms()),
            }
        done[it["action"]] += 1
    if idx_dirty:
        write_bytes_atomic(idx_path, dump_compact({"v": 1, "archived": archived}).encode("utf-8"))
    ctx.state.save()
    ctx.state.log("apply live=%s dest=%s add=%d update=%d deferred=%d backup=%s"
                  % (live, ctx.dest.label, done["add"], done["update"], len(deferred), backup.name))
    print("반영: 추가 %d · 갱신 %d · 보류 %d" % (done["add"], done["update"], len(deferred)))
    for it in todo:
        print("  - %s %s" % (ACTION_LABEL[it["action"]], one_line(it.get("title") or it["id"], 60)))
    _print_deferred(deferred)
    if live:
        print("앱이 켜진 채로 파일을 놓았다. 앱은 시작할 때 목록 폴더를 읽으므로, 앱을 다시 켠 뒤에 목록에 보인다.")
    return 0


def _print_deferred(deferred: list[dict]) -> None:
    for it in deferred:
        print("  - 보류 %s  -- %s" % (one_line(it.get("title") or it["id"], 50), it.get("reason", "")))


def cmd_scan(ctx: Ctx) -> int:
    plan = make_plan(ctx)
    n = sum(1 for i in plan["items"] if i["action"] in ("add", "update"))
    if ctx.args.json:
        out = {"root": str(ctx.root), "dest": {"path": str(ctx.dest.path), "label": ctx.dest.label,
                                                 "why": ctx.dest_why, "sessions": len(ctx.dest.records())},
               "appRunning": None if ctx.app is None else bool(ctx.app),
               "sources": [{"label": a.label, "sessions": len(a.records())} for a in ctx.sources],
               "items": [public_item(i) for i in plan["items"]], "stats": plan["stats"], "notes": plan["notes"],
               "codexRollouts": plan["codexRollouts"], "toApply": n}
        print(json.dumps(out, ensure_ascii=False, indent=1))
    else:
        print_plan(ctx, plan)
        print("\n반영할 것 %d개. scan 은 아무것도 쓰지 않았다." % n)
    return 0


def cmd_verify(ctx: Ctx) -> int:
    dest = ctx.dest
    recs = dest.records()
    tindex = ctx.tindex
    missing = [r.get("title") or sid for sid, r in recs.items() if r.get("cliSessionId") not in tindex]
    idx_orphans = [x for x in dest.archived() if x not in recs]
    imports = []
    for key, imp in ctx.state.imports.items():
        t = Path(imp.get("transcript", ""))
        row = {"key": key, "title": imp.get("title"), "sessionId": imp.get("sessionId"),
               "record": imp.get("sessionId") in recs, "transcript": t.exists(), "lines": 0, "parse_ok": False}
        if t.exists():
            try:
                with open(t, encoding="utf-8") as f:
                    rows = [json.loads(x) for x in f if x.strip()]
                row["lines"], row["parse_ok"] = len(rows), True
            except ValueError:
                pass
        imports.append(row)
    out = {"dest": dest.label, "sessions": len(recs), "unreadable": dest.unreadable,
           "withoutTranscript": missing, "archivedIdxWithoutRecord": idx_orphans, "imports": imports}
    if ctx.args.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
    else:
        print("대상 계정 %s: 목록 파일 %d개, 읽지 못한 파일 %d개" % (dest.label, len(recs), len(dest.unreadable)))
        print("대화 기록이 없는 세션 %d개%s" % (len(missing), (": " + ", ".join(map(str, missing))) if missing else ""))
        print("보관 목록에만 있는 id %d개" % len(idx_orphans))
        print("가져온 세션 %d개 (파일 수준 판정이다. 앱 목록에 보이는지는 앱을 다시 켠 뒤 따로 본다)" % len(imports))
        for r in imports:
            ok = r["record"] and r["transcript"] and r["parse_ok"]
            print("  - %s %s  목록 파일=%s 대화 기록=%s(%d줄)" % ("파일 정상" if ok else "파일 이상", one_line(r["title"] or r["key"], 50),
                                                           "있음" if r["record"] else "없음",
                                                           "있음" if r["transcript"] else "없음", r["lines"]))
    bad = bool(dest.unreadable or missing or any(not (r["record"] and r["transcript"] and r["parse_ok"]) for r in imports))
    return 1 if bad else 0


def cmd_restore(ctx: Ctx) -> int:
    if ctx.app is None and not ctx.args.assume_app_closed:
        print("앱이 켜져 있는지 알 수 없다. 꺼져 있으면 --assume-app-closed 를 준다.")
        return 2
    if ctx.app:
        print("데스크톱 앱이 켜져 있다. 앱을 끄고 되돌린다.")
        return 2
    zpath = Path(ctx.args.backup)
    allowed = [ctx.root.resolve(), (ctx.cfg / "projects").resolve(), ctx.state.dir.resolve()]

    def inside(p: Path) -> bool:
        rp = p.resolve()
        return any(a == rp or a in rp.parents for a in allowed)

    with zipfile.ZipFile(zpath) as z:
        man = json.loads(z.read("manifest.json"))
        removed = restored = 0
        for p in map(Path, man.get("created", [])):
            if inside(p) and p.is_file():
                p.unlink()
                removed += 1
        for ent in man.get("overwritten", []):
            p = Path(ent["path"])
            if inside(p):
                write_bytes_atomic(p, z.read(ent["arc"]))
                restored += 1
    ctx.state.log("restore backup=%s removed=%d restored=%d" % (zpath.name, removed, restored))
    print("되돌림: 새로 만든 파일 %d개 삭제, 덮어쓴 파일 %d개 복원" % (removed, restored))
    return 0


def cmd_exclude(ctx: Ctx) -> int:
    """사용자가 넣지 않기로 한 다른 CLI 세션을 state.json 에 적는다(--undo 는 지운다). 앱 폴더는 건드리지 않는다."""
    only = [x.lower() for x in (ctx.args.only or [])]
    if not only:
        print("exclude 는 --only <id 앞부분> 이 필요하다.")
        return 2
    sessions = external_sessions(ctx, [])
    hits = []
    for o in only:
        found = [s for s in sessions if s.source_id.lower().startswith(o)]
        if len(found) != 1:
            print("'%s' 에 맞는 세션이 %d개다. 하나만 맞도록 id 앞부분을 더 길게 준다." % (o, len(found)))
            for s in found[:10]:
                print("  - %s %s" % (s.key, one_line(s.title(), 50)))
            return 2
        hits.append(found[0])
    ex = ctx.state.excluded
    for s in hits:
        if ctx.args.undo:
            gone = ex.pop(s.key, None)
            print("  - %s %s" % ("되돌림" if gone else "빼 둔 적 없음", one_line(s.title(), 60)))
        else:
            ex[s.key] = {"title": s.title(), "excludedAt": ms_to_iso(now_ms())}
            print("  - 뺌 %s" % one_line(s.title(), 60))
    ctx.state.save()
    ctx.state.log("exclude undo=%s keys=%s" % (bool(ctx.args.undo), ",".join(s.key for s in hits)))
    return 0


def cmd_export(ctx: Ctx) -> int:
    tool, _, prefix = ctx.args.id.partition(":")
    ctx.want = {"copilot", "inbox"}
    hits = [s for s in external_sessions(ctx, []) if s.tool == tool and s.source_id.startswith(prefix)]
    if len(hits) != 1:
        print("'%s' 에 맞는 세션이 %d개다." % (prefix, len(hits)))
        return 2
    s = hits[0]
    cli_id = ctx.args.session_id or s.cli_id
    cwd = ctx.args.cwd or choose_cwd(s.raw_cwd, ctx.drives)[0]
    lines = build_lines(s, cli_id, cwd, ctx.version)
    out = Path(ctx.args.out) / (cli_id + ".jsonl")
    write_bytes_atomic(out, lines_to_bytes(lines))
    print(json.dumps({"out": str(out), "title": s.title(), "cwd": cwd, "lines": len(lines),
                      "users": s.human_turns(),
                      "answers": sum(1 for m in s.messages() if m["role"] == "assistant")}, ensure_ascii=False))
    return 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="다른 계정·다른 CLI 의 세션을 지금 Claude 계정의 세션 목록에 맞춘다.")
    ap.add_argument("command", choices=["scan", "apply", "verify", "restore", "exclude", "export"])
    ap.add_argument("--sources", default="claude,copilot,codex,inbox",
                    help="쉼표로 구분: claude(다른 계정), copilot, codex(개수만), inbox(중립 형식)")
    ap.add_argument("--inbox", help="중립 형식 JSON 폴더(기본 <Claude 설정 폴더>/session-sync/inbox)")
    ap.add_argument("--dest", help="대상 계정 폴더 '계정/조직' 앞부분. 없으면 이 세션의 계정·조직 id, 실행 중인 세션이 "
                                   "가장 많은 폴더, 가장 최근에 바뀐 폴더 순으로 고른다")
    ap.add_argument("--from", dest="from_", action="append", help="원본 Claude 계정 폴더 '계정/조직' 앞부분(여러 번)")
    ap.add_argument("--only", action="append", help="다른 CLI 세션 id 앞부분(여러 번). 준 것만 다룬다")
    ap.add_argument("--include-automation", action="store_true", help="자동 실행 기록도 넣는다")
    ap.add_argument("--include-in-use", action="store_true", help="원본이 사용 중인 세션도 넣는다")
    ap.add_argument("--reimport", action="store_true", help="넣었다가 지운 세션을 다시 넣는다")
    ap.add_argument("--undo", action="store_true", help="exclude: 빼 둔 기록을 지운다")
    ap.add_argument("--live", action="store_true", help="앱이 켜진 채로 새 세션 추가만 한다")
    ap.add_argument("--assume-app-closed", action="store_true", help="앱 실행 여부를 알 수 없을 때 꺼진 것으로 본다")
    ap.add_argument("--no-app-check", action="store_true",
                    help="앱 실행 여부를 보지 않는다. 시험용 폴더(--sessions-root, --claude-dir)에서만 쓴다")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--sessions-root", help="claude-code-sessions 폴더")
    ap.add_argument("--claude-dir", help="Claude 설정 폴더(기본 CLAUDE_CONFIG_DIR 또는 ~/.claude)")
    ap.add_argument("--copilot-home", help="Copilot 폴더(기본 ~/.copilot)")
    ap.add_argument("--codex-home", help="Codex 폴더(기본 CODEX_HOME 또는 ~/.codex)")
    ap.add_argument("--backup", help="restore: 백업 zip 경로")
    ap.add_argument("--id", help="export: <원본 종류>:<id 앞부분> (예: copilot:1a2b3c4d)")
    ap.add_argument("--out", help="export: 출력 폴더")
    ap.add_argument("--session-id", help="export: 대화 기록에 쓸 세션 id")
    ap.add_argument("--cwd", help="export: 대화 기록에 쓸 작업 폴더")
    args = ap.parse_args()
    if args.command == "restore" and not args.backup:
        ap.error("restore 는 --backup 이 필요하다")
    if args.command == "export" and not (args.id and args.out):
        ap.error("export 는 --id 와 --out 이 필요하다")
    ctx = Ctx(args)
    return {"scan": cmd_scan, "apply": cmd_apply, "verify": cmd_verify, "restore": cmd_restore,
            "exclude": cmd_exclude, "export": cmd_export}[args.command](ctx)


if __name__ == "__main__":
    sys.exit(main())
