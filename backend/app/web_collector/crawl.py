"""サイトの巡回の、リンクの発見と SQLite のキュー（通信はしない）。

- 同じ origin の中だけ。範囲は「指定した場所の下」（path・既定）か「サイト全体」（site）。ページから直接リンクされた PDF は、
  同じ origin なら場所の外でも候補に入れる（資料の置き場が別の所にあることが多いため）。
- くり返す巡回（repeat_hours）は同じ記録のまま新しい回を始める（begin_run）。前に集めたページは消さず、新しい・変わった・
  同じ・無くなった（change）を付ける。

URL の整形は egress の安全検査の代わりではない（接続の直前に egress が必ず検査する）。通信・robots・間隔・上限は crawl_http、
Job との結び付けは crawl_run。DB の場所は呼び出し側（crawl_run）が管理領域に決め、利用者の入力から作らない。

電源断・再起動の扱い: 状態はすべてこの DB にある（キューの行・使った要求数・容量・経過時間）。走っていた行（running）は
再開のとき recover で待ちへ戻す。journal は既定のまま（synchronous=FULL）で、書いた行は電源が落ちても残る。
"""
from __future__ import annotations

import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

MAX_DEPTH = 3
MAX_PAGES = 200
NEW_SHARE = 5                      # くり返しの回で、枠の 1/5 を新しく見つかったページに空ける
MAX_XML_CHARS = 10_000_000         # sitemap は大きい（取り出すのは MAX_PAGES 件まで）
MAX_URL_CHARS = 2048
SCOPES = {"path", "site"}
REPEATS = {0, 24, 168, 720}        # 1 回だけ・毎日・毎週・毎月（時間）
CHANGES = {"new", "changed", "same", "gone"}
DEFAULT_PORTS = frozenset({80, 443})
KINDS = {"page", "map"}
TERMINAL = {"success", "empty", "blocked", "timeout", "security_rejected",
            "http_error", "too_large", "robots_denied", "captcha", "unsupported",
            "login_required", "cancelled", "noindex", "duplicate", "out_of_scope", "needs_js"}
_ASSET = re.compile(r"\.(?:png|jpe?g|gif|webp|avif|svg|ico|bmp|css|js|mjs|map|woff2?|ttf|otf|eot|mp[34]|m4[av]|webm|og[gv]|wav|mov|avi"
                    r"|zip|gz|tgz|bz2|xz|7z|rar|dmg|exe|msi|deb|rpm|apk|iso|bin)$", re.I)
_TRACKING = re.compile(r"utm_[a-z_]+|gclid|fbclid|yclid|msclkid|mc_[ce]id|_ga|_gl", re.I)
# crawl_jobs.state: active（動かす）/ paused（止めた・サイトに止められた）/ finished（終わった・上限）/ cancelled
STATES = {"active", "paused", "finished", "cancelled"}


def _url(value: str, ports: frozenset[int] = DEFAULT_PORTS) -> tuple[str, tuple[str, str, int]]:
    if (not isinstance(value, str) or not value or len(value) > MAX_URL_CHARS
            or "\\" in value or any(ord(c) <= 32 or ord(c) == 127 for c in value)):
        raise ValueError("invalid URL")
    p = urlsplit(value)
    if p.scheme not in ("http", "https") or not p.hostname or p.username is not None or p.password is not None:
        raise ValueError("invalid URL")
    host = p.hostname.encode("idna").decode("ascii").lower()
    default = 443 if p.scheme == "https" else 80
    port = p.port if p.port is not None else default
    if port != default and port not in ports:   # 既定でないポートは、出口の許可（Policy.ports）にあるものだけ
        raise ValueError("non-default port")
    netloc = f"[{host}]" if ":" in host else host
    if port != default:
        netloc += f":{port}"
    normalized = urlunsplit((p.scheme, netloc, p.path or "/", p.query, ""))
    return normalized, (p.scheme, host, port)


