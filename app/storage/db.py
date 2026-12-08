"""SQLite 存储层: 站点, 帧, 事件, 工单, 推送, 调度计划.

演示用单文件库 + 进程内锁, 够用且零依赖; 换成 Postgres 只需替换本模块的 Store.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from app.core import taxonomy
from app.core.contracts import EdgeResult, Station
from app.core.utils import now, ts

DDL = """
CREATE TABLE IF NOT EXISTS stations (
    id TEXT PRIMARY KEY,
    code TEXT, name TEXT, address TEXT,
    lat REAL, lng REAL,
    camera TEXT, edge_device TEXT, rtsp_url TEXT,
    online INTEGER DEFAULT 1,
    fill_ratio REAL DEFAULT 0.2,
    phase TEXT DEFAULT 'day',
    cleaner TEXT, grid_member TEXT, property_owner TEXT,
    last_seen TEXT,
    disabled INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS fill_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    station_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    fill_ratio REAL NOT NULL,
    source TEXT DEFAULT 'sim'
);
CREATE INDEX IF NOT EXISTS idx_fill_station ON fill_samples(station_id, id);

CREATE TABLE IF NOT EXISTS edge_frames (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    station_id TEXT, frame_id TEXT, ts TEXT,
    detections TEXT, event_keys TEXT,
    infer_ms REAL, model TEXT, cached INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_edge_station ON edge_frames(station_id, id);
CREATE INDEX IF NOT EXISTS idx_edge_ts ON edge_frames(ts);

CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY,
    station_id TEXT, station_name TEXT,
    event_type TEXT, level TEXT, status TEXT,
    title TEXT, suggestion TEXT, workorder_body TEXT,
    verdict TEXT,
    duplicate_count INTEGER DEFAULT 0,
    hit_frames INTEGER DEFAULT 0,
    avg_confidence REAL DEFAULT 0,
    role TEXT, assignee TEXT,
    created_at TEXT, pushed_at TEXT, ack_at TEXT,
    resolved_at TEXT, verified_at TEXT,
    escalation_due_at TEXT, escalated INTEGER DEFAULT 0,
    photo_before TEXT, photo_after TEXT,
    verify TEXT, closed_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_case_status ON cases(status, created_at);
-- 按站点拉取近期工单(list_cases / _recent_alerts / open_case_for)的高频路径
CREATE INDEX IF NOT EXISTS idx_case_station ON cases(station_id, created_at);
-- dashboard/overview 按站点分组统计状态: 覆盖索引免回表且索引序即分组序, 免临时 B-tree
CREATE INDEX IF NOT EXISTS idx_case_station_status ON cases(station_id, status);
CREATE INDEX IF NOT EXISTS idx_case_created ON cases(created_at);

CREATE TABLE IF NOT EXISTS case_timeline (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT, ts TEXT, kind TEXT, message TEXT, payload TEXT
);
CREATE INDEX IF NOT EXISTS idx_tl_case ON case_timeline(case_id, id);

CREATE TABLE IF NOT EXISTS pushes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT, channel TEXT, role TEXT, recipient TEXT,
    title TEXT, body TEXT, status TEXT, detail TEXT,
    started_at TEXT, sent_at TEXT, latency_ms REAL, sla_ok INTEGER, acked_at TEXT,
    station_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_push_case ON pushes(case_id, id);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT, actor_id TEXT, actor_name TEXT, role TEXT,
    action TEXT, target_type TEXT, target_id TEXT,
    station_id TEXT, detail TEXT, community_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_station ON audit_logs(station_id, id);

CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT, payload TEXT
);
"""

STATION_SEED: tuple[dict[str, Any], ...] = (    {
        "id": "ST-A", "code": "HT-001", "name": "南门垃圾分类亭", "address": "南门入口东侧 20m",
        "lat": 23.4121, "lng": 113.7292, "camera": "RTSP-IPC-01", "edge_device": "Jetson Nano 4GB",
        "fill_ratio": 0.78, "phase": "day",
        "cleaner": "保洁-张师傅", "grid_member": "网格-李社区", "property_owner": "物业-王主管",
    },
    {
        "id": "ST-B", "code": "HT-002", "name": "9 栋投放点", "address": "9 栋 1 单元北侧",
        "lat": 23.4136, "lng": 113.7318, "camera": "RTSP-IPC-02", "edge_device": "树莓派 4B",
        "fill_ratio": 0.41, "phase": "day",
        "cleaner": "保洁-张师傅", "grid_member": "网格-李社区", "property_owner": "物业-王主管",
    },
    {
        "id": "ST-C", "code": "HT-003", "name": "中心广场收集点", "address": "广场西北角",
        "lat": 23.4102, "lng": 113.7281, "camera": "RTSP-IPC-03", "edge_device": "旧手机(Android)",
        "fill_ratio": 0.22, "phase": "day",
        "cleaner": "保洁-陈阿姨", "grid_member": "网格-赵网格员", "property_owner": "物业-王主管",
    },
    {
        "id": "ST-D", "code": "HT-004", "name": "西门大件垃圾点", "address": "西门岗亭旁",
        "lat": 23.4148, "lng": 113.7262, "camera": "RTSP-IPC-04", "edge_device": "Jetson Nano 4GB",
        "fill_ratio": 0.55, "phase": "day",
        "cleaner": "保洁-陈阿姨", "grid_member": "网格-赵网格员", "property_owner": "物业-王主管",
    },
    {
        "id": "ST-E", "code": "HT-005", "name": "幼儿园侧门点", "address": "幼儿园侧门对面",
        "lat": 23.4091, "lng": 113.7325, "camera": "RTSP-IPC-05", "edge_device": "树莓派 4B",
        "fill_ratio": 0.33, "phase": "day",
        "cleaner": "保洁-张师傅", "grid_member": "网格-李社区", "property_owner": "物业-王主管",
    },
    {
        "id": "ST-F", "code": "HT-006", "name": "食堂后门收集点", "address": "食堂后门垃圾房",
        "lat": 23.4116, "lng": 113.7341, "camera": "RTSP-IPC-06", "edge_device": "旧手机(Android)",
        "fill_ratio": 0.66, "phase": "day",
        "cleaner": "保洁-刘师傅", "grid_member": "网格-赵网格员", "property_owner": "物业-王主管",
    },
    {
        "id": "ST-G", "code": "HT-007", "name": "3 栋东侧点", "address": "3 栋东侧绿化带旁",
        "lat": 23.4142, "lng": 113.7299, "camera": "RTSP-IPC-07", "edge_device": "树莓派 4B",
        "fill_ratio": 0.18, "phase": "day",
        "cleaner": "保洁-刘师傅", "grid_member": "网格-李社区", "property_owner": "物业-王主管",
    },
    {
        "id": "ST-H", "code": "HT-008", "name": "篮球场投放点", "address": "篮球场东侧围栏",
        "lat": 23.4098, "lng": 113.7352, "camera": "RTSP-IPC-08", "edge_device": "Jetson Nano 4GB",
        "fill_ratio": 0.47, "phase": "day",
        "cleaner": "保洁-刘师傅", "grid_member": "网格-赵网格员", "property_owner": "物业-王主管",
    },
)


CASE_UPDATABLE: frozenset[str] = frozenset(
    {
        "station_id", "station_name", "event_type", "level", "status", "title",
        "suggestion", "workorder_body", "verdict", "duplicate_count", "hit_frames",
        "avg_confidence", "role", "assignee", "pushed_at", "ack_at", "resolved_at",
        "verified_at", "escalation_due_at", "escalated", "photo_before", "photo_after",
        "verify", "closed_reason",
    }
)

# 列表查询用的显式列清单: 刻意排除 photo_before/photo_after.
# 回传照片以 base64 存库 (单条上限 8M 字符), 如果 SELECT * 会把每行照片都塞进
# /cases, /tasks, /overview 的响应里, 控制台 2.5s 轮询会持续拖着几 MB 流量.
# 照片只有工单详情页需要, 由 get_case 的全列查询单独带出.
CASE_LIST_COLS: tuple[str, ...] = (
    "id", "station_id", "station_name", "event_type", "level", "status", "title",
    "suggestion", "workorder_body", "verdict", "duplicate_count", "hit_frames",
    "avg_confidence", "role", "assignee", "created_at", "pushed_at", "ack_at",
    "resolved_at", "verified_at", "escalation_due_at", "escalated",
    "verify", "closed_reason",
)
CASE_LIST_SQL: str = "SELECT " + ", ".join(CASE_LIST_COLS) + " FROM cases"
CASE_BRIEF_SQL = ("SELECT rowid, id, station_id, station_name, event_type, level, status, role, "
                  "created_at, escalation_due_at FROM cases")


class Store:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        # WAL 下 NORMAL 同样崩溃安全 -- 进程挂掉不丢已提交事务, 仅整机断电可能丢最后
        self._conn.execute("PRAGMA synchronous=NORMAL")
        with self._lock:
            self._conn.executescript(DDL)
            self._migrate()
            self._conn.commit()
        self.seed()

    # ------------------------------------------------------------------ #
    # 基础
    # ------------------------------------------------------------------ #
    @contextmanager
    def transaction(self) -> Iterator[None]:
        """同一连接上的多次读写一起提交或回滚，期间不做网络调用。

        可嵌套: 内层调用并入外层事务, 由最外层统一提交/回滚
        (_lock 是 RLock, 同一线程重入安全), 因此业务层可以用
        大事务包裹若干本身已带小事务的存储方法.
        """
        with self._lock:
            if self._conn.in_transaction:
                yield
                return
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                yield

    def _exec(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            if self._conn.in_transaction:
                return self._conn.execute(sql, tuple(params))
            with self._conn:
                return self._conn.execute(sql, tuple(params))

    def _query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchall()

    @staticmethod
    def _scope_sql(column: str, station_ids: list[str] | None) -> tuple[str, list[Any]]:
        """行级范围的 WHERE 片段: None=不收窄; 空列表=恒假.

        空范围必须返回空集而非全量 -- 越权社区/无绑定角色的 station_ids=[]
        是合法状态, 不能因此泄出全部数据.
        """
        if station_ids is None:
            return "", []
        if not station_ids:
            return " WHERE 1=0", []
        marks = ",".join("?" for _ in station_ids)
        return f" WHERE {column} IN ({marks})", list(station_ids)

    def reset(self) -> None:
        with self._lock:
            self._conn.executescript(
                "DELETE FROM case_timeline; DELETE FROM cases; DELETE FROM pushes;"
                "DELETE FROM edge_frames; DELETE FROM fill_samples; DELETE FROM plans;"
                "DELETE FROM stations;"
            )
            self._conn.commit()
        self.seed()

    def _migrate(self) -> None:
        """给已有数据库补列；历史推送没有实测开始时间和 SLA，保留 NULL。"""
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(stations)")}
        if "rtsp_url" not in columns:
            self._conn.execute("ALTER TABLE stations ADD COLUMN rtsp_url TEXT")
        if "disabled" not in columns:
            self._conn.execute("ALTER TABLE stations ADD COLUMN disabled INTEGER DEFAULT 0")
        push_cols = {row[1] for row in self._conn.execute("PRAGMA table_info(pushes)")}
        if "acked_at" not in push_cols:
            self._conn.execute("ALTER TABLE pushes ADD COLUMN acked_at TEXT")
        if "started_at" not in push_cols:
            self._conn.execute("ALTER TABLE pushes ADD COLUMN started_at TEXT")
        if "sla_ok" not in push_cols:
            self._conn.execute("ALTER TABLE pushes ADD COLUMN sla_ok INTEGER")
        if "station_id" not in push_cols:
            self._conn.execute("ALTER TABLE pushes ADD COLUMN station_id TEXT")
            self._conn.execute(
                "UPDATE pushes SET station_id=(SELECT station_id FROM cases WHERE cases.id=pushes.case_id)"
                " WHERE station_id IS NULL"
            )
        # 站点维度是推送表最热点的过滤路径 (dashboard/报表/台账每次轮询都按站点范围收窄),
        # 反规范化存一份避免每次聚合都 join cases 做主键回查; 索引放迁移里建,
        # 因为存量库在 DDL 阶段还没有 station_id 列
        # 覆盖索引把 status/latency_ms 一起带上: dashboard 的 COUNT/AVG 聚合纯索引扫描,
        # 实测 8 站范围 1.31ms -> 0.33ms
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_push_station ON pushes(station_id, status, latency_ms)")
        fill_cols = {row[1] for row in self._conn.execute("PRAGMA table_info(fill_samples)")}
        if "source" not in fill_cols:
            self._conn.execute("ALTER TABLE fill_samples ADD COLUMN source TEXT DEFAULT 'sim'")
        audit_cols = {row[1] for row in self._conn.execute("PRAGMA table_info(audit_logs)")}
        if "community_id" not in audit_cols:
            self._conn.execute("ALTER TABLE audit_logs ADD COLUMN community_id TEXT")
            # 存量审计归属默认社区 (迁移前的库只存在单社区数据)
            self._conn.execute("UPDATE audit_logs SET community_id='C-001' WHERE community_id IS NULL")

    def seed(self) -> None:
        if self._query("SELECT COUNT(*) c FROM stations")[0]["c"]:
            return
        for item in STATION_SEED:
            self._exec(
                "INSERT INTO stations(id, code, name, address, lat, lng, camera, edge_device,"
                " online, fill_ratio, phase, cleaner, grid_member, property_owner, last_seen)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    item["id"], item["code"], item["name"], item["address"], item["lat"], item["lng"],
                    item["camera"], item["edge_device"], 1, item["fill_ratio"], item["phase"],
                    item["cleaner"], item["grid_member"], item["property_owner"], ts(now()),
                ),
            )
        for sid in ("ST-A", "ST-B", "ST-C", "ST-D", "ST-E", "ST-F", "ST-G", "ST-H"):
            self._exec(
                "INSERT INTO fill_samples(station_id, ts, fill_ratio) VALUES (?,?,?)",
                (sid, ts(now() - timedelta(minutes=5)), 0.15),
            )

    # ------------------------------------------------------------------ #
    # 站点
    # ------------------------------------------------------------------ #
    def list_stations(self, station_ids: list[str] | None = None) -> list[Station]:
        scope, params = self._scope_sql("id", station_ids)
        rows = self._query(f"SELECT * FROM stations{scope} ORDER BY code", params)
        return [self._to_station(r) for r in rows]

    def get_station(self, station_id: str) -> Station | None:
        rows = self._query("SELECT * FROM stations WHERE id=?", (station_id,))
        return self._to_station(rows[0]) if rows else None

    def get_station_by_code(self, code: str) -> Station | None:
        rows = self._query("SELECT * FROM stations WHERE code=?", (code,))
        return self._to_station(rows[0]) if rows else None

    @staticmethod
    def _to_station(row: sqlite3.Row) -> Station:
        return Station(
            id=row["id"], code=row["code"], name=row["name"], address=row["address"],
            lat=row["lat"], lng=row["lng"], camera=row["camera"], edge_device=row["edge_device"],
            online=bool(row["online"]), fill_ratio=row["fill_ratio"], phase=row["phase"],
            cleaner=row["cleaner"], grid_member=row["grid_member"], property_owner=row["property_owner"],
            rtsp_url=row["rtsp_url"] if "rtsp_url" in row.keys() else None,
            last_seen=datetime.fromisoformat(row["last_seen"]) if row["last_seen"] else None,
            # 老库没有 disabled 列时按未停用处理 (_migrate 会补列, 这里再防一手)
            disabled=bool(row["disabled"]) if "disabled" in row.keys() else False,
        )

    def add_station(
        self,
        name: str,
        address: str,
        lat: float,
        lng: float,
        camera: str,
        edge_device: str,
        cleaner: str,
        grid_member: str,
        property_owner: str,
        fill_ratio: float = 0.2,
        rtsp_url: str | None = None,
    ) -> Station:
        index = len(self.list_stations()) + 1
        code = f"HT-{index:03d}"
        station_id = f"ST-{index:02d}"
        while self.get_station(station_id) is not None:
            index += 1
            code = f"HT-{index:03d}"
            station_id = f"ST-{index:02d}"
        self._exec(
            "INSERT INTO stations(id, code, name, address, lat, lng, camera, edge_device, online,"
            " fill_ratio, phase, cleaner, grid_member, property_owner, last_seen, rtsp_url)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                station_id, code, name, address, lat, lng, camera, edge_device, 1, fill_ratio,
                "day", cleaner, grid_member, property_owner, ts(now()), rtsp_url,
            ),
        )
        self.add_fill_sample(station_id, fill_ratio)
        created = self.get_station(station_id)
        assert created is not None
        return created

    def update_station(self, station_id: str, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        self._exec(f"UPDATE stations SET {cols} WHERE id=?", (*fields.values(), station_id))

    def touch_station(self, station_id: str, fill_ratio: float | None = None, phase: str | None = None) -> None:
        fields: dict[str, Any] = {"last_seen": ts(now())}
        if fill_ratio is not None:
            fields["fill_ratio"] = max(0.0, min(1.0, fill_ratio))
        if phase is not None:
            fields["phase"] = phase
        self.update_station(station_id, **fields)

    # ------------------------------------------------------------------ #
    # 帧与满溢时序
    # ------------------------------------------------------------------ #
    def add_frame(self, result: EdgeResult) -> None:
        payload = json.dumps(
            [
                {"class_key": d.class_key, "confidence": d.confidence,
                 "bbox": list(d.bbox), "model": d.model,
                 "bin_color": d.bin_color, "bin_type": d.bin_type,
                 "bin_type_name": d.bin_type_name}
                for d in result.detections
            ],
            ensure_ascii=False,
        )
        self._exec(
            "INSERT INTO edge_frames(station_id, frame_id, ts, detections, event_keys, infer_ms, model, cached)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (
                result.station_id, result.frame_id, ts(result.ts), payload,
                ",".join(result.event_keys), result.infer_ms, result.model, int(result.cached),
            ),
        )

    def add_fill_sample(
        self, station_id: str, fill_ratio: float, at: datetime | None = None, source: str = "sim"
    ) -> None:
        self._exec(
            "INSERT INTO fill_samples(station_id, ts, fill_ratio, source) VALUES (?,?,?,?)",
            (station_id, ts(at or now()), fill_ratio, source),
        )

    def fill_samples(self, station_id: str, limit: int = 40) -> list[tuple[datetime, float]]:
        return self.fill_samples_by_station([station_id], limit)[station_id]

    def fill_samples_by_station(
        self, station_ids: list[str], limit: int = 40,
    ) -> dict[str, list[tuple[datetime, float]]]:
        samples: dict[str, list[tuple[datetime, float]]] = {sid: [] for sid in station_ids}
        if not samples:
            return samples
        # 每站用 (station_id, id) 索引倒取 N 个主键，只对取回的小窗口排序。
        values = ",".join("(?)" for _ in samples)
        rows = self._query(
            f"WITH requested(sid) AS (VALUES {values}) "
            "SELECT f.station_id, f.ts, f.fill_ratio FROM requested CROSS JOIN fill_samples f "
            "WHERE f.id IN (SELECT id FROM fill_samples WHERE station_id=requested.sid "
            "ORDER BY id DESC LIMIT ?) ORDER BY f.id",
            (*samples, limit),
        )
        for row in rows:
            samples[row["station_id"]].append((datetime.fromisoformat(row["ts"]), float(row["fill_ratio"])))
        return samples

    def recent_frames(self, limit: int = 30, station_ids: list[str] | None = None) -> list[dict[str, Any]]:
        # station_ids 为 None 表示不收窄 (内部总览用); 传空列表直接返回空,
        if station_ids is not None:
            if not station_ids:
                return []
            marks = ",".join("?" for _ in station_ids)
            rows = self._query(
                f"SELECT * FROM edge_frames WHERE station_id IN ({marks}) ORDER BY id DESC LIMIT ?",
                (*station_ids, limit),
            )
        else:
            rows = self._query("SELECT * FROM edge_frames ORDER BY id DESC LIMIT ?", (limit,))
        return [
            {
                "station_id": r["station_id"], "frame_id": r["frame_id"], "ts": r["ts"],
                "event_keys": [k for k in (r["event_keys"] or "").split(",") if k],
                "detections": json.loads(r["detections"] or "[]"),
                "infer_ms": r["infer_ms"], "cached": bool(r["cached"]),
            }
            for r in rows
        ]

    def frames_today(self, station_ids: list[str] | None = None) -> int:
        """今日帧数; station_ids 收窄与 stats() 同口径, 否则 metrics 会泄漏跨社区帧量.

        用范围比较而非 LIKE 前缀: LIKE 在默认 case-insensitive 语义下吃不到
        idx_edge_ts 索引, ISO 时间串的字典序即时间序, 范围查询可走索引 --
        20 万帧实测 24.6ms -> <0.1ms (该接口随控制台 2.5s 轮询).
        """
        scope, params = self._scope_sql("station_id", station_ids)
        today = now().strftime("%Y-%m-%d")
        tomorrow = (now() + timedelta(days=1)).strftime("%Y-%m-%d")
        cond = scope + " AND ts >= ? AND ts < ?" if scope else " WHERE ts >= ? AND ts < ?"
        return int(self._query(f"SELECT COUNT(*) c FROM edge_frames{cond}", (*params, today, tomorrow))[0]["c"])

    # ------------------------------------------------------------------ #
    # 事件 (规则引擎) 与工单
    # ------------------------------------------------------------------ #
    def create_case(self, **fields: Any) -> dict[str, Any]:
        allowed = (
            "id", "station_id", "station_name", "event_type", "level", "status", "title",
            "suggestion", "workorder_body", "verdict", "duplicate_count", "hit_frames",
            "avg_confidence", "role", "assignee", "created_at", "pushed_at", "ack_at",
            "resolved_at", "verified_at", "escalation_due_at", "escalated",
            "photo_before", "photo_after", "verify", "closed_reason",
        )
        data = {k: v for k, v in fields.items() if k in allowed and v is not None}
        data.setdefault("id", new_case_id())
        data.setdefault("status", "new")
        data.setdefault("created_at", ts(now()))
        cols = ", ".join(data)
        marks = ", ".join("?" for _ in data)
        self._exec(f"INSERT INTO cases({cols}) VALUES ({marks})", data.values())
        return self.get_case(data["id"]) or {}

    def update_case(self, case_id: str, **fields: Any) -> None:
        data = {k: v for k, v in fields.items() if k in CASE_UPDATABLE}
        if not data:
            return
        cols = ", ".join(f"{k}=?" for k in data)
        self._exec(f"UPDATE cases SET {cols} WHERE id=?", (*data.values(), case_id))

    @staticmethod
    def _case_filters(station_ids: list[str] | None, role: str | None, *, station_id: str | None = None,
                      event_type: str | None = None, q: str = "") -> tuple[list[str], list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if station_ids is not None:
            if not station_ids:
                return ["1=0"], []
            marks = ",".join("?" for _ in station_ids)
            clauses.append(f"cases.station_id IN ({marks})")
            params.extend(station_ids)
        if role:
            clauses.append("cases.role=?")
            params.append(role)
        if station_id:
            clauses.append("cases.station_id=?")
            params.append(station_id)
        if event_type:
            clauses.append("cases.event_type=?")
            params.append(event_type)
        term = q.strip().lower()
        if term:
            columns = ("id", "station_id", "station_name", "assignee", "event_type")
            matches = [f"instr(lower({column}), ?) > 0" for column in columns]
            params.extend([term] * len(columns))
            events = [key for key, spec in taxonomy.EVENT_SPECS.items() if term in spec.name]
            if events:
                matches.append("event_type IN (%s)" % ",".join("?" for _ in events))
                params.extend(events)
            clauses.append("(" + " OR ".join(matches) + ")")
        return clauses, params

    @staticmethod
    def _status_filter(status: str | None) -> tuple[str, tuple[str, ...]]:
        if status == "open":
            return "status IN (%s)" % ",".join("?" for _ in taxonomy.OPEN_CASE_STATUSES), taxonomy.OPEN_CASE_STATUSES
        if status and status != "all":
            return "status=?", (status,)
        return "1=1", ()

    def case_station_id(
        self, case_id: str, *, station_ids: list[str] | None = None, role: str | None = None,
    ) -> str | None:
        clauses, params = self._case_filters(station_ids, role)
        where = " AND ".join(["id=?", *clauses])
        rows = self._query(f"SELECT station_id FROM cases WHERE {where}", (case_id, *params))
        return rows[0]["station_id"] if rows else None

    def get_case(
        self, case_id: str, *, station_ids: list[str] | None = None, role: str | None = None,
    ) -> dict[str, Any] | None:
        clauses, params = self._case_filters(station_ids, role)
        where = " AND ".join(["id=?", *clauses])
        rows = self._query(f"SELECT * FROM cases WHERE {where}", (case_id, *params))
        return self._case_row(rows[0]) if rows else None

    def list_cases(
        self,
        status: str | None = None,
        station_id: str | None = None,
        event_type: str | None = None,
        role: str | None = None,
        limit: int = 100,
        station_ids: list[str] | None = None,
        q: str = "",
    ) -> list[dict[str, Any]]:
        clauses, params = self._case_filters(station_ids, role, station_id=station_id, event_type=event_type, q=q)
        status_sql, values = self._status_filter(status)
        where = " AND ".join([*clauses, status_sql])
        rows = self._query(
            f"{CASE_LIST_SQL} WHERE {where} ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (*params, *values, limit),
        )
        return [self._case_row(r) for r in rows]

    def _brief_cases(self, clauses: list[str], params: list[Any], limit: int) -> list[dict[str, Any]]:
        where = " AND ".join(clauses)
        rows = self._query(
            f"{CASE_BRIEF_SQL} WHERE {where} "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?", (*params, limit),
        )
        return [dict(r, event_name=taxonomy.EVENT_SPECS.get(r["event_type"], taxonomy.spec("litter")).name) for r in rows]

    def case_ledger(self, *, station_ids: list[str], role: str | None, status: str, q: str,
                    station_id: str | None, event_type: str | None, limit: int,
                    cursor: tuple[str, int] | None, case_id: str | None) -> dict[str, Any]:
        clauses, params = self._case_filters(station_ids, role, station_id=station_id, event_type=event_type, q=q)
        where = " AND ".join(clauses)
        status_sql, values = self._status_filter(status)
        with self._lock:
            counts = {r['status']: r['n'] for r in self._query(
                f"SELECT status, COUNT(*) n FROM cases WHERE {where} GROUP BY status", params)}
            clauses.append(status_sql)
            params.extend(values)
            if case_id:
                clauses.append("id=?")
                params.append(case_id)
            if cursor:
                clauses.append("(created_at, rowid) < (?, ?)")
                params.extend(cursor)
            rows = self._brief_cases(clauses, params, limit + 1)
        counts['all'] = sum(counts.values())
        counts['open'] = sum(counts.get(s, 0) for s in taxonomy.OPEN_CASE_STATUSES)
        next_cursor = None
        if len(rows) > limit:
            rows.pop()
            next_cursor = f"{rows[-1]['created_at']}|{rows[-1]['rowid']}"
        for row in rows:
            del row['rowid']
        return {"cases": rows, "counts": counts, "total": counts.get(status, 0), "next_cursor": next_cursor}

    def open_case_for(self, station_id: str, event_type: str) -> dict[str, Any] | None:
        rows = self._query(
            f"{CASE_LIST_SQL} WHERE station_id=? AND event_type=? AND status IN (%s)"
            " ORDER BY created_at DESC LIMIT 1"
            % ",".join("?" for _ in taxonomy.OPEN_CASE_STATUSES),
            (station_id, event_type, *taxonomy.OPEN_CASE_STATUSES),
        )
        return self._case_row(rows[0]) if rows else None

    def recent_same_type(self, station_id: str, event_type: str, window_seconds: float) -> int:
        since = ts(now() - timedelta(seconds=window_seconds))
        row = self._query(
            "SELECT COUNT(*) c FROM cases WHERE station_id=? AND event_type=? AND created_at>=?",
            (station_id, event_type, since),
        )[0]
        return int(row["c"])

    def pending_escalation(self, case_id: str | None = None) -> list[dict[str, Any]]:
        case_filter = " AND id=?" if case_id is not None else ""
        params = (ts(now()),) if case_id is None else (ts(now()), case_id)
        rows = self._query(
            f"{CASE_LIST_SQL} WHERE status IN ('reviewed','pushed','acked','escalated','rejected')"
            " AND escalation_due_at IS NOT NULL AND escalation_due_at<=? AND escalated<2"
            f"{case_filter} ORDER BY escalation_due_at LIMIT 20",  # 最逾期的先升
            params,
        )
        return [self._case_row(r) for r in rows]

    def open_case_top_per_station(self, station_ids: list[str] | None = None, role: str | None = None) -> dict[str, dict[str, Any]]:
        """每站最新一条未闭环工单 + 该站未闭环总数 (一次查询, 不随总量截断).

 stations_payload 曾用"全库 limit 再按站点分组": 未闭环工单超过上限时,
 老站点的工单会被挤出窗口, open_cases 显示为 0. 窗口函数按站点分区取 top-1,
 语义等价于逐站查询但只扫一张表一次.
 返回 {station_id: 工单行 (含 open_cases 计数)}; 无未闭环工单的站点不在表里.
 """
        cols = ", ".join(CASE_LIST_COLS)
        statuses = ",".join("?" for _ in taxonomy.OPEN_CASE_STATUSES)
        clauses, params = self._case_filters(station_ids, role)
        where = " AND ".join([f"status IN ({statuses})", *clauses])
        rows = self._query(
            f"""
            SELECT {cols}, open_cases FROM (
                SELECT {cols},
                       COUNT(*) OVER (PARTITION BY station_id) AS open_cases,
                       ROW_NUMBER() OVER (
                           PARTITION BY station_id
                           ORDER BY created_at DESC, rowid DESC
                       ) AS rn
                FROM cases WHERE {where}
            ) WHERE rn = 1
            """,
            (*taxonomy.OPEN_CASE_STATUSES, *params),
        )
        return {item["station_id"]: item for item in (self._case_row(r) for r in rows)}

    @staticmethod
    def _case_row(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        for key in ("verdict", "verify"):
            if item.get(key):
                try:
                    item[key] = json.loads(item[key])
                except json.JSONDecodeError:
                    item[key] = None
            else:
                item[key] = None
        item["escalated"] = int(item.get("escalated") or 0)
        item["event_name"] = taxonomy.EVENT_SPECS.get(item["event_type"], taxonomy.spec("litter")).name
        item["level_name"] = str(taxonomy.LEVELS.get(item["level"], {}).get("name", item["level"]))
        item["status_name"] = taxonomy.CASE_STATUS.get(item["status"], item["status"])
        item["role_name"] = taxonomy.ROLES.get(item.get("role") or "", {}).get("name", item.get("role") or "")
        return item

    # ------------------------------------------------------------------ #
    # 时间线 / 推送 / 计划
    # ------------------------------------------------------------------ #
    def add_timeline(self, case_id: str, kind: str, message: str, payload: Any = None) -> None:
        self._exec(
            "INSERT INTO case_timeline(case_id, ts, kind, message, payload) VALUES (?,?,?,?,?)",
            (case_id, ts(now()), kind, message, json.dumps(payload, ensure_ascii=False) if payload else None),
        )

    def timeline(self, case_id: str) -> list[dict[str, Any]]:
        rows = self._query("SELECT * FROM case_timeline WHERE case_id=? ORDER BY id", (case_id,))
        out = []
        for r in rows:
            item = dict(r)
            item["payload"] = json.loads(item["payload"]) if item["payload"] else None
            out.append(item)
        return out

    def add_push(
        self, case_id: str, channel: str, role: str, recipient: str,
        title: str, body: str, status: str, detail: str, latency_ms: float,
        *, started_at: str | None = None, sent_at: str | None = None, sla_ok: bool | None = None,
    ) -> None:
        finished_at = sent_at or ts(now())
        with self.transaction():
            self._exec(
                "INSERT INTO pushes(case_id, channel, role, recipient, title, body, status, detail,"
                " started_at, sent_at, latency_ms, sla_ok, station_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,"
                " (SELECT station_id FROM cases WHERE id=?))",
                (case_id, channel, role, recipient, title, body, status, detail,
                 started_at, finished_at, latency_ms, sla_ok, case_id),
            )
            if status == "sent":
                self._exec("UPDATE cases SET pushed_at=? WHERE id=? AND pushed_at IS NULL", (finished_at, case_id))

    def push_latencies(self, limit: int = 500, station_ids: list[str] | None = None) -> list[float]:
        """只取推送时延一列, 给 /metrics 算 p95 -- 避免整行 (含推送正文) 往返."""
        if station_ids is None:
            rows = self._query(
                "SELECT latency_ms FROM pushes WHERE status IN ('sent','delivered','read') ORDER BY id DESC LIMIT ?",
                (limit,),
            )
        elif not station_ids:
            return []
        else:
            marks = ",".join("?" for _ in station_ids)
            rows = self._query(
                "SELECT latency_ms FROM pushes"
                f" WHERE status IN ('sent','delivered','read') AND station_id IN ({marks}) ORDER BY id DESC LIMIT ?",
                (*station_ids, limit),
            )
        return [float(r["latency_ms"] or 0.0) for r in rows]

    def prune_history(self, keep_hours: float = 24.0) -> dict[str, int]:
        """时序表保留窗口: edge_frames / fill_samples / audit_logs 按 TTL 删除.

 预测窗口只用最近几十个采样, 审计也只需近期记录; 删除 keep_hours 之前的数据
 不影响调度层与近期审计查询. 由 APScheduler 定时调用 (见 context.py).
