# -*- coding: utf-8 -*-
"""
FlowCue Stage-2 SQLite WAL + FTS5 Local Index Layer (`LocalIndexDB`).

Preserves raw file-per-entity storage (`cards/<id>/card.json`, `-flow/` project folders)
as the human-readable source of truth while accelerating directory scans and sub-millisecond
Chinese/English full-text queries (1-char / 2-char `instr` + >=3-char FTS5 `trigram`).

Every operation uses short-lived context-managed connections with explicit `.close()` so
Windows never holds stray WAL file locks during temp cleanup or project deletion.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import time
from typing import Any, Iterator, Optional


def _norm_root(p: str | Path) -> str:
    raw = str(p or "").strip()
    if not raw:
        return ""
    try:
        return os.path.normcase(str(Path(raw).resolve()))
    except OSError:
        return os.path.normcase(raw)


def _fts5_literal(term: str) -> str:
    return '"' + str(term or "").replace('"', '""') + '"'


class LocalIndexDB:
    """Thread-safe / multi-process-safe SQLite WAL + FTS5 local index repository."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self._fts_trigram = True
        self._schema_ready = False
        self._ensure_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(self.db_path), timeout=5.0)
        con.row_factory = sqlite3.Row
        try:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA synchronous=NORMAL")
            con.execute("PRAGMA temp_store=MEMORY")
            con.execute("PRAGMA busy_timeout=5000")
            yield con
            con.commit()
        except Exception:
            try:
                con.rollback()
            except Exception:
                pass
            raise
        finally:
            try:
                con.close()
            except Exception:
                pass

    def _ensure_schema(self) -> None:
        if self._schema_ready:
            return
        with self._connect() as con:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS atlas_cards (
                    root_dir TEXT NOT NULL,
                    card_id TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'plot',
                    title TEXT NOT NULL DEFAULT '',
                    summary TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    target_stages_json TEXT NOT NULL DEFAULT '[]',
                    core_principles TEXT NOT NULL DEFAULT '',
                    prompt_blueprint TEXT NOT NULL DEFAULT '',
                    pitfalls_json TEXT NOT NULL DEFAULT '[]',
                    cover_file TEXT NOT NULL DEFAULT '',
                    media_files_json TEXT NOT NULL DEFAULT '[]',
                    media_count INTEGER NOT NULL DEFAULT 0,
                    rating INTEGER NOT NULL DEFAULT 5,
                    use_count INTEGER NOT NULL DEFAULT 0,
                    pinned INTEGER NOT NULL DEFAULT 0,
                    cli_alias TEXT NOT NULL DEFAULT '',
                    source_project TEXT NOT NULL DEFAULT '',
                    source_url TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL DEFAULT 0,
                    mtime_ns INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (root_dir, card_id)
                )
                """
            )
            atlas_cols = {
                str(r["name"]) for r in con.execute("PRAGMA table_info(atlas_cards)").fetchall()
            }
            if "source_project" not in atlas_cols:
                con.execute("ALTER TABLE atlas_cards ADD COLUMN source_project TEXT NOT NULL DEFAULT ''")
            if "source_url" not in atlas_cols:
                con.execute("ALTER TABLE atlas_cards ADD COLUMN source_url TEXT NOT NULL DEFAULT ''")
            con.execute(
                "CREATE INDEX IF NOT EXISTS idx_atlas_root_cat ON atlas_cards(root_dir, category, pinned, updated_at)"
            )
            try:
                con.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS atlas_cards_fts USING fts5(
                        root_dir UNINDEXED,
                        card_id UNINDEXED,
                        title,
                        summary,
                        tags_text,
                        core_principles,
                        prompt_blueprint,
                        pitfalls_text,
                        cli_alias,
                        tokenize='trigram'
                    )
                    """
                )
                self._fts_trigram = True
            except sqlite3.OperationalError:
                con.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS atlas_cards_fts USING fts5(
                        root_dir UNINDEXED,
                        card_id UNINDEXED,
                        title,
                        summary,
                        tags_text,
                        core_principles,
                        prompt_blueprint,
                        pitfalls_text,
                        cli_alias
                    )
                    """
                )
                self._fts_trigram = False

            con.execute(
                """
                CREATE TABLE IF NOT EXISTS workspace_projects (
                    base_path TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    path TEXT NOT NULL,
                    index_str TEXT NOT NULL DEFAULT '',
                    col1 TEXT NOT NULL DEFAULT '',
                    col7 TEXT NOT NULL DEFAULT '',
                    dir_mtime_ns INTEGER NOT NULL DEFAULT 0,
                    video_done INTEGER NOT NULL DEFAULT 0,
                    video_total INTEGER NOT NULL DEFAULT 0,
                    missing_count INTEGER NOT NULL DEFAULT 0,
                    pending_count INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY (base_path, project_id)
                )
                """
            )
            con.execute(
                "CREATE INDEX IF NOT EXISTS idx_ws_base ON workspace_projects(base_path, index_str)"
            )
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS story_projects (
                    story_root TEXT NOT NULL,
                    project_name TEXT NOT NULL,
                    path TEXT NOT NULL,
                    segment_count INTEGER NOT NULL DEFAULT 0,
                    dir_mtime_ns INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY (story_root, project_name)
                )
                """
            )
        self._schema_ready = True

    @staticmethod
    def _row_to_card_dict(row: sqlite3.Row, croot: Optional[Path] = None, *, compact: bool = False) -> dict[str, Any]:
        cid = str(row["card_id"])
        tags = json.loads(row["tags_json"] or "[]")
        stages = json.loads(row["target_stages_json"] or "[]")
        cover_file = str(row["cover_file"] or "")
        media_files = json.loads(row["media_files_json"] or "[]")

        cdir = (croot / cid) if croot is not None else None
        cover_abs = ""
        has_cover = False
        if cdir is not None and cover_file:
            cp = cdir / cover_file
            if cp.is_file():
                cover_abs = str(cp)
                has_cover = True

        row_keys = set(row.keys())
        src_url = str(row["source_url"] or "") if "source_url" in row_keys else ""
        src_proj = str(row["source_project"] or "") if "source_project" in row_keys else ""

        if compact:
            return {
                "id": cid,
                "title": str(row["title"] or cid),
                "category": str(row["category"] or "plot"),
                "tags": list(tags),
                "summary": str(row["summary"] or "")[:160],
                "target_stages": list(stages),
                "has_cover": has_cover,
                "cover_abs": cover_abs,
                "media_count": int(row["media_count"] or len(media_files)),
                "rating": int(row["rating"] or 5),
                "use_count": int(row["use_count"] or 0),
                "pinned": bool(row["pinned"]),
                "cli_alias": str(row["cli_alias"] or ""),
                "source_url": src_url,
                "updated_at": float(row["updated_at"] or 0.0),
            }

        pitfalls = json.loads(row["pitfalls_json"] or "[]")
        media_abs: list[str] = []
        if cdir is not None:
            for mf in media_files:
                mp = cdir / str(mf)
                if mp.is_file():
                    media_abs.append(str(mp))
        return {
            "id": cid,
            "title": str(row["title"] or cid),
            "category": str(row["category"] or "plot"),
            "tags": list(tags),
            "target_stages": list(stages),
            "summary": str(row["summary"] or ""),
            "core_principles": str(row["core_principles"] or ""),
            "prompt_blueprint": str(row["prompt_blueprint"] or ""),
            "pitfalls": list(pitfalls),
            "cover_file": cover_file,
            "cover_abs": cover_abs,
            "cover_abs_path": str(Path(cover_abs).resolve()) if cover_abs else "",
            "media_files": list(media_files),
            "media_abs": media_abs,
            "media_abs_paths": [str(Path(m).resolve()) for m in media_abs],
            "rating": int(row["rating"] or 5),
            "use_count": int(row["use_count"] or 0),
            "pinned": bool(row["pinned"]),
            "cli_alias": str(row["cli_alias"] or ""),
            "source_project": src_proj,
            "source_url": src_url,
            "created_at": float(row["created_at"] or 0.0),
            "updated_at": float(row["updated_at"] or 0.0),
            "card_dir": str(cdir.resolve()) if cdir is not None else "",
        }

    def _upsert_card_in_tx(
        self,
        con: sqlite3.Connection,
        root_key: str,
        card: dict[str, Any],
        mtime_ns: int = 0,
    ) -> None:
        cid = str(card.get("id") or "").strip()
        if not cid:
            return
        tags = [str(t) for t in (card.get("tags") or []) if str(t).strip()]
        stages = [str(s) for s in (card.get("target_stages") or []) if str(s).strip()]
        pitfalls = [str(x) for x in (card.get("pitfalls") or []) if str(x).strip()]
        media_files = [str(m) for m in (card.get("media_files") or []) if str(m).strip()]
        title = str(card.get("title") or cid)
        summary = str(card.get("summary") or "")
        core = str(card.get("core_principles") or "")
        blueprint = str(card.get("prompt_blueprint") or "")
        cli_alias = str(card.get("cli_alias") or "")
        source_project = str(card.get("source_project") or "")
        source_url = str(card.get("source_url") or "")
        pinned = 1 if card.get("pinned") else 0

        con.execute(
            """
            INSERT INTO atlas_cards (
                root_dir, card_id, category, title, summary, tags_json, target_stages_json,
                core_principles, prompt_blueprint, pitfalls_json, cover_file, media_files_json,
                media_count, rating, use_count, pinned, cli_alias, source_project, source_url,
                created_at, updated_at, mtime_ns
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(root_dir, card_id) DO UPDATE SET
                category = excluded.category,
                title = excluded.title,
                summary = excluded.summary,
                tags_json = excluded.tags_json,
                target_stages_json = excluded.target_stages_json,
                core_principles = excluded.core_principles,
                prompt_blueprint = excluded.prompt_blueprint,
                pitfalls_json = excluded.pitfalls_json,
                cover_file = excluded.cover_file,
                media_files_json = excluded.media_files_json,
                media_count = excluded.media_count,
                rating = excluded.rating,
                use_count = excluded.use_count,
                pinned = excluded.pinned,
                cli_alias = excluded.cli_alias,
                source_project = excluded.source_project,
                source_url = excluded.source_url,
                created_at = excluded.created_at,
                updated_at = excluded.updated_at,
                mtime_ns = excluded.mtime_ns
            """,
            (
                root_key,
                cid,
                str(card.get("category") or "plot"),
                title,
                summary,
                json.dumps(tags, ensure_ascii=False),
                json.dumps(stages, ensure_ascii=False),
                core,
                blueprint,
                json.dumps(pitfalls, ensure_ascii=False),
                str(card.get("cover_file") or ""),
                json.dumps(media_files, ensure_ascii=False),
                len(media_files),
                int(card.get("rating") or 5),
                int(card.get("use_count") or 0),
                pinned,
                cli_alias,
                source_project,
                source_url,
                float(card.get("created_at") or 0.0),
                float(card.get("updated_at") or 0.0),
                int(mtime_ns or 0),
            ),
        )
        con.execute("DELETE FROM atlas_cards_fts WHERE root_dir = ? AND card_id = ?", (root_key, cid))
        con.execute(
            """
            INSERT INTO atlas_cards_fts (
                root_dir, card_id, title, summary, tags_text, core_principles,
                prompt_blueprint, pitfalls_text, cli_alias
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                root_key,
                cid,
                title,
                summary,
                " ".join(tags),
                core,
                blueprint,
                " ".join(pitfalls),
                cli_alias,
            ),
        )

    def upsert_atlas_card(self, root_dir: str | Path, card: dict[str, Any], mtime_ns: int = 0) -> None:
        root_key = _norm_root(root_dir)
        if not root_key:
            return
        with self._connect() as con:
            self._upsert_card_in_tx(con, root_key, card, mtime_ns=mtime_ns)

    def delete_atlas_card(self, root_dir: str | Path, card_id: str) -> None:
        root_key = _norm_root(root_dir)
        cid = str(card_id or "").strip()
        if not root_key or not cid:
            return
        with self._connect() as con:
            con.execute("DELETE FROM atlas_cards WHERE root_dir = ? AND card_id = ?", (root_key, cid))
            con.execute("DELETE FROM atlas_cards_fts WHERE root_dir = ? AND card_id = ?", (root_key, cid))

    def sync_atlas_root(self, root_dir: str | Path) -> dict[str, int]:
        """Incrementally sync `<root_dir>/cards/*/card.json` by `st_mtime_ns` into SQLite."""
        root = Path(root_dir)
        root_key = _norm_root(root)
        croot = root / "cards"

        disk_mtimes: dict[str, tuple[Path, int]] = {}
        if croot.is_dir():
            try:
                with os.scandir(croot) as it:
                    for entry in it:
                        if not entry.is_dir():
                            continue
                        cjson = Path(entry.path) / "card.json"
                        try:
                            st = cjson.stat()
                            disk_mtimes[entry.name] = (cjson, int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))))
                        except OSError:
                            continue
            except OSError:
                pass

        stats = {"scanned": len(disk_mtimes), "upserted": 0, "deleted": 0, "unchanged": 0, "total": len(disk_mtimes)}
        with self._connect() as con:
            existing_rows = con.execute(
                "SELECT card_id, mtime_ns FROM atlas_cards WHERE root_dir = ?",
                (root_key,),
            ).fetchall()
            existing = {str(r["card_id"]): int(r["mtime_ns"] or 0) for r in existing_rows}

            stale_ids = [cid for cid in existing if cid not in disk_mtimes]
            for cid in stale_ids:
                con.execute("DELETE FROM atlas_cards WHERE root_dir = ? AND card_id = ?", (root_key, cid))
                con.execute("DELETE FROM atlas_cards_fts WHERE root_dir = ? AND card_id = ?", (root_key, cid))
                stats["deleted"] += 1

            for cid, (cjson, mt_ns) in disk_mtimes.items():
                if existing.get(cid) == mt_ns and mt_ns > 0:
                    stats["unchanged"] += 1
                    continue
                try:
                    raw = json.loads(cjson.read_text(encoding="utf-8"))
                    if not isinstance(raw, dict):
                        continue
                    raw.setdefault("id", cid)
                    self._upsert_card_in_tx(con, root_key, raw, mtime_ns=mt_ns)
                    stats["upserted"] += 1
                except Exception:
                    continue
        return stats

    def query_atlas_cards(
        self,
        root_dir: str | Path,
        *,
        category: str = "",
        query: str = "",
        stage: str = "",
        tag: str = "",
        pinned_only: bool = False,
        limit: int = 200,
        compact: bool = False,
    ) -> list[dict[str, Any]]:
        root = Path(root_dir)
        root_key = _norm_root(root)
        croot = root / "cards"
        if not root_key:
            return []

        cat_f = str(category or "").strip()
        stg_f = str(stage or "").strip()
        tag_f = str(tag or "").strip().lower()
        q_raw = str(query or "").strip()
        q_low = q_raw.lower()
        lim = max(1, int(limit or 200))

        sql = ["SELECT c.* FROM atlas_cards c"]
        params: list[Any] = []
        where = ["c.root_dir = ?"]
        params.append(root_key)

        if cat_f:
            where.append("c.category = ?")
            params.append(cat_f)
        if pinned_only:
            where.append("c.pinned = 1")

        # Use FTS5 trigram index for 3+ char single tokens to prune candidates cleanly;
        # always also evaluate exact lowercase substring checks for 1-2 char CJK & multi-term queries.
        fts_used = False
        if q_low and self._fts_trigram and len(q_low) >= 3 and len(q_low.split()) == 1:
            sql.append("JOIN atlas_cards_fts f ON f.root_dir = c.root_dir AND f.card_id = c.card_id")
            where.append("atlas_cards_fts MATCH ?")
            params.append(_fts5_literal(q_low))
            fts_used = True

        if q_low and not fts_used:
            terms = [t for t in q_low.split() if t] or [q_low]
            hay_expr = (
                "lower(c.title || ' ' || c.summary || ' ' || c.core_principles || ' ' || "
                "c.prompt_blueprint || ' ' || c.tags_json || ' ' || c.pitfalls_json || ' ' || c.cli_alias)"
            )
            for term in terms:
                where.append(f"instr({hay_expr}, ?) > 0")
                params.append(term)

        sql.append("WHERE " + " AND ".join(where))
        sql.append("ORDER BY c.pinned DESC, c.use_count DESC, c.updated_at DESC, c.card_id ASC")

        with self._connect() as con:
            rows = con.execute("\n".join(sql), tuple(params)).fetchall()

        out: list[dict[str, Any]] = []
        for r in rows:
            if stg_f:
                stages = json.loads(r["target_stages_json"] or "[]")
                if stg_f not in stages:
                    continue
            if tag_f:
                tags = json.loads(r["tags_json"] or "[]")
                if not any(tag_f == str(t).lower() for t in tags):
                    continue
            out.append(self._row_to_card_dict(r, croot=croot, compact=compact))
            if len(out) >= lim:
                break
        return out

    def find_atlas_card_by_alias(self, root_dir: str | Path, alias: str) -> Optional[str]:
        """Resolve a human/CLI short alias (e.g. `#dolly-zoom` or `dolly-zoom`) to card_id."""
        root_key = _norm_root(root_dir)
        clean = str(alias or "").strip().lstrip("#").strip().lower()
        if not root_key or not clean:
            return None
        with self._connect() as con:
            row = con.execute(
                """
                SELECT card_id FROM atlas_cards
                WHERE root_dir = ? AND lower(trim(cli_alias)) = ?
                ORDER BY pinned DESC, updated_at DESC
                LIMIT 1
                """,
                (root_key, clean),
            ).fetchone()
        return str(row["card_id"]) if row else None

    # ── Workspace `-flow/` Project Directory Index ───────────────────────────────────
    def sync_workspace_projects(self, base_path: str | Path) -> list[dict[str, Any]]:
        bp = Path(base_path)
        if not bp.is_dir():
            return []
        base_key = _norm_root(bp)

        found: dict[str, dict[str, Any]] = {}
        try:
            with os.scandir(bp) as it:
                for entry in it:
                    if not entry.is_dir() or not entry.name.endswith("-flow"):
                        continue
                    parts = entry.name.split("_", 1)
                    if len(parts) < 2:
                        continue
                    index_str = parts[0]
                    rest = parts[1][:-5]
                    sub_parts = rest.rsplit("_", 1)
                    col1 = sub_parts[0] if len(sub_parts) >= 2 else rest
                    col7 = sub_parts[1] if len(sub_parts) >= 2 else ""
                    try:
                        st = entry.stat()
                        mt_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
                    except OSError:
                        mt_ns = 0
                    found[entry.name] = {
                        "id": entry.name,
                        "path": str(Path(entry.path)),
                        "index_str": index_str,
                        "col1": col1,
                        "col7": col7,
                        "dir_mtime_ns": mt_ns,
                    }
        except OSError:
            return []

        now = time.time()
        with self._connect() as con:
            existing_rows = con.execute(
                """
                SELECT project_id, path, index_str, col1, col7, dir_mtime_ns
                FROM workspace_projects WHERE base_path = ?
                """,
                (base_key,),
            ).fetchall()
            existing_by_id = {str(er["project_id"]): er for er in existing_rows}
            to_delete = [pid for pid in existing_by_id if pid not in found]
            to_upsert = []
            for pid, info in found.items():
                er = existing_by_id.get(pid)
                if (
                    er is None
                    or str(er["path"]) != info["path"]
                    or str(er["index_str"]) != info["index_str"]
                    or str(er["col1"]) != info["col1"]
                    or str(er["col7"]) != info["col7"]
                    or int(er["dir_mtime_ns"] or 0) != int(info["dir_mtime_ns"])
                ):
                    to_upsert.append((
                        base_key,
                        pid,
                        info["path"],
                        info["index_str"],
                        info["col1"],
                        info["col7"],
                        info["dir_mtime_ns"],
                        now,
                    ))
            if to_delete:
                con.executemany(
                    "DELETE FROM workspace_projects WHERE base_path = ? AND project_id = ?",
                    [(base_key, pid) for pid in to_delete],
                )
            if to_upsert:
                con.executemany(
                    """
                    INSERT INTO workspace_projects (
                        base_path, project_id, path, index_str, col1, col7, dir_mtime_ns, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(base_path, project_id) DO UPDATE SET
                        path = excluded.path,
                        index_str = excluded.index_str,
                        col1 = excluded.col1,
                        col7 = excluded.col7,
                        dir_mtime_ns = excluded.dir_mtime_ns,
                        updated_at = excluded.updated_at
                    """,
                    to_upsert,
                )

        projects = [
            {
                "id": v["id"],
                "path": v["path"],
                "index_str": v["index_str"],
                "col1": v["col1"],
                "col7": v["col7"],
            }
            for v in found.values()
        ]
        try:
            projects.sort(key=lambda x: int(x["index_str"]))
        except ValueError:
            projects.sort(key=lambda x: x["index_str"])
        return projects

    def query_workspace_projects(self, base_path: str | Path, query: str = "") -> list[dict[str, Any]]:
        base_key = _norm_root(base_path)
        if not base_key:
            return []
        q_low = str(query or "").strip().lower()
        with self._connect() as con:
            if q_low:
                rows = con.execute(
                    """
                    SELECT * FROM workspace_projects
                    WHERE base_path = ?
                      AND instr(lower(project_id || ' ' || col1 || ' ' || col7), ?) > 0
                    """,
                    (base_key, q_low),
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT * FROM workspace_projects WHERE base_path = ?",
                    (base_key,),
                ).fetchall()
        out = [
            {
                "id": str(r["project_id"]),
                "path": str(r["path"]),
                "index_str": str(r["index_str"] or ""),
                "col1": str(r["col1"] or ""),
                "col7": str(r["col7"] or ""),
                "missing": int(r["missing_count"] or 0),
                "pending": int(r["pending_count"] or 0),
                "already": int(r["video_done"] or 0),
                "total": int(r["video_total"] or 0),
            }
            for r in rows
        ]
        try:
            out.sort(key=lambda x: int(x["index_str"]))
        except ValueError:
            out.sort(key=lambda x: x["index_str"])
        return out

    def batch_update_project_status_cache(
        self,
        base_path: str | Path,
        rows: list[tuple[str, int, int, int]],
    ) -> int:
        """Updates cached video status counts for multiple projects in a single SQLite transaction."""
        base_key = _norm_root(base_path)
        if not base_key or not rows:
            return 0
        now = time.time()
        params = []
        for item in rows:
            pid, already, missing, pending = item
            p_s = str(pid or "").strip()
            if not p_s:
                continue
            a, m, pe = int(already), int(missing), int(pending)
            total = max(0, a + m + pe)
            params.append((a, total, m, pe, now, base_key, p_s))
        if not params:
            return 0
        with self._connect() as con:
            con.executemany(
                """
                UPDATE workspace_projects
                SET video_done = ?, video_total = ?, missing_count = ?, pending_count = ?, updated_at = ?
                WHERE base_path = ? AND project_id = ?
                """,
                params,
            )
        return len(params)

    def update_project_status_cache(
        self,
        base_path: str | Path,
        project_id: str,
        *,
        already: int = 0,
        missing: int = 0,
        pending: int = 0,
    ) -> None:
        base_key = _norm_root(base_path)
        pid = str(project_id or "").strip()
        if not base_key or not pid:
            return
        total = max(0, int(already) + int(missing) + int(pending))
        with self._connect() as con:
            con.execute(
                """
                UPDATE workspace_projects
                SET video_done = ?, video_total = ?, missing_count = ?, pending_count = ?, updated_at = ?
                WHERE base_path = ? AND project_id = ?
                """,
                (int(already), total, int(missing), int(pending), time.time(), base_key, pid),
            )