def scoped_url(root: str, parent: str, link: str, ports: frozenset[int] = DEFAULT_PORTS) -> str | None:
    """同一 origin のみ。外部 URL・認証情報・非 HTTP・許されないポートは候補にも入れない。
    クエリは保持し、フラグメントだけ除く。DNS は通信直前に egress が検査する。
    """
    try:
        _, scope = _url(root, ports)
        parent, parent_scope = _url(parent, ports)
        if parent_scope != scope or not isinstance(link, str) or not link or link.startswith("#"):
            return None
        if "\\" in link or any(ord(c) <= 32 or ord(c) == 127 for c in link):
            return None
        target, origin = _url(urljoin(parent, link), ports)
        return _untracked(target) if origin == scope else None
    except (ValueError, UnicodeError):
        return None


def _untracked(url: str) -> str:
    """計測用のクエリ（utm_* など）を落とす。同じページを別の URL として何度も取らない。"""
    p = urlsplit(url)
    if not p.query or not _TRACKING.search(p.query):
        return url
    kept = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not _TRACKING.fullmatch(k)]
    return urlunsplit((p.scheme, p.netloc, p.path, urlencode(kept), ""))


def base_path(root: str) -> str:
    """範囲 path の「場所」。入口のページと同じ階層まで（/guide/intro → /guide/）。根の直下の 1 語（/blog）はその下だけ。"""
    path = urlsplit(root).path or "/"
    parent, _, last = path.rpartition("/")
    return f"{path}/" if not parent and last and "." not in last else f"{parent}/"


def in_scope(root: str, url: str, scope: str) -> bool:
    path = urlsplit(url).path or "/"
    if scope != "path" or path.lower().endswith(".pdf"):
        return True
    base = base_path(root)
    return path.startswith(base) or path == base.rstrip("/") or path == (urlsplit(root).path or "/")


def discover_xml(root: str, parent: str, xml: str, ports: frozenset[int] = DEFAULT_PORTS, scope: str = "site") -> list[tuple[str, str]]:
    """Sitemap index / urlset / RSS / Atom の公開リンク候補。DTD/ENTITY は拒否。
    取得した文字列だけを解析し、外部参照や XML の展開を行わない。
    """
    if len(xml) > MAX_XML_CHARS:
        raise ValueError("XML too large")
    upper = xml.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper or "\x00" in xml:
        raise ValueError("unsafe XML")
    try:
        tree = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ValueError("invalid XML") from exc

    def local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1]

    kind = local(tree.tag)
    raw: list[tuple[str, str]] = []
    if kind in ("sitemapindex", "urlset"):
        child = "sitemap" if kind == "sitemapindex" else "url"
        for entry in tree:
            if local(entry.tag) == child:
                raw.extend(((loc.text or "").strip(), "map" if child == "sitemap" else "page")
                           for loc in entry if local(loc.tag) == "loc")
    elif kind == "rss":
        for channel in tree:
            if local(channel.tag) == "channel":
                for item in channel:
                    if local(item.tag) == "item":
                        raw.extend(((n.text or "").strip(), "page") for n in item if local(n.tag) == "link")
    elif kind == "feed":
        for item in tree:
            if local(item.tag) == "entry":
                raw.extend((n.attrib.get("href", ""), "page") for n in item
                           if local(n.tag) == "link" and n.attrib.get("rel", "alternate") == "alternate")
    else:
        raise ValueError("unsupported discovery XML")
    out: dict[tuple[str, str], None] = {}
    for href, target_kind in raw:
        url = scoped_url(root, parent, href, ports)
        if url and (target_kind == "map" or _wanted(root, url, scope)):
            out[(url, target_kind)] = None
        if len(out) >= MAX_PAGES:
            break
    return list(out)


def _wanted(root: str, url: str, scope: str) -> bool:
    """ページの候補に入れるか（範囲の中・画像や書庫などの部品でない）。"""
    return in_scope(root, url, scope) and not _ASSET.search(urlsplit(url).path)


