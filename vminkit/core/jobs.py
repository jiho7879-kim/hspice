"""PrimeSim(LSF) job 관리: 제출 기록, 상태 확인, 완료 판정, 끝난 job 의 부산물 삭제.

sramsim 의 runner.py 방식을 덱 폴더(한 폴더에 덱 수천 개) 구조에 맞춘 것이다.

상태 판정 순서
  1. LSF 에 살아 있으면(PEND/RUN/SUSP/UNKWN ...) active. 결과 파일이 보여도 아직 끝난 것이 아니다.
  2. 결과 파일의 내용이 완전하면 done. MC 는 avg/std 요약 행이 있거나 표본 수가 덱의 monte 값 이상,
     fixed 는 데이터가 1행 이상. 빈 파일·중간에 잘린 파일은 결과로 치지 않는다.
     단, 제출한 뒤 덱 내용이 바뀌었으면 changed (옛 결과라 다시 돌려야 함).
  3. 결과가 없는데 job 이 끝났거나(EXIT/DONE) LSF 가 그런 job 이 없다고 하면 failed.
  4. bjobs 가 답을 못 하거나 JOBID 를 모르면 unknown (두 번 내지 않도록 자동으로 다시 내지 않음).
  5. 제출한 적이 없으면 new.

기록은 덱 폴더의 .vminkit_jobs.jsonl (한 줄 = 덱 하나의 변경, 뒤의 줄이 앞을 덮어씀).
예전 기록 .vminkit_submitted 도 읽는다.
"""
from __future__ import annotations

import getpass
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

RECORD = ".vminkit_jobs.jsonl"
LEGACY = ".vminkit_submitted"
STALE = ".stale"                      # 다시 제출할 때 옛 결과에 붙이는 이름
STATES = ("done", "active", "failed", "changed", "unknown", "new")

DEFAULT_QUEUE = "pss_short"
DEFAULT_STATUS = 'bjobs -a -u {user} -q {queue} -noheader -o "jobid stat"'
FALLBACK_STATUS = "bjobs -a -q {queue}"          # -o 옵션이 없는 옛 LSF
JOBID_RES = (r"Job\s*<\s*(\d+)(?:\[[^>]*\])?\s*>", r"\bjob(?:\s*id)?\s*[:=]\s*(\d+)\b")
ENDED = {"DONE", "EXIT", "ZOMBI"}
VISIBLE_SEC = 120                     # 제출 직후 bjobs 에 아직 안 보일 수 있는 시간
QUIET_SEC = 600                       # LSF 로 종료를 확인 못 한 job 은 파일이 이만큼 조용해야 정리

MEASURE_RE = re.compile(r"\.m[dtsa]\d+$", re.IGNORECASE)
KEEP_RE = re.compile(r"\.m[dtsa]\d*(\.|$)", re.IGNORECASE)
KEEP_EXT = {".in", ".sp", ".spi", ".cir", ".inc", ".param", ".lib", ".tpl", ".ini", ".json", ".jsonl", ".yaml",
            ".yml", ".csv", ".txt", ".md", ".png", ".pdf", ".xlsx", ".npz", ".pkl", ".py", ".sh"}
JUNK_DIR_RE = re.compile(r"\.(pv\w*|valog|ic)$", re.IGNORECASE)
SHARED_JUNK = ("*.pvadir", "*.pvdir", "*.elog", "fp.log", "*.fp.log", "ic", "valog", "*.valog")
SEP = "._-@#"
JOB_LOG_EXT = {".out", ".log", ".err", ".elog"}


# ---------------------------------------------------------------------------
# LSF
# ---------------------------------------------------------------------------
def parse_job_ids(text: str, regex: Optional[str] = None) -> List[str]:
    out: List[str] = []
    for r in ((regex,) if regex else ()) + JOBID_RES:
        for m in re.finditer(r, text or "", re.IGNORECASE):
            j = m.group(1)
            if j not in out:
                out.append(j)
    return out


