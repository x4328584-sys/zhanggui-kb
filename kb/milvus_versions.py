"""应用级版本发布。SQLite 管生效指针；Milvus 保存不可变候选数据。

所有应用进程必须共享同一本地 SQLite 文件；不可用时禁止无过滤检索。
不提供跨主机协调，也不宣称 Milvus 支持跨请求事务。
"""
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from kb.milvus_filters import build_milvus_string_eq_filter
from workflow_logging import logger, log_step


def version_filter(item_name: str, version: str, legacy: bool = False) -> str:
    """精确限定商品及导入版本，旧数据使用缺失版本键的条件。"""
    item = build_milvus_string_eq_filter("item_name", item_name)
    if not isinstance(version, str) or len(version) != 32 or any(c not in "0123456789abcdef" for c in version):
        raise ValueError("无效导入版本")
    part = 'not exists metadata["import_version"]' if legacy else 'metadata["import_version"] == ' + json.dumps(version)
    return f"({item}) and ({part})"


def _scope(settings):
    return sha256(json.dumps([settings.milvus_uri.rstrip("/"), settings.milvus_database,
                              settings.milvus_chunk_collection]).encode()).hexdigest()


@contextmanager
def current_versions_readonly(settings):
    """补片前只读复核已有的发布指针，短读锁覆盖一次邻片查询。"""
    path = Path(settings.milvus_version_db).expanduser()
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[1] / path
    db = sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=0.4)
    try:
        db.execute("BEGIN")
        rows = db.execute("""SELECT a.item, a.version FROM active a
            JOIN versions v ON v.version=a.version AND v.scope=a.scope AND v.item=a.item
            WHERE a.scope=? AND v.status='active' AND v.legacy=0""", (_scope(settings),))
        yield dict(rows)
    finally:
        db.close()