"""
        cutoff = ts(now() - timedelta(hours=keep_hours))
        with self._lock:
            frames = self._conn.execute("DELETE FROM edge_frames WHERE ts<?", (cutoff,)).rowcount
            samples = self._conn.execute("DELETE FROM fill_samples WHERE ts<?", (cutoff,)).rowcount
            audits = self._conn.execute("DELETE FROM audit_logs WHERE ts<?", (cutoff,)).rowcount
            self._conn.commit()
        return {
            "edge_frames": int(frames),
            "fill_samples": int(samples),
            "audit_logs": int(audits),
        }

    def list_pushes(
        self,
        limit: int = 40,
        case_id: str | None = None,
        station_ids: list[str] | None = None,
        case_role: str | None = None,
    ) -> list[dict[str, Any]]:
        # 站点过滤走反规范化的 p.station_id; 仅当需要按工单角色收窄时才 join cases
        clauses, params = self._case_filters(station_ids, case_role)
        need_join = bool(case_role)
        if not need_join:
            clauses = [c.replace("cases.station_id", "p.station_id") for c in clauses]
        sql = "SELECT p.* FROM pushes p"
        if need_join and clauses:
            sql += " JOIN cases ON cases.id = p.case_id"
        if case_id:
            clauses.append("p.case_id=?")
            params.append(case_id)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        rows = self._query(sql + " ORDER BY p.id DESC LIMIT ?", (*params, limit))
        out = []
        for r in rows:
            item = dict(r)
            item["role_name"] = taxonomy.ROLES.get(item["role"], {}).get("name", item["role"])
            out.append(item)
        return out

    def get_push(self, push_id: int) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM pushes WHERE id=?", (push_id,))
        return dict(rows[0]) if rows else None

    def ack_push(self, push_id: int, status: str, detail: str) -> bool:
        """外部通道回执: 回写送达状态 + 回执时间 + 通道返回的细节."""
        updated = self._exec(
            "UPDATE pushes SET status=?, detail=?, acked_at=?,"
            " sla_ok=CASE WHEN ?='failed' THEN 0 ELSE sla_ok END WHERE id=? AND acked_at IS NULL",
            (status, detail, ts(now()), status, push_id),
        )
        return updated.rowcount == 1

    def add_audit(
        self, actor_id: str, actor_name: str, role: str, action: str,
        target_type: str, target_id: str, station_id: str | None = None, detail: str = "",
        community_id: str = "C-001",
    ) -> None:
        """操作审计: 谁, 何时, 对什么对象, 做了什么. 只记 mutating 接口, 不记查询."""
        self._exec(
            "INSERT INTO audit_logs(ts, actor_id, actor_name, role, action, target_type, target_id, station_id, detail, community_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (ts(now()), actor_id, actor_name, role, action, target_type, target_id, station_id, detail, community_id),
        )

    def list_audit(
        self, limit: int = 100, station_ids: list[str] | None = None, community_id: str = "C-001"
    ) -> list[dict[str, Any]]:
        """审计查询按社区 + 站点范围双重收窄:
        community_id 保证本社区的账号管理审计 (station_id 为空) 不漏给其他社区;
        station_id 非空的条目还必须在调用者可见站点内 -- 与 cases/pushes 同口径."""
        if station_ids is not None:
            if not station_ids:
                rows = self._query(
                    "SELECT * FROM audit_logs WHERE community_id=? AND station_id IS NULL"
                    " ORDER BY id DESC LIMIT ?",
                    (community_id, limit),
                )
            else:
                marks = ",".join("?" for _ in station_ids)
                rows = self._query(
                    f"SELECT * FROM audit_logs WHERE community_id=? AND (station_id IS NULL OR station_id IN ({marks}))"
                    " ORDER BY id DESC LIMIT ?",
                    (community_id, *station_ids, limit),
                )
        else:
            rows = self._query(
                "SELECT * FROM audit_logs WHERE community_id=? ORDER BY id DESC LIMIT ?",
                (community_id, limit),
            )
        return [dict(r) for r in rows]

    def add_plan(self, payload: dict[str, Any]) -> None:
        self._exec(
            "INSERT INTO plans(created_at, payload) VALUES (?,?)",
            (ts(now()), json.dumps(payload, ensure_ascii=False)),
        )

    def list_plans(self, limit: int = 5) -> list[dict[str, Any]]:
        rows = self._query("SELECT * FROM plans ORDER BY id DESC LIMIT ?", (limit,))
        return [
            {"id": r["id"], "created_at": r["created_at"], "payload": json.loads(r["payload"])}
            for r in rows
        ]

    # ------------------------------------------------------------------ #
    # 统计
    # ------------------------------------------------------------------ #
    def _hourly_cases(self, scope: str, params: list[Any], day: date) -> list[int]:
        where = scope + (" AND " if scope else " WHERE ") + "created_at >= ? AND created_at < ?"
        rows = self._query(
            f"SELECT substr(created_at,12,2) AS hour, COUNT(*) n FROM cases{where} GROUP BY hour",
            (*params, day.isoformat(), (day + timedelta(days=1)).isoformat()),
        )
        hourly = [0] * 24
        for row in rows:
            hour = row["hour"] or "00"
            if hour.isdigit() and int(hour) < 24:
                hourly[int(hour)] += row["n"]
        return hourly

    def dashboard_data(self, station_ids: list[str], day: date) -> dict[str, Any]:
        scope, params = self._scope_sql("station_id", station_ids)
        statuses: Counter[str] = Counter()
        open_by_station: Counter[str] = Counter()
        with self._lock:
            for row in self._query(f"SELECT station_id, status, COUNT(*) n FROM cases{scope} "
                                   "GROUP BY station_id, status", params):
                statuses[row["status"]] += row["n"]
                if row["status"] in taxonomy.OPEN_CASE_STATUSES:
                    open_by_station[row["station_id"]] += row["n"]
            hourly = self._hourly_cases(scope, params, day)
            push_stats = self._push_stats_query(station_ids, max_latency=False)
            clauses, values = self._case_filters(station_ids, None)
            open_sql, open_values = self._status_filter("open")
            cases = self._brief_cases([*clauses, open_sql], [*values, *open_values], limit=8)
            pushes = self.list_pushes(limit=6, station_ids=station_ids)
        for case in cases:
            del case["rowid"]
        verified, rejected = statuses["verified"], statuses["rejected"]
        return {
            "date": day.isoformat(), "hourly_cases": hourly, "open_by_station": open_by_station,
            "stats": {
                "open_cases": sum(open_by_station.values()), "total_cases": sum(statuses.values()),
                "today_cases": sum(hourly), "suppressed": statuses["suppressed"],
                "push_avg_ms": round(float(push_stats["avg_ms"] or 0), 1),
                "verify_pass": verified, "verify_fail": rejected,
                "verify_rate": round(verified / (verified + rejected), 3) if verified + rejected else None,
            },
            "cases": cases, "pushes": pushes,
        }

    def report_summary(self, station_ids: list[str] | None = None) -> dict[str, Any]:
        """台账报表 (24h 分布 + 按类统计). station_ids 为 None 时全量, 传列表按行级范围收窄."""
        scope, params = self._scope_sql("station_id", station_ids)
        today = now().date()
        hourly = self._hourly_cases(scope, params, today)
        class_stats = [
            {
                "event_type": r["event_type"],
                "event_name": taxonomy.EVENT_SPECS.get(r["event_type"], taxonomy.spec("litter")).name,
                "count": int(r["c"]),
                "avg_confidence": round(float(r["conf"] or 0.0), 3),
            }
            for r in self._query(
                f"SELECT event_type, COUNT(*) c, AVG(avg_confidence) conf FROM cases{scope}"
                " GROUP BY event_type ORDER BY c DESC",
                params,
            )
        ]
        status_counts = {
            r["status"]: int(r["c"])
            for r in self._query(f"SELECT status, COUNT(*) c FROM cases{scope} GROUP BY status", params)
        }
        level_counts = {
            r["level"]: int(r["c"])
            for r in self._query(f"SELECT level, COUNT(*) c FROM cases{scope} GROUP BY level", params)
        }
        push_row = self._push_stats_query(station_ids, max_latency=False)
        return {
            "date": today.isoformat(),
            "hourly_cases": hourly,
            "class_stats": class_stats,
            "status_counts": status_counts,
            "level_counts": level_counts,
            "total_cases": sum(status_counts.values()),
            "today_cases": sum(hourly),
            "push_total": int(push_row["c"] or 0),
            "push_avg_ms": round(float(push_row["avg_ms"] or 0.0), 1),
            "verified": status_counts.get("verified", 0),
            "suppressed": status_counts.get("suppressed", 0),
        }

    def _push_stats_query(self, station_ids: list[str] | None, max_latency: bool) -> sqlite3.Row:
        """推送聚合行 (总数/平均时延[/最大时延]); 站点收窄走反规范化的 station_id 覆盖索引."""
        extra_col = ", MAX(latency_ms) max_ms" if max_latency else ""
        sql = f"SELECT COUNT(*) c, AVG(latency_ms) avg_ms{extra_col} FROM pushes WHERE status IN ('sent','delivered','read')"
        params: list[Any] = []
        if station_ids is not None:
            if station_ids:
                marks = ",".join("?" for _ in station_ids)
                sql += f" AND station_id IN ({marks})"
                params = list(station_ids)
            else:
                sql += " AND 1=0"
        return self._query(sql, params)[0]

    def stats(self, station_ids: list[str] | None = None) -> dict[str, Any]:
        scope, params = self._scope_sql("station_id", station_ids)
        total_cases = int(self._query(f"SELECT COUNT(*) c FROM cases{scope}", params)[0]["c"])
        by_status = {
            r["status"]: int(r["c"])
            for r in self._query(f"SELECT status, COUNT(*) c FROM cases{scope} GROUP BY status", params)
        }
        by_type = [
            dict(r) for r in self._query(
                f"SELECT event_type, COUNT(*) c FROM cases{scope} GROUP BY event_type ORDER BY c DESC",
                params,
            )
        ]
        by_level = {
            r["level"]: int(r["c"])
            for r in self._query(f"SELECT level, COUNT(*) c FROM cases{scope} GROUP BY level", params)
        }
        push_row = self._push_stats_query(station_ids, max_latency=True)
        suppressed = by_status.get("suppressed", 0)
        verified = by_status.get("verified", 0)
        st_scope, st_params = self._scope_sql("id", station_ids)
        return {
            "cases_total": total_cases,
            "cases_by_status": by_status,
            "cases_by_type": by_type,
            "cases_by_level": by_level,
            "suppressed": suppressed,
            "verified": verified,
            "push_total": int(push_row["c"] or 0),
            "push_avg_ms": round(float(push_row["avg_ms"] or 0.0), 1),
            "push_max_ms": round(float(push_row["max_ms"] or 0.0), 1),
            "suppression_rate": round(suppressed / total_cases, 3) if total_cases else 0.0,
            "frames_total": int(
                self._query(f"SELECT COUNT(*) c FROM edge_frames{scope}", params)[0]["c"]
            ),
            "stations_total": int(self._query(f"SELECT COUNT(*) c FROM stations{st_scope}", st_params)[0]["c"]),
            "stations_online": int(
                self._query(
                    f"SELECT COUNT(*) c FROM stations{st_scope}{' AND' if st_scope else ' WHERE'} online=1",
                    st_params,
                )[0]["c"]
            ),
        }


def new_case_id() -> str:
    return "C-" + uuid.uuid4().hex[:8].upper()