def parse_bjobs(text: str) -> Dict[str, Set[str]]:
    """{JOBID: {STAT}}. 'jobid stat' 두 열 출력과 기본 bjobs 표를 모두 읽는다."""
    jobs: Dict[str, Set[str]] = {}
    col = None
    for line in (text or "").splitlines():
        t = line.split()
        if not t:
            continue
        if t[0].upper() == "JOBID":
            up = [x.upper() for x in t]
            col = up.index("STAT") if "STAT" in up else None
            continue
        base = t[0].split("[", 1)[0]
        if not base.isdigit():
            continue
        i = col if col is not None else (1 if len(t) == 2 else 2)
        if len(t) > i:
            jobs.setdefault(base, set()).add(t[i].upper())
    return jobs


def _call(cmd: List[str]) -> Optional[Tuple[int, str]]:
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True,
                           timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.returncode, r.stdout or ""


def _no_jobs(text: str) -> bool:
    return bool(re.search(r"\bNo\b.*\bjobs?\b.*\bfound\b", text, re.IGNORECASE))


def query_jobs(sc: Dict[str, Any], note: Optional[List[str]] = None) -> Optional[Dict[str, Set[str]]]:
    """큐의 내 job 전체 상태. bjobs 를 쓸 수 없거나 LSF 가 답을 못 하면 None (note 에 실제 출력을 남긴다)."""
    kw = {"queue": sc.get("queue") or DEFAULT_QUEUE, "user": sc.get("user") or getpass.getuser()}
    cmds = [sc["status_command"]] if sc.get("status_command") else [DEFAULT_STATUS, FALLBACK_STATUS]
    for c in cmds:
        cmd = c.format(**kw)
        r = _call(shlex.split(cmd))
        if r is None:
            if note is not None:
                note.append(f"{cmd} → 실행할 수 없음 (PATH 에 없거나 120초 안에 답이 없음)")
            continue
        jobs = parse_bjobs(r[1])
        if jobs or _no_jobs(r[1]) or (r[0] == 0 and not r[1].strip()):
            return jobs
        if note is not None:
            note.append(f"{cmd} → {r[1].strip()[-200:]}")
    return None


def live_stat(states: Set[str]) -> str:
    """살아 있는 job 의 대표 상태 하나 (job 배열처럼 여러 개면 RUN 우선)."""
    live = states - ENDED
    return next((s for s in ("RUN", "PEND") if s in live), min(live) if live else "")


def tally(jobs: Iterable[Set[str]]) -> Dict[str, int]:
    """{STAT: job 수}. RUN, PEND 순서로 먼저."""
    c = Counter(live_stat(s) or ("EXIT" if s & {"EXIT", "ZOMBI"} else "DONE") for s in jobs if s)
    return dict(sorted(c.items(), key=lambda kv: (["RUN", "PEND"] + [kv[0]]).index(kv[0]) * 9 + (kv[0] in ENDED)))


def query_ids(ids: List[str]) -> Dict[str, Optional[Set[str]]]:
    """JOBID 로 직접 조회 (큐가 달라도 보임). 없는 job 은 빈 set, 답을 못 받으면 None.
    'not found' 라고 답한 것만 없는 job 으로 본다. LSF 가 잠시 안 될 때 도는 job 을 또 내지 않기 위해서다."""
    out: Dict[str, Optional[Set[str]]] = {}
    for k in range(0, len(ids), 200):
        part = ids[k:k + 200]
        found: Dict[str, Set[str]] = {}
        gone: Set[str] = set()
        for opt in (["-noheader", "-o", "jobid stat"], []):
            r = _call(["bjobs", "-a"] + opt + part)
            if r is None:
                break
            found = parse_bjobs(r[1])
            gone = set(re.findall(r"Job\s*<(\d+)(?:\[[^>]*\])?>\s*(?:is\s+)?not\s+found", r[1], re.IGNORECASE))
            if found or gone:
                break
        for j in part:
            out[j] = found[j] if j in found else (set() if j in gone else None)
        if not found and not gone:         # LSF 가 답을 못 함: 나머지도 물어볼 필요 없음
            for j in ids[k:]:
                out[j] = None
            break
    return out