def discover_links(root: str, parent: str, links: Iterable[dict], ports: frozenset[int] = DEFAULT_PORTS,
                   scope: str = "site") -> list[tuple[str, str, str]]:
    """ページの中のリンク → (URL, "page", リンクの文字)。"""
    out: dict[str, str] = {}
    for entry in links:
        url = scoped_url(root, parent, entry.get("url", ""), ports) if isinstance(entry, dict) else None
        if url and _wanted(root, url, scope):
            out.setdefault(url, str(entry.get("text") or "").strip()[:200])
        if len(out) >= MAX_PAGES:
            break
    return [(url, "page", label) for url, label in out.items()]


# 後から足した列（前の版の DB を開いたときに足す）
_ADDED = {
    "crawl_jobs": {"scope": "TEXT NOT NULL DEFAULT 'site'", "repeat_hours": "INTEGER NOT NULL DEFAULT 0", "next_run": "REAL NOT NULL DEFAULT 0",
                   "collection": "TEXT NOT NULL DEFAULT ''", "run_no": "INTEGER NOT NULL DEFAULT 1"},
    "crawl_queue": {"label": "TEXT NOT NULL DEFAULT ''"},
    "crawl_pages": {"kind": "TEXT NOT NULL DEFAULT 'page'", "depth": "INTEGER NOT NULL DEFAULT 0", "bytes": "INTEGER NOT NULL DEFAULT 0",
                    "etag": "TEXT NOT NULL DEFAULT ''", "last_modified": "TEXT NOT NULL DEFAULT ''",
                    "change": "TEXT NOT NULL DEFAULT 'new'", "run_no": "INTEGER NOT NULL DEFAULT 1",
                    "knowledge_ref": "TEXT NOT NULL DEFAULT ''", "imported_sha": "TEXT NOT NULL DEFAULT ''",
                    "imported_to": "TEXT NOT NULL DEFAULT ''"},
}