class VersionRegistry:
    """短事务发布/CAS + 查询读锁 + 清理排他锁，保护切换前的在途查询。"""

    def __init__(self, settings):
        self.settings = settings
        path = Path(settings.milvus_version_db).expanduser()
        if not path.is_absolute():
            path = Path(__file__).resolve().parents[1] / path
        self.path = path.resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.scope = _scope(settings)
        with self.transaction("IMMEDIATE") as db:
            # DELETE journal 的读事务在 RPC 期间保留共享锁；不要改成 WAL。
            if db.execute("PRAGMA journal_mode").fetchone()[0].lower() != "delete":
                raise ValueError("版本表需要 DELETE journal 模式以保护在途查询")
            db.execute("CREATE TABLE IF NOT EXISTS scopes (scope TEXT PRIMARY KEY)")
            db.execute("""CREATE TABLE IF NOT EXISTS versions (
                version TEXT PRIMARY KEY, scope TEXT NOT NULL, item TEXT NOT NULL,
                base TEXT, status TEXT NOT NULL, legacy INTEGER NOT NULL DEFAULT 0,
                changed REAL NOT NULL, backup TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS active (
                scope TEXT NOT NULL, item TEXT NOT NULL, version TEXT NOT NULL,
                PRIMARY KEY (scope, item))""")
            db.execute("CREATE INDEX IF NOT EXISTS version_status ON versions(scope,status,changed)")

    @contextmanager
    def transaction(self, mode=""):
        """FULL 同步的本地事务；异常回滚并关闭连接，等待期间仅输出脱敏进度。"""
        from kb.milvus_client import _sdk_operation
        if mode not in {"", "IMMEDIATE", "EXCLUSIVE"}:
            raise ValueError("无效事务模式")
        with _sdk_operation("version_registry"):
            db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
            db.row_factory = sqlite3.Row
            try:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN " + mode)
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise
            finally:
                db.close()

    @log_step
    def bootstrap(self, client):
        """首次登记集合原有无版本数据；发现版本数据但无注册表时停止，要求恢复备份。"""
        from kb.milvus_client import _sdk_operation
        with self.transaction() as db:
            if db.execute("SELECT 1 FROM scopes WHERE scope=?", (self.scope,)).fetchone():
                return
        with self.transaction("IMMEDIATE") as db:
            if db.execute("SELECT 1 FROM scopes WHERE scope=?", (self.scope,)).fetchone():
                return
            items = set()
            with _sdk_operation("bootstrap_legacy_versions"):
                iterator = client.query_iterator(self.settings.milvus_chunk_collection, filter="",
                    output_fields=["item_name", "metadata"], batch_size=512,
                    consistency_level="Strong", timeout=self.settings.timeout)
                try:
                    while batch := iterator.next():
                        for row in batch:
                            if "import_version" in row.get("metadata", {}):
                                raise ValueError("集合已有版本数据但缺少版本登记，请恢复版本表备份")
                            name = row["item_name"]
                            if not isinstance(name, str) or not name.strip():
                                raise ValueError("旧数据商品名称无效")
                            items.add(name)
                        logger.info("[bootstrap] 旧数据登记进度 | 主体数量=%d", len(items))
                finally:
                    iterator.close()
            for item in items:
                version = uuid4().hex
                db.execute("INSERT INTO versions VALUES (?,?,?,?,?,?,?,?)",
                           (version, self.scope, item, None, "active", 1, time.time(), None))
                db.execute("INSERT INTO active VALUES (?,?,?)", (self.scope, item, version))
            db.execute("INSERT INTO scopes VALUES (?)", (self.scope,))
        logger.info("[bootstrap] 旧版本登记完成 | 主体数量=%d", len(items))

    @log_step
    def begin(self, item: str) -> str:
        """登记唯一候选，记录启动时的生效版本供发布时 CAS 校验。"""
        build_milvus_string_eq_filter("item_name", item)
        version = uuid4().hex
        with self.transaction("IMMEDIATE") as db:
            if not db.execute("SELECT 1 FROM scopes WHERE scope=?", (self.scope,)).fetchone():
                raise ValueError("版本登记尚未初始化")
            base = db.execute("SELECT version FROM active WHERE scope=? AND item=?", (self.scope,item)).fetchone()
            db.execute("INSERT INTO versions VALUES (?,?,?,?,?,?,?,?)",
                       (version,self.scope,item,base[0] if base else None,"staging",0,time.time(),None))
        logger.info("[begin] 新候选版本已登记")
        return version

    @log_step
    def publish(self, version: str, backup: Path):
        """原子比较并切换；并发导入不能覆盖别人刚发布的版本。支持已发布重试。"""
        with self.transaction("IMMEDIATE") as db:
            row = db.execute("SELECT * FROM versions WHERE scope=? AND version=?", (self.scope,version)).fetchone()
            if row is None:
                raise ValueError("候选版本不存在")
            active = db.execute("SELECT version FROM active WHERE scope=? AND item=?", (self.scope,row["item"])).fetchone()
            current = active[0] if active else None
            if current == version and row["status"] == "active":
                return
            if row["status"] != "staging" or current != row["base"]:
                raise ValueError("版本发布冲突，请重新导入")
            now = time.time()
            db.execute("UPDATE versions SET status='retired',changed=? WHERE version=?", (now,current))
            db.execute("UPDATE versions SET status='active',changed=?,backup=? WHERE version=?", (now,str(backup),version))
            db.execute("INSERT INTO active VALUES (?,?,?) ON CONFLICT(scope,item) DO UPDATE SET version=excluded.version",
                       (self.scope,row["item"],version))
        logger.info("[publish] 新版本事务提交完成，旧版本保留等待清理")

    @log_step
    def fail(self, version: str):
        """仅将未发布候选标记失败；任何生效版本均不会被撤销。"""
        with self.transaction("IMMEDIATE") as db:
            db.execute("UPDATE versions SET status='failed',changed=? WHERE scope=? AND version=? AND status='staging'",
                       (time.time(),self.scope,version))

    @contextmanager
    def search_filter(self):
        """一致快照构造生效版本过滤器，读锁保持至查询结束，阻止清理在途版本。"""
        with self.transaction() as db:
            rows = db.execute("""SELECT v.* FROM active a JOIN versions v ON a.version=v.version
                               WHERE a.scope=? AND v.status='active'""", (self.scope,)).fetchall()
            # 每个条件同时约束商品名，防止错误关联数据越过版本限制。
            expr = " or ".join("(" + version_filter(r["item"],r["version"],bool(r["legacy"])) + ")" for r in rows)
            if len(expr.encode()) > 1024 * 1024:
                raise ValueError("生效版本过滤范围过大，需要分片检索")
            logger.debug("[search_filter] 生效主体数量=%d", len(rows))
            yield expr or "item_name in []"

    @log_step
    def cleanup(self, client) -> int:
        """延迟回收 retired/failed；排他事务保护读者，失败可重试，不清理 staging。"""
        from kb.milvus_client import _sdk_operation
        count = 0
        with self.transaction("EXCLUSIVE") as db:
            rows = db.execute("""SELECT * FROM versions WHERE scope=? AND status IN ('retired','failed')
                AND changed<=? AND version NOT IN (SELECT version FROM active WHERE scope=?) LIMIT 16""",
                (self.scope,time.time()-self.settings.milvus_version_retention_seconds,self.scope)).fetchall()
            for row in rows:
                expr = version_filter(row["item"],row["version"],bool(row["legacy"]))
                with _sdk_operation("cleanup_retired_version"):
                    client.delete(self.settings.milvus_chunk_collection,filter=expr,timeout=self.settings.timeout)
                    remaining = client.query(self.settings.milvus_chunk_collection,filter=expr,
                        output_fields=["count(*)"], consistency_level="Strong",timeout=self.settings.timeout)
                if not remaining or remaining[0].get("count(*)") != 0:
                    raise ValueError("旧版本删除未确认")
                db.execute("UPDATE versions SET status='deleted',changed=? WHERE version=?", (time.time(),row["version"]))
                count += 1
                logger.info("[cleanup] 过期版本清理进度 | 已完成=%d/%d",count,len(rows))
        return count