# ---------------------------------------------------------------------------
# 결과 파일 내용 검사
# ---------------------------------------------------------------------------
def read_measure(path: Path) -> Tuple[int, bool, bool]:
    """→ (데이터 행 수, 마지막 줄까지 온전한가, avg/std 요약 행이 있는가)."""
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return 0, False, False
    tail = text[-4096:].lower()
    summary = bool(re.search(r"\b(avg|mean)\b", tail) and re.search(r"\b(std|stddev|sigma)\b", tail))
    ncol = nval = 0
    for ln in text.splitlines():
        if not ln.strip() or ln.lstrip()[0] in "$.*":
            continue
        t = ln.split()
        if nval == 0:                       # 앞쪽의 글자 = 열 이름 (여러 줄일 수 있음)
            i = 0
            while i < len(t) and not _num(t[i]):
                i += 1
            ncol += i
            nval += len(t) - i
        else:
            nval += len(t)                  # 'failed' 같은 표본도 한 칸으로 센다
    if not ncol:
        return 0, False, summary
    return nval // ncol, nval % ncol == 0 and text.endswith("\n"), summary


def _num(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


def deck_monte(text: str) -> int:
    """덱의 'sweep monte=N' 의 N. MC 가 아니면 1, 숫자를 못 찾으면 0."""
    text = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("*"))
    m = re.search(r"\bmonte\s*=\s*['\"(]*\s*([\w.+-]+)", text, re.IGNORECASE)
    if not m:
        return 1
    v = m.group(1)
    if not _num(v):
        p = re.search(r"\b" + re.escape(v) + r"\s*=\s*['\"(]*\s*([\d.]+(?:e\+?\d+)?)", text, re.IGNORECASE)
        if not p:
            return 0
        v = p.group(1)
    return int(float(v))