class CrawlQueue:
    """DB は呼び出し側の管理領域に置く。1 job につき最大 200 候補・深さ 3（job ごとにもっと小さくできる）。
    claim はトランザクションで 1 件だけ確保。recover は停止済みの単一 worker 専用（crawl_run が 1 crawl 1 worker を守る）。
    """

    def __init__(self, path: Path, ports: Iterable[int] = DEFAULT_PORTS):
        self.path = path
        self.ports = frozenset(ports)
        with closing(sqlite3.connect(path, timeout=10)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS crawl_jobs (
                    id TEXT PRIMARY KEY, root TEXT NOT NULL, state TEXT NOT NULL,
                    owner INTEGER, created_at REAL NOT NULL DEFAULT 0, updated_at REAL NOT NULL DEFAULT 0,
                    max_pages INTEGER NOT NULL DEFAULT 200, max_depth INTEGER NOT NULL DEFAULT 3,
                    interval REAL NOT NULL DEFAULT 2, use_sitemap INTEGER NOT NULL DEFAULT 1, seeded INTEGER NOT NULL DEFAULT 0,
                    requests INTEGER NOT NULL DEFAULT 0, bytes INTEGER NOT NULL DEFAULT 0, elapsed REAL NOT NULL DEFAULT 0,
                    blocked_until REAL NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '', job_id TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS crawl_queue (
                    id INTEGER PRIMARY KEY, job_id TEXT NOT NULL, url TEXT NOT NULL,
                    kind TEXT NOT NULL, depth INTEGER NOT NULL, status TEXT NOT NULL,
                    http_status INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(job_id, url, kind),
                    FOREIGN KEY(job_id) REFERENCES crawl_jobs(id)
                );
                CREATE INDEX IF NOT EXISTS crawl_pending ON crawl_queue(job_id, status, depth, id);
                CREATE TABLE IF NOT EXISTS crawl_pages (
                    job_id TEXT NOT NULL, url TEXT NOT NULL, title TEXT NOT NULL, markdown TEXT NOT NULL,
                    sha256 TEXT NOT NULL, http_status INTEGER NOT NULL, fetched_at REAL NOT NULL,
                    PRIMARY KEY(job_id, url),
                    FOREIGN KEY(job_id) REFERENCES crawl_jobs(id)
                );
            """)
            for table, columns in _ADDED.items():
                have = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
                for name, decl in columns.items():
                    if name not in have:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @staticmethod
    def _job(db: sqlite3.Connection, job_id: str):
        job = db.execute("SELECT * FROM crawl_jobs WHERE id=?", (job_id,)).fetchone()
        if job is None:
            raise ValueError("unknown crawl job")
        return job

    def create(self, job_id: str, root: str, *, kind: str = "page", owner: int | None = None,
               max_pages: int = MAX_PAGES, max_depth: int = MAX_DEPTH, interval: float = 2.0,
               use_sitemap: bool = True, scope: str = "site", repeat_hours: int = 0, collection: str = "") -> None:
        root, _ = _url(root, self.ports)
        if not job_id or len(job_id) > 128 or kind not in KINDS or scope not in SCOPES or repeat_hours not in REPEATS:
            raise ValueError("invalid crawl job")
        max_pages, max_depth = max(1, min(int(max_pages), MAX_PAGES)), max(0, min(int(max_depth), MAX_DEPTH))
        interval = max(1.0, min(float(interval), 30.0))
        now = time.time()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO crawl_jobs(id,root,state,owner,created_at,updated_at,max_pages,max_depth,interval,use_sitemap,"
                       "scope,repeat_hours,collection) VALUES (?,?,'active',?,?,?,?,?,?,?,?,?,?)",
                       (job_id, root, owner, now, now, max_pages, max_depth, interval, int(use_sitemap), scope, repeat_hours, collection))
            db.execute("INSERT INTO crawl_queue(job_id,url,kind,depth,status) VALUES (?,?,?,0,'queued')",
                       (job_id, root, kind))

    def begin_run(self, job_id: str) -> None:
        """同じ巡回の次の回を始める。入口と前に集めたページを待ちへ入れ直し、上限の使った分を 0 に戻す（集めた本文は残す）。
        上限いっぱいまで集めたサイトでも新しいページを拾えるよう、枠の一部を空ける。入りきらない分は、長く確かめていないものから順に回る。"""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            job = self._job(db, job_id)
            if job["state"] == "cancelled":
                raise ValueError("job cancelled")
            if job["blocked_until"] > time.time():
                raise ValueError("blocked until later")
            db.execute("DELETE FROM crawl_queue WHERE job_id=?", (job_id,))
            db.execute("INSERT INTO crawl_queue(job_id,url,kind,depth,status) VALUES (?,?,'page',0,'queued')", (job_id, job["root"]))
            db.execute("INSERT OR IGNORE INTO crawl_queue(job_id,url,kind,depth,status,label) "
                       "SELECT job_id,url,'page',depth,'queued',title FROM crawl_pages WHERE job_id=? AND change!='gone' AND url!=? ORDER BY run_no,depth,fetched_at LIMIT ?",
                       (job_id, job["root"], job["max_pages"] - 1 - job["max_pages"] // NEW_SHARE))
            db.execute("UPDATE crawl_jobs SET state='active', seeded=0, requests=0, bytes=0, elapsed=0, note='', blocked_until=0, next_run=0,"
                       " run_no=run_no+1, updated_at=? WHERE id=?", (time.time(), job_id))

    def move_root(self, job_id: str, item_id: int, root: str) -> None:
        """入口が同じサイトの別の書き方（https・www）へ移っていたら、そこを入口にして取り直す。"""
        root, _ = _url(root, self.ports)
        with closing(self._connect()) as db, db:
            db.execute("UPDATE crawl_jobs SET root=? WHERE id=?", (root, job_id))
            db.execute("UPDATE crawl_queue SET url=?, status='queued' WHERE job_id=? AND id=?", (root, job_id, item_id))

    @staticmethod
    def _room(db: sqlite3.Connection, job) -> int:
        """あと何ページ待ちに入れてよいか（sitemap は数えない）。"""
        return job["max_pages"] - db.execute("SELECT count(*) FROM crawl_queue WHERE job_id=? AND kind='page'", (job["id"],)).fetchone()[0]

    def seed(self, job_id: str, urls: Iterable[tuple[str, str]]) -> int:
        """起点の候補（sitemap など。同一 origin のものだけ）を深さ 0 で足す。1 回だけ（seeded を立てる）。"""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            job = self._job(db, job_id)
            if job["seeded"]:
                return 0
            db.execute("UPDATE crawl_jobs SET seeded=1 WHERE id=?", (job_id,))
            if self._room(db, job) <= 0:       # ページがもう足りている。sitemap を読みに行かない
                return 0
            return self._add(db, job, job["root"], 0, urls)

    def enqueue(self, job_id: str, parent_id: int, candidates: Iterable[tuple]) -> int:
        """発見した候補を待ちへ足す。ページの子は深さ +1、sitemap の子は同じ深さ（地図は「たどる段」に数えない）。"""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            job = self._job(db, job_id)
            parent = db.execute("SELECT * FROM crawl_queue WHERE job_id=? AND id=?", (job_id, parent_id)).fetchone()
            if parent is None or parent["status"] not in ("running", "success"):
                raise ValueError("invalid discovery parent")
            depth = parent["depth"] + (0 if parent["kind"] == "map" else 1)
            if job["state"] == "cancelled" or depth > job["max_depth"]:
                return 0
            return self._add(db, job, parent["url"], depth, candidates)

    def _add(self, db: sqlite3.Connection, job, parent_url: str, depth: int, candidates: Iterable[tuple]) -> int:
        """候補は (URL, 種類) か (URL, 種類, リンクの文字)。"""
        room, count, maps = self._room(db, job), 0, 0
        for link, kind, *label in candidates:
            url = scoped_url(job["root"], parent_url, link, self.ports)
            if not url or kind not in KINDS or (kind == "page" and (room <= 0 or not _wanted(job["root"], url, job["scope"]))):
                continue
            if kind == "map" and maps >= 10:
                continue
            added = db.execute("INSERT OR IGNORE INTO crawl_queue(job_id,url,kind,depth,status,label) VALUES (?,?,?,?,'queued',?)",
                               (job["id"], url, kind, depth, label[0] if label else "")).rowcount
            count += added
            if kind == "map":
                maps += added
            else:
                room -= added
        return count

    def claim(self, job_id: str) -> dict | None:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if self._job(db, job_id)["state"] != "active":
                return None
            # 取得してよい件数（max_pages）は「待ちに入った行」の数で守っている（enqueue）。ここは 1 件ずつ確保するだけ
            row = db.execute("SELECT * FROM crawl_queue WHERE job_id=? AND status='queued' ORDER BY depth,id LIMIT 1",
                             (job_id,)).fetchone()
            if row is None:
                return None
            db.execute("UPDATE crawl_queue SET status='running' WHERE id=?", (row["id"],))
            return {**dict(row), "status": "running"}

    def rename(self, job_id: str, item_id: int, url: str) -> bool:
        """転送先の URL に付け替える。転送先がもう候補にあれば False（同じページを 2 度持たない）。"""
        with closing(self._connect()) as db, db:
            try:
                db.execute("UPDATE crawl_queue SET url=? WHERE job_id=? AND id=?", (url, job_id, item_id))
                return True
            except sqlite3.IntegrityError:
                return False

    def finish(self, job_id: str, item_id: int, status: str, *, http_status: int = 0) -> None:
        if status not in TERMINAL:
            raise ValueError("invalid terminal status")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            job = self._job(db, job_id)
            if job["state"] == "cancelled":
                status = "cancelled"
            result = db.execute("UPDATE crawl_queue SET status=?, http_status=? WHERE job_id=? AND id=? AND status='running'",
                                (status, int(http_status), job_id, item_id))
            if result.rowcount != 1:
                raise ValueError("item not running")
            db.execute("UPDATE crawl_jobs SET updated_at=? WHERE id=?", (time.time(), job_id))

    def requeue(self, job_id: str, item_id: int) -> None:
        """上限などで取らなかった行を待ちへ戻す（取得していないので終端にしない）。"""
        with closing(self._connect()) as db, db:
            db.execute("UPDATE crawl_queue SET status='queued' WHERE job_id=? AND id=? AND status='running'", (job_id, item_id))

    # ---- 集めたページ ----

    def page(self, job_id: str, url: str) -> dict | None:
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM crawl_pages WHERE job_id=? AND url=?", (job_id, url)).fetchone()
        return dict(row) if row else None

    def save_page(self, job_id: str, url: str, *, title: str, markdown: str, sha256: str, http_status: int, kind: str = "page",
                  depth: int = 0, bytes_: int = 0, etag: str = "", last_modified: str = "") -> str:
        """集めたページを残す。戻り値は前の回との違い（new / changed / same）か、同じ中身がもうあれば duplicate（残さない）。"""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            job = self._job(db, job_id)
            old = db.execute("SELECT sha256,change,run_no FROM crawl_pages WHERE job_id=? AND url=?", (job_id, url)).fetchone()
            if old is None and db.execute("SELECT 1 FROM crawl_pages WHERE job_id=? AND sha256=? AND kind=? AND change!='gone'",
                                          (job_id, sha256, kind)).fetchone():
                return "duplicate"
            if old is None or old["run_no"] == job["run_no"]:      # 同じ回の取り直し（中断のあと）は、前の判定のまま
                change = old["change"] if old else "new"
            else:
                change = "same" if old["sha256"] == sha256 else "changed"
            db.execute("INSERT INTO crawl_pages(job_id,url,title,markdown,sha256,http_status,fetched_at,kind,depth,bytes,etag,last_modified,change,run_no)"
                       " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(job_id,url) DO UPDATE SET title=excluded.title, markdown=excluded.markdown,"
                       " sha256=excluded.sha256, http_status=excluded.http_status, fetched_at=excluded.fetched_at, kind=excluded.kind, depth=excluded.depth,"
                       " bytes=excluded.bytes, etag=excluded.etag, last_modified=excluded.last_modified, change=excluded.change, run_no=excluded.run_no",
                       (job_id, url, title[:500], markdown, sha256, int(http_status), time.time(), kind, depth, bytes_, etag[:300], last_modified[:100],
                        change, job["run_no"]))
            return change

    def touch_page(self, job_id: str, url: str, change: str) -> None:
        """中身を取り直していないページ（変わっていない＝same、無くなった＝gone）の印だけを付ける。"""
        if change not in CHANGES:
            raise ValueError("invalid change")
        with closing(self._connect()) as db, db:
            db.execute("UPDATE crawl_pages SET change=?, run_no=(SELECT run_no FROM crawl_jobs WHERE id=crawl_pages.job_id) WHERE job_id=? AND url=?",
                       (change, job_id, url))

    def to_import(self, job_id: str, collection: str, urls: Iterable[str] | None = None) -> list[dict]:
        """Knowledge へ入れるページ。urls を渡せばその中だけ（入れ直しも可）、無ければまだ入れていない・変わったものの全部。"""
        with closing(self._connect()) as db:
            self._job(db, job_id)
            if urls is None:
                rows = db.execute("SELECT url,title,kind,sha256 FROM crawl_pages WHERE job_id=? AND change!='gone'"
                                  " AND (imported_sha!=sha256 OR imported_to!=?) ORDER BY depth,fetched_at",
                                  (job_id, collection)).fetchall()
            else:
                wanted = set(urls)
                rows = [r for r in db.execute("SELECT url,title,kind,sha256 FROM crawl_pages WHERE job_id=? ORDER BY depth,fetched_at", (job_id,))
                        if r["url"] in wanted]
        return [dict(r) for r in rows]

    def mark_imported(self, job_id: str, url: str, *, sha256: str, collection: str, ref: str) -> None:
        with closing(self._connect()) as db, db:
            db.execute("UPDATE crawl_pages SET knowledge_ref=?, imported_sha=?, imported_to=? WHERE job_id=? AND url=?",
                       (ref, sha256, collection, job_id, url))

    # ---- 巡回の状態 ----

    def state(self, job_id: str, action: str, *, note: str = "", blocked_until: float = 0.0) -> None:
        target = {"pause": "paused", "resume": "active", "cancel": "cancelled", "finish": "finished"}.get(action)
        if target is None:
            raise ValueError("invalid action")
        now = time.time()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            job = self._job(db, job_id)
            if job["state"] == "cancelled":
                raise ValueError("job cancelled")
            if action == "resume" and job["blocked_until"] > now:
                raise ValueError("blocked until later")
            until = blocked_until if target == "paused" else 0.0
            repeat = job["repeat_hours"] * 3600
            next_run = max(now + repeat, until) if repeat and target in ("paused", "finished") else 0.0
            db.execute("UPDATE crawl_jobs SET state=?, note=?, blocked_until=?, next_run=?, updated_at=? WHERE id=?",
                       (target, note[:300], until, next_run, now, job_id))
            if target == "cancelled":
                db.execute("UPDATE crawl_queue SET status='cancelled' WHERE job_id=? AND status='queued'", (job_id,))

    def configure(self, job_id: str, *, repeat_hours: int | None = None, collection: str | None = None) -> None:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            job = self._job(db, job_id)
            if repeat_hours is not None:
                if repeat_hours not in REPEATS:
                    raise ValueError("invalid repeat")
                if repeat_hours and job["state"] == "cancelled":
                    raise ValueError("job cancelled")
                next_run = max(time.time(), job["updated_at"] + repeat_hours * 3600) if repeat_hours and job["state"] in ("paused", "finished") else 0.0
                db.execute("UPDATE crawl_jobs SET repeat_hours=?, next_run=? WHERE id=?", (repeat_hours, next_run, job_id))
            if collection is not None:
                db.execute("UPDATE crawl_jobs SET collection=? WHERE id=?", (collection, job_id))

    def delete(self, job_id: str) -> None:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._job(db, job_id)
            for table in ("crawl_pages", "crawl_queue"):
                db.execute(f"DELETE FROM {table} WHERE job_id=?", (job_id,))
            db.execute("DELETE FROM crawl_jobs WHERE id=?", (job_id,))

    def due(self, now: float, limit: int = 3) -> list[dict]:
        """くり返しの時刻が来た巡回（自分で止めた・取り消した・動いているものは入らない）。"""
        with closing(self._connect()) as db:
            rows = db.execute("SELECT * FROM crawl_jobs WHERE repeat_hours>0 AND next_run>0 AND next_run<=? AND blocked_until<=?"
                              " AND state IN ('finished','paused') ORDER BY next_run LIMIT ?", (now, now, limit)).fetchall()
        return [dict(r) for r in rows]

    def health(self, now: float) -> dict:
        """診断「Web から集める」用: 件数・時刻を 6 時間過ぎても始まっていないくり返し・サイトに止められたままのくり返し。"""
        with closing(self._connect()) as db:
            total, repeating = db.execute("SELECT count(*), coalesce(sum(repeat_hours>0 AND state!='cancelled'),0) FROM crawl_jobs").fetchone()
            stuck = [r[0] for r in db.execute("SELECT root FROM crawl_jobs WHERE repeat_hours>0 AND next_run>0 AND next_run<? AND blocked_until<=?"
                                              " AND state IN ('finished','paused') ORDER BY next_run", (now - 6 * 3600, now))]
            stopped = [r[0] for r in db.execute("SELECT root FROM crawl_jobs WHERE repeat_hours>0 AND state='paused' AND note!='' ORDER BY updated_at DESC")]
        return {"total": total, "repeating": repeating, "overdue": stuck, "stopped": stopped}

    def recover(self, job_id: str) -> int:
        """前 worker が完全に停止したことを実行側が確認してから呼ぶ。"""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            job = self._job(db, job_id)
            status = "cancelled" if job["state"] == "cancelled" else "queued"
            return db.execute("UPDATE crawl_queue SET status=? WHERE job_id=? AND status='running'",
                              (status, job_id)).rowcount

    def set_usage(self, job_id: str, *, requests: int, bytes_: int, elapsed: float) -> None:
        with closing(self._connect()) as db, db:
            db.execute("UPDATE crawl_jobs SET requests=?, bytes=?, elapsed=?, updated_at=? WHERE id=?",
                       (int(requests), int(bytes_), float(elapsed), time.time(), job_id))

    def set_runner(self, job_id: str, runner_job_id: str) -> None:
        with closing(self._connect()) as db, db:
            db.execute("UPDATE crawl_jobs SET job_id=? WHERE id=?", (runner_job_id, job_id))

    def get(self, job_id: str) -> dict:
        with closing(self._connect()) as db:
            return dict(self._job(db, job_id))

    def list_jobs(self, owner: int | None, limit: int = 30) -> list[dict]:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT * FROM crawl_jobs WHERE owner IS ? ORDER BY created_at DESC LIMIT ?",
                              (owner, max(1, min(limit, 100)))).fetchall()
        return [dict(r) for r in rows]

    def counts(self, job_id: str) -> dict[str, int]:
        with closing(self._connect()) as db:
            self._job(db, job_id)
            return dict(db.execute("SELECT status,count(*) FROM crawl_queue WHERE job_id=? GROUP BY status",
                                   (job_id,)).fetchall())

    def tally(self, job_id: str) -> dict:
        """一覧に出す件数: 取得の状態ごと・集めたページ・PDF・Knowledge に入れた数・前の回との違い。"""
        with closing(self._connect()) as db:
            job = self._job(db, job_id)
            status = dict(db.execute("SELECT status,count(*) FROM crawl_queue WHERE job_id=? AND kind='page' GROUP BY status", (job_id,)).fetchall())
            saved, files, imported, pending = db.execute(
                "SELECT count(*), total(kind='pdf'), total(knowledge_ref!=''), total(imported_sha!=sha256 OR (?!='' AND imported_to!=?))"
                " FROM crawl_pages WHERE job_id=? AND change!='gone'", (job["collection"], job["collection"], job_id)).fetchone()
            changes = dict(db.execute("SELECT change,count(*) FROM crawl_pages WHERE job_id=? AND run_no=? GROUP BY change",
                                      (job_id, job["run_no"])).fetchall())
        return {"counts": status, "saved": saved, "files": int(files), "imported": int(imported), "to_import": int(pending),
                "changes": {k: changes.get(k, 0) for k in ("new", "changed", "same", "gone")}}

    def pages(self, job_id: str, *, text: bool = False, limit: int = 1000) -> list[dict]:
        cols = ("url,title,kind,change,sha256,http_status,fetched_at,bytes,length(markdown) AS chars,knowledge_ref,"
                "imported_sha!='' AND imported_sha!=sha256 AS stale" + (",markdown" if text else ""))
        with closing(self._connect()) as db:
            self._job(db, job_id)
            rows = db.execute(f"SELECT {cols} FROM crawl_pages WHERE job_id=? ORDER BY depth,fetched_at LIMIT ?",
                              (job_id, max(1, min(limit, 1000)))).fetchall()
        return [{**dict(r), "stale": bool(r["stale"])} for r in rows]

    def skipped(self, job_id: str) -> list[dict]:
        """取らなかった・取れなかったページと、その理由の状態。"""
        with closing(self._connect()) as db:
            self._job(db, job_id)
            rows = db.execute("SELECT url,status,http_status FROM crawl_queue WHERE job_id=? AND kind='page'"
                              " AND status NOT IN ('queued','running','success','cancelled') ORDER BY status,id", (job_id,)).fetchall()
        return [dict(r) for r in rows]
