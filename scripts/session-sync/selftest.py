#!/usr/bin/env python3
"""session_sync.py 자가 시험. 임시 폴더에 가짜 계정·대화 기록을 만들어 엔진의 판정과 반영을 확인한다.

실제 앱 폴더와 Claude 설정 폴더는 건드리지 않는다. 새 OS 나 새 PC 에서 엔진이 도는지 먼저 볼 때 쓴다.
앱이 그 파일을 받아들이는지는 이 시험으로 알 수 없다. 그것은 실제 반영 뒤 앱을 다시 켜서 확인한다.

사용:
    python -I scripts/session-sync/selftest.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ENGINE = Path(__file__).resolve().parent / "session_sync.py"
FAILS = []


def check(name, cond, detail=""):
    print("  %s %s%s" % ("통과" if cond else "실패", name, (" -- " + str(detail)) if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


def dump(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def record(acc, n, activity, archived=False, **extra):
    sid = "local_0000000%d-0000-4000-8000-000000000000" % n
    rec = {"sessionId": sid, "cliSessionId": "c000000%d-0000-4000-8000-000000000000" % n, "cwd": str(acc),
           "lastActivityAt": activity, "isArchived": archived, "title": "세션 %d" % n, "model": "m"}
    rec.update(extra)
    dump(acc / (sid + ".json"), rec)
    return rec


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    tmp = Path(tempfile.mkdtemp(prefix="session-sync-selftest-"))
    cfg, root, inbox = tmp / "claude", tmp / "root", tmp / "inbox"
    dest, src = root / "aaaa1111" / "org1", root / "bbbb2222" / "org1"
    work = tmp / "work"
    work.mkdir(parents=True)
    (cfg / "sessions").mkdir(parents=True)

    # 지금 계정: 1번(옛값), 2번(더 최신), 4번은 지웠다
    d1 = record(dest, 1, 100, archived=True, lastFocusedAt=777)
    record(dest, 2, 300)
    (dest / "deleted_c0000004-0000-4000-8000-000000000000").write_text("1", encoding="utf-8")
    # 다른 계정: 1번(더 최신), 2번(옛값), 3번(새 세션·보관), 4번(여기서 지움), 5번(대화 기록 없음)
    record(src, 1, 200, title="세션 1 새 제목")
    record(src, 2, 250)
    record(src, 3, 150, archived=True)
    record(src, 4, 150)
    record(src, 5, 150)
    dump(src / "archived-sessions.idx", {"v": 1, "archived": ["local_00000003-0000-4000-8000-000000000000"]})
    for n in (1, 2, 3, 4):
        p = cfg / "projects" / "p" / ("c000000%d-0000-4000-8000-000000000000.jsonl" % n)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{}\n", encoding="utf-8")

    def neutral(n_msgs):
        msgs = []
        for i in range(n_msgs):
            msgs.append({"role": "user" if i % 2 == 0 else "assistant", "text": "메시지 %d" % i,
                         "ts": "2026-01-01T00:0%d:00.000Z" % i, "key": "m%d" % i})
        dump(inbox / "s.json", {"format": "session-sync/1", "tool": "othercli", "id": "abc", "title": "다른 CLI 세션",
                                "cwd": str(work), "updatedAt": "2026-01-01T00:09:00.000Z", "messages": msgs})

    neutral(2)
    # 사용자가 빼기로 할 중립 형식 세션
    dump(inbox / "s2.json", {"format": "session-sync/1", "tool": "othercli", "id": "skipme", "title": "뺄 세션",
                             "cwd": str(work), "updatedAt": "2026-01-01T00:05:00.000Z",
                             "messages": [{"role": "user", "text": "한 줄 지시", "ts": "2026-01-01T00:00:00.000Z", "key": "k0"},
                                          {"role": "assistant", "text": "끝", "ts": "2026-01-01T00:01:00.000Z", "key": "k1"}]})
    env ={k: v for k, v in os.environ.items() if not k.upper().startswith("CLAUDE")}
    base = [sys.executable, "-I", str(ENGINE)]
    common = ["--sessions-root", str(root), "--claude-dir", str(cfg), "--dest", "aaaa1111", "--inbox", str(inbox),
              "--sources", "claude,inbox", "--no-app-check"]

    def run(cmd, *more):
        r = subprocess.run(base + [cmd] + common + list(more), capture_output=True, env=env)
        return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")

    def scan():
        code, out, err = run("scan", "--json")
        if code != 0:
            raise SystemExit("scan 실패: " + out + err)
        return {i["id"]: i for i in json.loads(out)["items"]}

    def sid(n):
        return "local_0000000%d-0000-4000-8000-000000000000" % n

    print("1. 판정")
    by_full = scan()
    check("1번: 원본이 더 최신이면 갱신", by_full[sid(1)]["action"] == "update", by_full[sid(1)])
    check("2번: 지금 계정이 더 최신이면 그대로", by_full[sid(2)]["action"] == "dest-newer")
    check("3번: 없는 세션은 추가", by_full[sid(3)]["action"] == "add")
    check("4번: 여기서 지운 세션은 제외", by_full[sid(4)]["action"] == "skip")
    check("5번: 대화 기록이 없으면 제외", by_full[sid(5)]["action"] == "skip")
    check("중립 형식 세션은 추가", by_full["othercli:abc"]["action"] == "add")
    check("뺄 세션도 처음에는 추가", by_full["othercli:skipme"]["action"] == "add")

    print("2. 사용자가 뺀 세션")
    code, out, err = run("exclude")
    check("--only 없는 exclude 는 거부", code == 2, out + err)
    code, out, err = run("exclude", "--only", "skipme")
    check("exclude 종료 코드 0", code == 0, out + err)
    it = scan()["othercli:skipme"]
    check("뺀 세션은 제외로 판정", it["action"] == "skip" and "뺀" in it["reason"], it)

    print("3. 반영")
    code, out, err = run("apply")
    check("apply 종료 코드 0", code == 0, out + err)
    r1 = json.loads((dest / (sid(1) + ".json")).read_text(encoding="utf-8"))
    check("1번 갱신: 활동 시각·제목은 원본 값", r1["lastActivityAt"] == 200 and r1["title"] == "세션 1 새 제목", r1)
    check("1번 갱신: 보관 여부·마지막으로 본 시각은 지금 계정 값", r1["isArchived"] is True and r1["lastFocusedAt"] == 777, r1)
    check("3번 추가됨", (dest / (sid(3) + ".json")).exists())
    idx = json.loads((dest / "archived-sessions.idx").read_text(encoding="utf-8"))
    check("3번이 보관 목록에 들어감", sid(3) in idx["archived"], idx)
    check("4번·5번은 안 들어감", not (dest / (sid(4) + ".json")).exists() and not (dest / (sid(5) + ".json")).exists())
    ext = by_full["othercli:abc"]
    tpath, rpath = Path(ext["transcript"]), Path(ext["dst_path"])
    lines = [json.loads(x) for x in tpath.read_text(encoding="utf-8").splitlines()]
    check("변환 대화 기록: 안내 1줄 + 메시지 2줄", len(lines) == 3 and lines[0].get("isMeta") is True, len(lines))
    check("변환 대화 기록: 앞 메시지로 이어짐", all(lines[i]["parentUuid"] == lines[i - 1]["uuid"] for i in (1, 2)))
    rec = json.loads(rpath.read_text(encoding="utf-8"))
    check("변환 목록 파일: 제목·대화 id", rec["title"] == "[Othercli] 다른 CLI 세션" and rec["cliSessionId"] == tpath.stem, rec)
    backups = sorted((cfg / "session-sync" / "backups").glob("*.zip"))
    check("백업 zip 생성", len(backups) == 1)
    st = json.loads((cfg / "session-sync" / "state.json").read_text(encoding="utf-8"))
    check("뺀 세션은 반영되지 않음", "othercli:skipme" not in st["imports"] and "othercli:abc" in st["imports"], st)
    code, out, err = run("verify")
    check("반영 뒤 verify 종료 코드 0(파일 정상)", code == 0 and "파일 이상" not in out, out + err)

    print("4. 다시 돌리면 바뀌는 것이 없다")
    again = {k: v["action"] for k, v in scan().items()}
    check("반영할 것 0개", not any(a in ("add", "update") for a in again.values()), again)

    print("5. 원본에 대화가 늘면 갱신")
    neutral(4)
    os.utime(inbox / "s.json", (2000000000, 2000000000))
    it = scan()["othercli:abc"]
    check("손대지 않은 기록은 다시 쓴다", it["action"] == "update" and it.get("mode") == "rewrite", it)
    run("apply")
    lines = tpath.read_text(encoding="utf-8").splitlines()
    check("다시 쓴 뒤 5줄", len(lines) == 5, len(lines))

    print("6. Claude 에서 이어 쓴 기록에는 뒤에 붙인다")
    with open(tpath, "a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "user", "uuid": "11111111-1111-4111-8111-111111111111", "parentUuid": None,
                            "message": {"role": "user", "content": "Claude 에서 이어 쓴 말"}}) + "\n")
    neutral(6)
    os.utime(inbox / "s.json", (2000000100, 2000000100))
    it = scan()["othercli:abc"]
    check("이어 쓴 기록은 덧붙이기", it["action"] == "update" and it.get("mode") == "append", it)
    run("apply")
    rows = [json.loads(x) for x in tpath.read_text(encoding="utf-8").splitlines()]
    check("덧붙인 뒤 9줄(기존 6 + 안내 1 + 새 메시지 2)", len(rows) == 9, len(rows))
    check("덧붙인 첫 줄이 이어 쓴 말에 이어짐", rows[6]["parentUuid"] == "11111111-1111-4111-8111-111111111111", rows[6])
    check("이어 쓴 말이 남아 있음", rows[5]["message"]["content"] == "Claude 에서 이어 쓴 말")

    print("7. 넣은 뒤 지운 세션은 다시 넣지 않는다")
    rpath.unlink()
    it = scan()["othercli:abc"]
    check("제외로 판정", it["action"] == "skip", it)

    print("8. 뺀 세션 되돌리기")
    code, out, err = run("exclude", "--only", "skipme", "--undo")
    check("exclude --undo 종료 코드 0", code == 0, out + err)
    it = scan()["othercli:skipme"]
    check("되돌린 뒤 다시 추가로 판정", it["action"] == "add", it)

    print("9. 되돌리기")
    code, out, err = run("restore", "--backup", str(backups[0]))
    check("restore 종료 코드 0", code == 0, out + err)
    r1 = json.loads((dest / (sid(1) + ".json")).read_text(encoding="utf-8"))
    check("1번이 옛값으로 돌아옴", r1["lastActivityAt"] == d1["lastActivityAt"] and r1["title"] == d1["title"], r1)
    check("3번 추가가 취소됨", not (dest / (sid(3) + ".json")).exists())
    check("변환 대화 기록이 지워짐", not tpath.exists())

    if FAILS:
        print("\n실패 %d개: %s (임시 폴더를 남긴다: %s)" % (len(FAILS), ", ".join(FAILS), tmp))
        return 1
    shutil.rmtree(tmp, ignore_errors=True)
    print("\n전부 통과")
    return 0


if __name__ == "__main__":
    sys.exit(main())