# ---------------------------------------------------------------------------
# 덱 폴더
# ---------------------------------------------------------------------------
class Folder:
    """덱 폴더 하나. 파일 목록은 한 번만 읽어서 덱마다 나눈다 (덱마다 glob 하면 덱 수의 제곱으로 느려짐)."""

    def __init__(self, path: Path, pattern: str, result: Optional[Dict[str, Any]]):
        self.path = path
        self.pattern = pattern
        self.result = result or {}
        self.rec: Dict[str, Dict[str, Any]] = {}
        self._sha: Dict[Tuple[str, int, int], Tuple[str, int]] = {}
        self._lock = threading.Lock()
        self._load()
        self.scan()

    def _load(self) -> None:
        self._pos = 0
        try:
            for line in (self.path / LEGACY).read_text(encoding="utf-8").splitlines():
                t = line.split()
                if t:
                    self.rec[t[0]] = {"ids": t[1:2], "sub": True}
        except OSError:
            pass
        self.reload()

    def reload(self) -> None:
        """기록에서 지난번 이후에 붙은 줄만 읽는다 (다른 터미널에서 다시 제출한 덱을 알기 위해)."""
        try:
            with open(self.path / RECORD, "rb") as f:
                f.seek(self._pos)
                b = f.read()
            b = b[:b.rfind(b"\n") + 1]              # 쓰는 중인 마지막 줄은 다음에
            self._pos += len(b)
            for line in b.decode("utf-8", "replace").splitlines():
                try:
                    d = json.loads(line)
                    self.rec.setdefault(d.pop("deck"), {}).update(d)
                except (ValueError, KeyError, AttributeError):
                    continue                # 쓰다가 끊긴 줄
        except OSError:
            pass

    def save(self, deck: str, **kv: Any) -> bool:
        with self._lock:
            self.rec.setdefault(deck, {}).update(kv)
            try:
                with open(self.path / RECORD, "a", encoding="utf-8") as f:
                    f.write(json.dumps(dict(kv, deck=deck), ensure_ascii=False) + "\n")
                return True
            except OSError:
                return False

    def scan(self) -> None:
        with os.scandir(self.path) as it:
            self.entries = {e.name: e for e in it}
        self.decks = sorted(self.path / n for n in self.entries if fnmatchcase(n, self.pattern))
        stems = {p.stem: p.name for p in self.decks}
        by_id = {j: n for n, r in self.rec.items() for j in r.get("ids") or []}
        self.files: Dict[str, List[str]] = {p.name: [] for p in self.decks}
        self.shared: List[str] = []
        self.orphans: List[str] = []                 # 어느 덱 것인지 모르는 파일 (지우지 않음)
        for n in self.entries:
            if n in self.files:
                continue
            # 주인 = 파일 이름 앞부분과 정확히 같은 덱 이름. 바로 뒤가 구분 글자여야 하므로 TT-1 이 TT-10 의 파일을 갖지
            # 않고, A 와 A_B 가 같이 있으면 긴 쪽이 주인이다. 앞의 점(숨김 파일)은 빼고 본다
            m = n.lstrip(".")
            owner = next((stems[m[:i]] for i in range(len(m) - 1, 0, -1) if m[i] in SEP and m[:i] in stems), None)
            if owner is None and (os.path.splitext(n)[1].lower() in JOB_LOG_EXT or JUNK_DIR_RE.search(n)):
                owner = self._inside(m, stems)          # run_<덱 이름>.log 처럼 앞에 다른 말이 붙은 로그
            if owner is None and os.path.splitext(n)[1].lower() in JOB_LOG_EXT:
                owner = next((by_id[j] for j in re.findall(r"\d+", n) if j in by_id), None)
            if owner in self.files:
                self.files[owner].append(n)
            elif any(fnmatchcase(n, g) for g in SHARED_JUNK):
                self.shared.append(n)
            else:
                self.orphans.append(n)

    @staticmethod
    def _inside(n: str, stems: Dict[str, str]) -> Optional[str]:
        cut = [i for i, c in enumerate(n) if c in SEP]
        best = max((n[i + 1:j] for i in cut for j in cut if j > i + 1 and n[i + 1:j] in stems), key=len, default=None)
        return stems[best] if best else None

    def _stat(self, name: str) -> Optional[Tuple[int, int]]:
        try:
            s = os.stat(self.path / name)
            return s.st_size, s.st_mtime_ns
        except OSError:
            return None

    def deck_key(self, deck: str) -> Tuple[str, int]:
        """→ (덱 내용 해시, monte 수)."""
        st = self._stat(deck)
        r = self.rec.get(deck, {})
        if st and r.get("sha") and r.get("dstat") == list(st):
            return r["sha"], r.get("need", 0)
        k = (deck,) + (st or (0, 0))
        if k not in self._sha:
            b = (self.path / deck).read_bytes()
            self._sha[k] = hashlib.sha1(b).hexdigest(), deck_monte(b.decode("utf-8", "replace"))
        return self._sha[k]

    def measures(self, deck: str) -> List[str]:
        return [n for n in self.files.get(deck, []) if MEASURE_RE.search(n)]

    def check(self, deck: str) -> List[Dict[str, Any]]:
        """덱의 결과 파일마다 {name, mtime, rows, clean, summary}. 크기·시각이 같으면 저장해 둔 값을 쓴다."""
        old = self.rec.get(deck, {}).get("res") or {}
        new, out = {}, []
        for n in self.measures(deck):
            st = self._stat(n)
            if st is None:
                continue
            c = old.get(n)
            if not c or c[:2] != list(st):
                c = list(st) + list(read_measure(self.path / n))
            new[n] = c
            out.append({"name": n, "mtime": c[1], "rows": c[2], "clean": c[3], "summary": c[4]})
        if new and new != old:
            self.save(deck, res=new)
        return out

    def patterns(self) -> List[str]:
        r = self.result
        keys = ("left_pattern", "right_pattern") if r.get("type") == "min_left_right" else ("pattern",)
        return [r[k] for k in keys if r.get(k)]


def _glob_escape(s: str) -> str:
    return re.sub(r"([\[\]*?])", r"[\1]", s)


class Tracker:
    """여러 덱 폴더의 상태를 확인하고 정리한다. 기다리는 동안 같은 객체를 계속 쓰면 끝난 덱은 다시 읽지 않는다."""

    def __init__(self, dirs: Iterable[Path], pattern: str, sc: Optional[Dict[str, Any]] = None,
                 results: Optional[Dict[str, Dict[str, Any]]] = None):
        self.sc = sc or {}
        res = results or {}
        dirs = list(dirs)
        self._args = (dirs, pattern, sc, results)
        self.keep = [p.format(stem="*") for r in res.values()
                     for k, p in r.items() if k.endswith("pattern") and not k.startswith("_") and p]
        cl = self.sc.get("cleanup")
        if isinstance(cl, dict):
            self.keep += list(cl.get("keep") or [])
            self.clean_on = bool(cl.get("enabled", True))
        else:
            self.clean_on = cl is not False
        self.missing = [Path(d) for d in dirs if not Path(d).is_dir()]
        uniq: Dict[str, Path] = {}
        for d in dirs:
            if Path(d).is_dir():
                uniq.setdefault(str(Path(d).resolve()), Path(d))
        self.folders = [Folder(d, pattern, res.get(k)) for k, d in uniq.items()]
        self._gone: Set[str] = set()
        self._cleaned: Dict[Path, Any] = {}          # 종료를 확인한 덱 → 그때의 제출 시각
        self._over: Set[Path] = set()                # JOBID 직접 조회로 종료를 확인한 덱
        self.unsettled = 0                           # 끝난 것이 확실하지 않아 아직 정리하지 못한 덱 수
        self.freed = [0, 0]                          # 지운 개수, 바이트
        self.odd_dirs: Set[str] = set()
        self.errors: Dict[str, str] = {}             # 지우지 못한 파일 → 이유

    def reopen(self) -> "Tracker":
        """같은 폴더를 디스크의 기록부터 새로 읽은 Tracker."""
        t = Tracker(*self._args)
        t.clean_on = self.clean_on
        return t

    # -- 상태 ---------------------------------------------------------------
    def classify(self) -> Dict[str, Any]:
        self.notes: List[str] = []
        asked = any(r.get("ids") for f in self.folders for r in f.rec.values())
        jobs = query_jobs(self.sc, self.notes) if asked else {}
        self._jobs = jobs
        stat: Dict[Path, str] = {}                  # active 덱의 LSF 상태
        out: Dict[str, Any] = {k: [] for k in STATES}
        out["bjobs"] = jobs is not None
        out["old_result"] = []                      # 결과보다 덱이 나중에 저장됐는데 제출 기록이 없어 판단 불가
        now = time.time()
        ask: List[Tuple[Folder, Path, List[str]]] = []
        self.state: Dict[Path, str] = {}
        for f in self.folders:
            f.reload()
            f.scan()
            wait_ids = {}
            left = []
            for p in f.decks:
                if p in self._cleaned:
                    if self._cleaned[p] == f.rec.get(p.name, {}).get("t") and f.measures(p.name):
                        self.state[p] = "done"
                        continue
                    del self._cleaned[p]            # 다른 터미널에서 다시 제출했거나 결과가 없어짐
                r = f.rec.get(p.name, {})
                st = [(jobs or {}).get(j) for j in r.get("ids") or []]
                if any(s and s - ENDED for s in st):
                    self.state[p] = "active"
                    stat[p] = live_stat(set().union(*(s for s in st if s)))
                elif jobs is not None and any(s is None for s in st) and now - r.get("t", 0) < VISIBLE_SEC:
                    self.state[p] = "active"
                    stat[p] = "제출 직후"
                else:
                    left.append(p)
                    wait_ids[p] = [j for j, s in zip(r.get("ids") or [], st) if s is None]
            with ThreadPoolExecutor(8) as ex:
                info = dict(zip(left, ex.map(lambda p: (f.deck_key(p.name), f.check(p.name)), left)))
            short = self._short_need(f, info)
            for p in left:
                (sha, need), res = info[p]
                r = f.rec.get(p.name, {})
                if self._complete(f, p, res, short if 0 < short < need else need):
                    if r.get("sha") and r["sha"] != sha:
                        self.state[p] = "changed"
                        continue
                    self.state[p] = "done"
                    if wait_ids[p] and now - max(x["mtime"] for x in res) / 1e9 < QUIET_SEC:
                        ask.append((f, p, wait_ids[p]))     # 다른 큐에서 아직 도는 중일 수 있음
                    if not r.get("sha"):
                        ds = f._stat(p.name)
                        if ds and ds[1] <= max(x["mtime"] for x in res):
                            f.save(p.name, sha=sha, need=need, dstat=list(ds))
                        else:
                            out["old_result"].append(p)
                elif not r.get("sub"):
                    self.state[p] = "changed" if r.get("sha") and r["sha"] != sha else "new"
                elif not r.get("ids"):
                    self.state[p] = "unknown"
                elif wait_ids[p]:
                    ask.append((f, p, wait_ids[p]))
                else:
                    self.state[p] = "failed"
        ids = sorted({j for _, _, js in ask for j in js} - self._gone)
        ans = query_ids(ids) if ids else {}
        self._gone |= {j for j, s in ans.items() if s is not None and not s - ENDED}
        for _, p, js in ask:
            s = [set() if j in self._gone else ans.get(j) for j in js]
            live = set().union(*(x for x in s if x))
            unsure = any(x is None for x in s)
            if self.state.get(p) == "done" and not live - ENDED:
                if not unsure:
                    self._over.add(p)
                continue
            self.state[p] = "active" if live - ENDED else "unknown" if unsure else "failed"
            if live - ENDED:
                stat[p] = live_stat(live)
        for f in self.folders:
            for p in f.decks:
                out[self.state[p]].append(p)
        out["stat"] = tally({v} for v in stat.values())
        out["queue"] = tally((jobs or {}).values()) if asked else None
        self.mine = {j for f in self.folders for p in f.decks for j in f.rec.get(p.name, {}).get("ids") or []}
        out["others"] = sum(1 for j, s in (jobs or {}).items() if j not in self.mine and s - ENDED)
        out["notes"] = self.notes
        return out

    @staticmethod
    def _short_need(f: Folder, info: Dict[Path, Any]) -> int:
        """온전한 결과 대부분이 덱의 monte 값보다 적은 같은 행 수면 그 행 수를 기준으로 쓴다
        (template 의 monte 표기가 실제 표본 수와 다른 경우. 다 끝난 결과를 전부 다시 돌리지 않기 위해)."""
        rows = [x["rows"] for _, res in info.values() for x in res if x["rows"] > 0]
        clean = Counter(x["rows"] for _, res in info.values() for x in res if x["clean"] and x["rows"] > 0)
        if not clean:
            return 0
        top = max(clean)
        return top if clean[top] >= 5 and clean[top] * 2 >= len(rows) and top == max(rows) else 0

    @staticmethod
    def _complete(f: Folder, p: Path, res: List[Dict[str, Any]], need: int) -> bool:
        good = [x["name"] for x in res if x["rows"] > 0 and (x["summary"] or x["rows"] >= max(1, need))]
        pats = [q.format(stem=_glob_escape(p.stem)) for q in f.patterns()]
        hit = [[x["name"] for x in res if fnmatchcase(x["name"], q)] for q in pats]
        if pats and any(hit):                       # 설정의 결과 파일(좌/우 두 개면 둘 다)이 완전해야 끝
            return all(any(n in good for n in h) for h in hit)
        return bool(good)

    # -- 제출 준비 -----------------------------------------------------------
    def folder_of(self, p: Path) -> Folder:
        return next(f for f in self.folders if f.path == p.parent)

    def set_aside(self, p: Path) -> List[Tuple[Path, Path]]:
        """다시 제출하기 전에 옛 결과의 이름을 바꿔 새 job 의 결과로 오인하지 않게 한다."""
        f = self.folder_of(p)
        moved = []
        for n in f.measures(p.name):
            a, b = f.path / n, f.path / (n + STALE)
            if a.exists():
                os.replace(a, b)
                moved.append((a, b))
        self._cleaned.pop(p, None)
        self._over.discard(p)
        return moved

    def record_submit(self, p: Path, ids: List[str]) -> bool:
        f = self.folder_of(p)
        self._gone -= set(ids)
        # JOBID 없이 결과가 바로 있으면 primesim_sub 가 끝까지 기다렸다 돌아온 것 = job 은 이미 끝남
        pats = [q.format(stem=p.stem) for q in f.patterns()] + [p.stem + ".md0", p.stem + ".mt0"]
        sync = not ids and any((f.path / q).exists() for q in pats)
        return f.save(p.name, ids=ids, sub=True, sync=sync, t=time.time(), res={}, **self.key_fields(p))

    def key_fields(self, p: Path) -> Dict[str, Any]:
        f = self.folder_of(p)
        sha, need = f.deck_key(p.name)
        return {"sha": sha, "need": need, "dstat": list(f._stat(p.name) or (0, 0))}

    # -- 부산물 정리 ---------------------------------------------------------
    def clean(self, dry: bool = False) -> Tuple[int, int, List[str]]:
        """classify 직후에 부른다. done 인 덱의 부산물만 지운다. → (개수, 바이트, 이름 예시)."""
        n = size = 0
        ex: List[str] = []
        now = time.time()
        self.unsettled = 0
        for f in self.folders:
            states = [self.state.get(p) for p in f.decks]
            for p in f.decks:
                if self.state.get(p) != "done":
                    continue
                r = f.rec.get(p.name, {})
                ids = r.get("ids") or []
                # 이미 정리한 덱도 매번 다시 본다: 로그가 job 이 끝난 뒤에 써지거나 네트워크 폴더에 늦게 보일 수 있다
                over = (p in self._cleaned or p in self._over or bool(r.get("sync"))
                        or bool(ids) and all(j in (self._jobs or {}) for j in ids))     # DONE/EXIT 를 확인함
                files = f.files[p.name]
                if not over:
                    ts = [s[1] for s in map(f._stat, files) if s]
                    if ts and now - max(ts) / 1e9 < QUIET_SEC:
                        self.unsettled += 1
                        continue
                for name in files:
                    if self._junk(f, p, name):
                        k, s = self._remove(f.path / name, dry)
                        n, size = n + k, size + s
                        if k and len(ex) < 8:
                            ex.append(name)
                if not dry:
                    self._cleaned[p] = r.get("t")
            # 덱 이름이 안 붙은 공용 부산물은 이 폴더에서 도는 job 이 없을 때만
            if "done" in states and not {"active", "unknown"} & set(states):
                for name in f.shared:
                    if not self._kept(name):
                        k, s = self._remove(f.path / name, dry)
                        n, size = n + k, size + s
                        if k and len(ex) < 8:
                            ex.append(name)
        if not dry:
            self.freed[0] += n
            self.freed[1] += size
        return n, size, ex

    def _kept(self, name: str) -> bool:
        return any(fnmatchcase(name, g) for g in self.keep)

    def _junk(self, f: Folder, p: Path, name: str) -> bool:
        if self._kept(name):
            return False
        if name.endswith(STALE):                    # 새 결과가 완전하므로 옛 결과는 필요 없음
            return MEASURE_RE.search(name[:-len(STALE)]) is not None
        if KEEP_RE.search(name) or os.path.splitext(name)[1].lower() in KEEP_EXT:
            return False
        e = f.entries.get(name)
        if e is not None and e.is_dir(follow_symlinks=False) and not JUNK_DIR_RE.search(name):
            self.odd_dirs.add(str(f.path / name))   # 정체를 모르는 폴더는 건드리지 않는다
            return False
        return True

    def report(self) -> List[Tuple[str, str, int, int]]:
        """classify 직후: 폴더의 모든 파일을 (처리, 이름 형태, 개수, 바이트)로 묶는다. 지워지지 않는 이유를 보기 위한 것."""
        why = {"active": "안 지움: job 대기/실행 중", "failed": "안 지움: 실패한 덱 (원인 확인용)",
               "unknown": "안 지움: job 상태 모름", "changed": "안 지움: 덱이 바뀌어 다시 돌려야 함", "new": "안 지움: 미제출"}
        g: Dict[Tuple[str, str], List[int]] = {}
        for f in self.folders:
            busy = {"active", "unknown"} & {self.state.get(p) for p in f.decks}

            def add(kind: str, name: str, stem: str = "", f: Folder = f) -> None:
                e = f.entries[name]
                shape = re.sub(r"\d+", "#", name.replace(stem, "{덱}", 1) if stem else name)
                try:
                    d = e.is_dir(follow_symlinks=False)
                    size = 0 if d else e.stat(follow_symlinks=False).st_size
                except OSError:
                    return
                c = g.setdefault((kind, shape + ("/" if d else "")), [0, 0])
                c[0] += 1
                c[1] += size
            for p in f.decks:
                add("남김: 입력", p.name, p.stem)
                st = self.state.get(p, "new")
                for n in f.files[p.name]:
                    if n.endswith(STALE) or self._junk(f, p, n):
                        add("지움" if st == "done" else why[st], n, p.stem)
                    else:
                        odd = str(f.path / n) in self.odd_dirs
                        add("안 지움: 종류를 모르는 폴더" if odd else "남김: 결과·입력", n, p.stem)
            for n in f.shared:
                add("안 지움: 공용 파일, 도는 job 있음" if busy else "지움", n)
            for n in f.orphans:
                add("안 지움: 어느 덱 것인지 모름", n)
        return sorted(((k, s, c[0], c[1]) for (k, s), c in g.items()), key=lambda x: (x[0], -x[2]))

    def _remove(self, p: Path, dry: bool) -> Tuple[int, int]:
        try:
            if p.is_dir() and not p.is_symlink():
                size = 0
                for root, _, names in os.walk(p):
                    for x in names:
                        if MEASURE_RE.search(x):
                            return 0, 0             # 결과가 들어 있는 폴더는 남긴다
                        size += os.lstat(os.path.join(root, x)).st_size
                if not dry:
                    shutil.rmtree(p)
            else:
                size = os.lstat(p).st_size
                if not dry:
                    p.unlink()
            self.errors.pop(p.name, None)
            return 1, size
        except FileNotFoundError:
            return 0, 0
        except OSError as e:                        # 권한 없음, 아직 열려 있음 등: 다음 확인 때 다시 시도한다
            self.errors[p.name] = e.strerror or str(e)
            return 0, 0


class Group:
    """설정이 다른 Tracker 여러 개(cell 마다 하나)를 하나처럼 집계하고 정리한다. 무엇을 남길지는 각자의 설정을 따른다."""

    def __init__(self, trackers: List[Tracker]):
        self.trackers = trackers

    clean_on = property(lambda self: any(t.clean_on for t in self.trackers))
    unsettled = property(lambda self: sum(t.unsettled for t in self.trackers))
    freed = property(lambda self: [sum(t.freed[i] for t in self.trackers) for i in (0, 1)])
    odd_dirs = property(lambda self: set().union(*(t.odd_dirs for t in self.trackers)))
    errors = property(lambda self: {k: v for t in self.trackers for k, v in t.errors.items()})

    def classify(self) -> Dict[str, Any]:
        cls = [t.classify() for t in self.trackers]
        out: Dict[str, Any] = {k: [p for c in cls for p in c[k]] for k in STATES + ("old_result",)}
        out["bjobs"] = all(c["bjobs"] for c in cls)
        out["notes"] = [n for c in cls for n in c["notes"]]
        out["stat"] = dict(sum((Counter(c["stat"]) for c in cls), Counter()))
        jobs: Dict[str, Set[str]] = {}
        for t in self.trackers:
            jobs.update(t._jobs or {})
        mine = set().union(*(t.mine for t in self.trackers))
        out["queue"] = tally(jobs.values()) if jobs else None
        out["others"] = sum(1 for j, s in jobs.items() if j not in mine and s - ENDED)
        return out

    def clean(self) -> None:
        for t in self.trackers:
            if t.clean_on:
                t.clean()


def human(n: float) -> str:
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TB"
